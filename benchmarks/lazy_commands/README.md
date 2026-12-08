# Lazy Command Benchmark

This script builds a temporary server CLI with 120 independently packaged
commands. `cmd-042` imports a cloud SDK package that is not installed, matching
the missing-dependency machine described in the task.

Run it from the repository root with the project environment:

```bash
PYTHONPATH=src .venv/bin/python benchmarks/lazy_commands/bench_lazy_cli.py \
  --rounds 10 --keep --fixture /tmp/click-lazy-bench
```

The script writes:

- `artifacts/lazy-command-benchmark.json`: aggregate timing, memory, identity,
  and import-event summary.
- `artifacts/lazy-bench-traces/*-trace.json`: phase timeline for each fresh
  subprocess.
- `artifacts/lazy-bench-traces/*-imports.jsonl`: one event per generated
  command-module import, including duration, offset, RSS, sequence, and error.

The lazy run uses `click.lazy.scan_and_register_lazy_commands` and renders
`--help` through `LazyCommand` metadata. The eager run imports every generated
command module while building the group.

The benchmark also invokes `cmd-000` 200 times with `CliRunner` and verifies
that the resolved command object remains the same and that its module is
imported once.

Recorded checks on the shared evaluation host (2026-12-09, while many parallel
jobs were running; 10 lazy rounds and 3 eager rounds):

- Lazy help succeeded in 10/10 fresh subprocesses and listed all 120 commands.
- Lazy help recorded zero `servercli.commands.*` import events.
- Peak resident memory was about `21.1 MiB` (`21,632 KB`), well below the
  `90 MB` target and the `110 MB` concession.
- The 200-round identity check passed.
- The eager path imported `cmd-000` through `cmd-041` and failed at
  `cmd-042` with `ModuleNotFoundError` for the missing cloud SDK.
- After Click was imported, manifest scanning plus help rendering had a best
  observed time of about `42 ms` and median of about `62 ms` under contention;
  rendering the 120-row help itself had a median of about `17 ms`.

Wall-clock numbers on this host are noisy because the container shares 10 CPUs
with other long-running tasks. The deterministic behavioral boundaries are
covered by `tests/test_lazy_commands.py`; the trace files separate Click import,
manifest scanning, and help rendering so the avoided command-module import cost
is visible independently.
