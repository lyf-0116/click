#!/usr/bin/env python3
"""Reproduce the hundred-command lazy CLI startup boundary.

The script generates a temporary server CLI with 120 independently packaged
commands. Command ``cmd-042`` imports a cloud SDK that is intentionally not
installed. It compares an eager scanner/registration path with the
metadata-backed lazy path added to Click.

Timing and memory are collected in fresh subprocesses. Per-command module
import events are written as JSONL and merged with phase events. A separate
in-process check invokes the same command 200 times and verifies object
identity.
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
COMMAND_COUNT = 120
MISSING_COMMAND_INDEX = 42
IDENTITY_ROUNDS = 200


def perf_ns() -> int:
    return time.perf_counter_ns()


def rss_kb() -> int:
    try:
        for line in (
            (Path("/proc/self/status")).read_text(encoding="utf-8").splitlines()
        ):
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except OSError:
        pass

    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)


def generate_fixture(root: Path) -> None:
    package = root / "servercli"
    commands_package = package / "commands"
    plugins_root = root / "plugins"
    commands_package.mkdir(parents=True, exist_ok=True)
    plugins_root.mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text('"""Generated benchmark server."""\n')
    (commands_package / "__init__.py").write_text("")

    for index in range(COMMAND_COUNT):
        name = f"cmd-{index:03d}"
        module_name = f"cmd_{index:03d}"
        plugin_dir = plugins_root / name
        plugin_dir.mkdir(parents=True, exist_ok=True)
        manifest = {
            "name": name,
            "import_path": f"servercli.commands.{module_name}:cli",
            "short_help": f"Command {index:03d} with a stable short description",
        }
        (plugin_dir / "click-commands.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )

        missing_sdk = index == MISSING_COMMAND_INDEX
        module_source = f'''from __future__ import annotations

import json
import os
import time

_import_started_ns = time.perf_counter_ns()
_bench_trace = os.environ.get("CLICK_BENCH_IMPORT_TRACE")
_bench_t0_ns = int(os.environ.get("CLICK_BENCH_T0_NS", "0"))


def _record_import(
    ok: bool,
    error_type: str | None = None,
    error: str | None = None,
) -> None:
    if not _bench_trace:
        return

    event = {{
        "kind": "module_import",
        "name": "{name}",
        "module": "servercli.commands.{module_name}",
        "sequence": {index},
        "ok": ok,
        "duration_ns": time.perf_counter_ns() - _import_started_ns,
        "offset_ns": time.perf_counter_ns() - _bench_t0_ns
        if _bench_t0_ns
        else None,
        "rss_kb": _read_rss_kb(),
        "error_type": error_type,
        "error": error,
    }}

    with open(_bench_trace, "a", encoding="utf-8") as trace_file:
        trace_file.write(json.dumps(event) + "\\n")


def _read_rss_kb() -> int:
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except OSError:
        pass
    return 0


try:
    from pathlib import Path

    import click

    if {missing_sdk!r}:
        import missing_cloud_sdk_benchmark_package  # noqa: F401

    @click.command(name="{name}", short_help="Command {index:03d} short help")
    def cli() -> None:
        click.echo("{name}")
except BaseException as exc:
    _record_import(False, type(exc).__name__, str(exc))
    raise
else:
    _record_import(True)
'''
        (commands_package / f"{module_name}.py").write_text(
            module_source, encoding="utf-8"
        )

    lazy_app = """from __future__ import annotations

from pathlib import Path

import click
from click.lazy import scan_and_register_lazy_commands

ROOT = Path(__file__).resolve().parent
cli = click.Group("server", help="Hundred-command benchmark server")
scan_and_register_lazy_commands(cli, ROOT / "plugins")
"""
    (root / "lazy_app.py").write_text(lazy_app, encoding="utf-8")

    imports = "\n".join(
        f"from servercli.commands import cmd_{index:03d}"
        for index in range(COMMAND_COUNT)
    )
    modules = ",\n    ".join(f"cmd_{index:03d}" for index in range(COMMAND_COUNT))
    eager_app = f"""from __future__ import annotations

import click

{imports}

cli = click.Group("server", help="Hundred-command benchmark server")
for command_module in (
    {modules},
):
    cli.add_command(command_module.cli)
