"""Metadata-backed lazy command discovery.

This module provides a small, deterministic plugin manifest convention for
large groups. Manifests contain only the data needed to render parent help
and completion; their command modules are not imported during scanning.

Registration still goes through :meth:`click.Group.add_command` and the
registered names remain in :attr:`click.Group.commands`.
"""

from __future__ import annotations

import collections.abc as cabc
import json
import os
import typing as t

from .core import Group
from .core import LazyCommand

MANIFEST_FILENAME = "click-commands.json"

_EXCLUDED_DIRECTORIES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "node_modules",
    }
)


class LazyCommandManifest(t.NamedTuple):
    """Static listing metadata and the import path of one command."""

    name: str
    import_path: str
    short_help: str
    help: str | None = None
    hidden: bool = False
    deprecated: bool | str = False
    priority: int = 0
    source: str = ""
    sequence: int = 0

    @classmethod
    def from_data(
        cls,
        data: t.Mapping[str, t.Any],
        *,
        source: str,
        sequence: int = 0,
    ) -> LazyCommandManifest:
        name = data.get("name")
        import_path = data.get("import_path")
        short_help = data.get("short_help")

        if not isinstance(name, str) or not name:
            raise ValueError(f"Command manifest in {source} requires a non-empty name.")
        if not isinstance(import_path, str) or not import_path:
            raise ValueError(
                f"Command {name!r} in {source} requires a non-empty import_path."
            )
        if not isinstance(short_help, str):
            raise ValueError(
                f"Command {name!r} in {source} requires a short_help string."
            )

        help_text = data.get("help")
        if help_text is not None and not isinstance(help_text, str):
            raise ValueError(f"Command {name!r} in {source} has invalid help.")

        hidden = data.get("hidden", False)
        if not isinstance(hidden, bool):
            raise ValueError(f"Command {name!r} in {source} has invalid hidden.")

        deprecated = data.get("deprecated", False)
        if not isinstance(deprecated, bool | str):
            raise ValueError(
                f"Command {name!r} in {source} has invalid deprecated value."
            )

        priority = data.get("priority", 0)
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise ValueError(f"Command {name!r} in {source} has invalid priority.")

        return cls(
            name=name,
            import_path=import_path,
            short_help=short_help,
            help=help_text,
            hidden=hidden,
            deprecated=deprecated,
            priority=priority,
            source=source,
            sequence=sequence,
        )

    def create_command(self) -> LazyCommand:
        return LazyCommand.from_import_path(
            self.name,
            self.import_path,
            short_help=self.short_help,
            help=self.help,
            hidden=self.hidden,
            deprecated=self.deprecated,
        )

    def register(self, group: Group) -> LazyCommand:
        command = self.create_command()
        group.add_command(command, self.name)
        return command


def _manifest_entries(data: t.Any, source: str) -> list[t.Mapping[str, t.Any]]:
    if isinstance(data, list):
        entries = data
    elif isinstance(data, dict) and isinstance(data.get("commands"), list):
        entries = data["commands"]
    elif isinstance(data, dict):
        entries = [data]
    else:
        raise ValueError(f"Command manifest {source} must contain a JSON object.")

    if not all(isinstance(entry, dict) for entry in entries):
        raise ValueError(f"Command manifest {source} contains a non-object entry.")

    return t.cast("list[t.Mapping[str, t.Any]]", entries)


def discover_manifests(
    root: str | os.PathLike[str],
    *,
    filename: str = MANIFEST_FILENAME,
) -> list[LazyCommandManifest]:
    """Read all command manifests below ``root`` without importing commands.

    Manifest paths are visited in sorted filesystem order. The returned
    manifests retain that source ordering through :attr:`LazyCommandManifest.source`
    and :attr:`LazyCommandManifest.sequence`.
    """
    root_path = os.fspath(root)

    if not os.path.isdir(root_path):
        raise FileNotFoundError(f"Plugin manifest directory does not exist: {root}")

    manifests: list[LazyCommandManifest] = []

    for directory, directory_names, file_names in os.walk(root_path):
        directory_names.sort()
        file_names.sort()
        directory_names[:] = [
            directory_name
            for directory_name in directory_names
            if directory_name not in _EXCLUDED_DIRECTORIES
        ]

        for file_name in file_names:
            if file_name != filename:
                continue

            source = os.path.join(directory, file_name)
            if not os.path.isfile(source):
                continue

            try:
                with open(source, encoding="utf-8") as manifest_file:
                    data = json.load(manifest_file)
            except json.JSONDecodeError as e:
                raise ValueError(
                    f"Invalid JSON in command manifest {source}: {e}"
                ) from e
            except OSError as e:
                raise OSError(f"Cannot read command manifest {source}: {e}") from e

            for sequence, entry in enumerate(_manifest_entries(data, source)):
                manifests.append(
                    LazyCommandManifest.from_data(
                        entry, source=source, sequence=sequence
                    )
                )

    return manifests


def _precedence_key(manifest: LazyCommandManifest) -> tuple[int, str, int]:
    return manifest.priority, manifest.source, manifest.sequence


def resolve_duplicate_manifests(
    manifests: cabc.Iterable[LazyCommandManifest],
) -> list[LazyCommandManifest]:
    """Choose one manifest per command name with a stable precedence rule.

    Higher ``priority`` wins. Equal priorities are resolved by deterministic
    source path and entry sequence order; the later stable entry wins. The
    resulting list is sorted by command name for registration.
    """
    winners: dict[str, LazyCommandManifest] = {}

    ordered = sorted(
        manifests,
        key=lambda manifest: (
            manifest.source,
            manifest.sequence,
            manifest.name,
        ),
    )

    for manifest in ordered:
        current = winners.get(manifest.name)

        if current is None or _precedence_key(manifest) > _precedence_key(current):
            winners[manifest.name] = manifest

    return [winners[name] for name in sorted(winners)]


def register_lazy_commands(
    group: Group,
    manifests: cabc.Iterable[LazyCommandManifest],
) -> list[LazyCommand]:
    """Register resolved manifests on ``group`` through ``Group.add_command``."""
    resolved = resolve_duplicate_manifests(manifests)
    return [manifest.register(group) for manifest in resolved]


def scan_and_register_lazy_commands(
    group: Group,
    root: str | os.PathLike[str],
    *,
    filename: str = MANIFEST_FILENAME,
) -> list[LazyCommand]:
    """Discover manifests under ``root`` and register their lazy commands."""
    return register_lazy_commands(group, discover_manifests(root, filename=filename))