"""
    (root / "eager_app.py").write_text(eager_app, encoding="utf-8")


class TraceRecorder:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.started_ns = perf_ns()
        self.events: list[dict[str, object]] = []

    def event(self, kind: str, **data: object) -> None:
        self.events.append(
            {
                "kind": kind,
                "offset_ns": perf_ns() - self.started_ns,
                "rss_kb": rss_kb(),
                **data,
            }
        )

    def write(self, summary: dict[str, object]) -> None:
        self.path.write_text(
            json.dumps({"events": self.events, "summary": summary}, indent=2) + "\n",
            encoding="utf-8",
        )


def child_help(mode: str, fixture: Path, trace_path: Path) -> int:
    trace = TraceRecorder(trace_path)
    os.environ["CLICK_BENCH_T0_NS"] = str(trace.started_ns)
    trace.event("child_start", mode=mode, python=sys.version.split()[0])

    sys.path.insert(0, str(SRC))
    import_started = perf_ns()
    import click

    trace.event(
        "import_click",
        duration_ns=perf_ns() - import_started,
        click_file=click.__file__,
    )

    sys.path.insert(0, str(fixture))
    try:
        if mode == "lazy":
            from lazy_app import cli
        elif mode == "eager":
            from eager_app import cli
        else:
            raise ValueError(f"unknown mode {mode!r}")
    except BaseException as exc:
        trace.event(
            "app_import_failed",
            error_type=type(exc).__name__,
            error=str(exc),
        )
        trace.write({"ok": False, "error_type": type(exc).__name__, "error": str(exc)})
        return 1

    trace.event("app_ready", command_count=len(cli.commands))
    help_started = perf_ns()
    try:
        return_code = cli.main(["--help"], prog_name="server", standalone_mode=False)
    except BaseException as exc:
        trace.event(
            "help_failed",
            duration_ns=perf_ns() - help_started,
            error_type=type(exc).__name__,
            error=str(exc),
        )
        trace.write({"ok": False, "error_type": type(exc).__name__, "error": str(exc)})
        return 1

    help_duration_ns = perf_ns() - help_started
    peak_rss_kb = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    trace.event("help_complete", duration_ns=help_duration_ns, return_code=return_code)
    trace.write(
        {
            "ok": True,
            "help_duration_ms": help_duration_ns / 1_000_000,
            "start_to_help_ms": (perf_ns() - trace.started_ns) / 1_000_000,
            "peak_rss_kb": peak_rss_kb,
            "peak_rss_mib": peak_rss_kb / 1024,
            "command_count": len(cli.commands),
        }
    )
    return int(return_code or 0)


def read_import_events(path: Path) -> list[dict[str, object]]:
    if not path.exists():
        return []
    events = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            events.append(json.loads(line))
    return events


def run_help_round(
    mode: str, fixture: Path, round_index: int, trace_dir: Path
) -> dict[str, object]:
    trace_path = trace_dir / f"{mode}-{round_index:02d}-trace.json"
    import_trace = trace_dir / f"{mode}-{round_index:02d}-imports.jsonl"
    import_trace.write_text("", encoding="utf-8")

    env = os.environ.copy()
    env["PYTHONPATH"] = str(SRC) + os.pathsep + env.get("PYTHONPATH", "")
    env["CLICK_BENCH_IMPORT_TRACE"] = str(import_trace)

    started = perf_ns()
    process = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "--child-help",
            "--mode",
            mode,
            "--fixture",
            str(fixture),
            "--trace",
            str(trace_path),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    wall_ms = (perf_ns() - started) / 1_000_000

    trace = (
        json.loads(trace_path.read_text(encoding="utf-8"))
        if trace_path.exists()
        else {}
    )
    import_events = read_import_events(import_trace)
    summary = trace.get("summary", {})

    return {
        "round": round_index,
        "wall_ms": wall_ms,
        "returncode": process.returncode,
        "stdout_chars": len(process.stdout),
        "stderr_tail": process.stderr[-500:],
        "trace": trace,
        "import_events": import_events,
        "summary": summary,
    }


def percentile(values: list[float], ratio: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(round((len(ordered) - 1) * ratio)))
    return ordered[index]


def summarize_help_runs(mode: str, runs: list[dict[str, object]]) -> dict[str, object]:
    wall = [float(run["wall_ms"]) for run in runs]  # type: ignore[arg-type]
    help_ms = [
        float(run["summary"].get("help_duration_ms", 0))  # type: ignore[union-attr]
        for run in runs
        if run["summary"].get("ok")  # type: ignore[union-attr]
    ]
    start_to_help_ms = [
        float(run["summary"].get("start_to_help_ms", 0))  # type: ignore[union-attr]
        for run in runs
        if run["summary"].get("ok")  # type: ignore[union-attr]
    ]
    rss_mib = [
        float(run["summary"].get("peak_rss_mib", 0))  # type: ignore[union-attr]
        for run in runs
        if run["summary"].get("ok")  # type: ignore[union-attr]
    ]
    import_events = [event for run in runs for event in run["import_events"]]  # type: ignore[attr-defined]
    successful_imports = [event for event in import_events if event.get("ok")]
    failed_imports = [event for event in import_events if not event.get("ok")]
    import_durations_ms = [
        float(event["duration_ns"]) / 1_000_000 for event in successful_imports
    ]

    return {
        "mode": mode,
        "runs": len(runs),
        "successful_runs": sum(1 for run in runs if run["returncode"] == 0),
        "wall_ms": {
            "min": min(wall) if wall else None,
            "median": statistics.median(wall) if wall else None,
            "p95": percentile(wall, 0.95),
            "max": max(wall) if wall else None,
        },
        "help_phase_ms": {
            "min": min(help_ms) if help_ms else None,
            "median": statistics.median(help_ms) if help_ms else None,
            "max": max(help_ms) if help_ms else None,
        },
        "start_to_help_ms": {
            "min": min(start_to_help_ms) if start_to_help_ms else None,
            "median": statistics.median(start_to_help_ms) if start_to_help_ms else None,
            "max": max(start_to_help_ms) if start_to_help_ms else None,
        },
        "peak_rss_mib": {
            "min": min(rss_mib) if rss_mib else None,
            "median": statistics.median(rss_mib) if rss_mib else None,
            "max": max(rss_mib) if rss_mib else None,
        },
        "command_module_import_events": len(import_events),
        "successful_command_imports": len(successful_imports),
        "failed_command_imports": [
            {
                "name": event.get("name"),
                "error_type": event.get("error_type"),
                "error": event.get("error"),
            }
            for event in failed_imports
        ],
        "command_import_duration_ms": {
            "total": sum(import_durations_ms),
            "median": statistics.median(import_durations_ms)
            if import_durations_ms
            else None,
            "max": max(import_durations_ms) if import_durations_ms else None,
        },
        "last_run": runs[-1] if runs else None,
    }


def verify_identity(fixture: Path) -> dict[str, object]:
    sys.path.insert(0, str(SRC))
    sys.path.insert(0, str(fixture))
    from lazy_app import cli

    from click.testing import CliRunner

    target_name = "cmd-000"
    runner = CliRunner()

    for _ in range(IDENTITY_ROUNDS):
        result = runner.invoke(cli, [target_name])
        assert result.exit_code == 0, result.output
        assert result.output == f"{target_name}\n", result.output

    resolved = cli.commands[target_name]
    import click

    ctx = click.Context(cli)
    same_lookup = cli.get_command(ctx, target_name) is resolved
    target_module = f"servercli.commands.{target_name.replace('-', '_')}"
    module_cached = target_module in sys.modules

    return {
        "rounds": IDENTITY_ROUNDS,
        "command": target_name,
        "same_object_after_every_lookup": same_lookup,
        "resolved_type": type(resolved).__name__,
        "module_imported_once": module_cached,
        "passed": same_lookup and module_cached,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--child-help", action="store_true")
    parser.add_argument("--mode", choices=("lazy", "eager"), default="lazy")
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--trace", type=Path)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--keep", action="store_true")
    parser.add_argument("--verify-only", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    if args.child_help:
        assert args.fixture is not None and args.trace is not None
        return child_help(args.mode, args.fixture.resolve(), args.trace.resolve())

    fixture = args.fixture
    owns_fixture = fixture is None
    if fixture is None:
        fixture = Path(tempfile.mkdtemp(prefix="click-lazy-command-bench-"))
    fixture = fixture.resolve()
    generate_fixture(fixture)

    trace_dir = ROOT / "artifacts" / "lazy-bench-traces"
    trace_dir.mkdir(parents=True, exist_ok=True)

    identity = verify_identity(fixture)
    lazy_runs = [
        run_help_round("lazy", fixture, index, trace_dir)
        for index in range(args.rounds)
    ]
    eager_runs = [
        run_help_round("eager", fixture, index, trace_dir)
        for index in range(max(1, min(args.rounds, 3)))
    ]

    report = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "python": sys.version.split()[0],
        "command_count": COMMAND_COUNT,
        "missing_sdk_command": f"cmd-{MISSING_COMMAND_INDEX:03d}",
        "identity": identity,
        "lazy": summarize_help_runs("lazy", lazy_runs),
        "eager": summarize_help_runs("eager", eager_runs),
        "thresholds": {
            "help_phase_ms_target": 60,
            "wall_or_phase_hard_limit_ms": 120,
            "rss_mib_target": 90,
            "rss_mib_acceptable": 110,
        },
    }

    result_path = ROOT / "artifacts" / "lazy-command-benchmark.json"
    result_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(
        json.dumps(
            {key: report[key] for key in ("identity", "lazy", "eager")}, indent=2
        )
    )
    print(f"\nFull report: {result_path}")
    print(f"Fixture: {fixture}")

    if owns_fixture and not args.keep:
        shutil.rmtree(fixture, ignore_errors=True)

    if not identity["passed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
