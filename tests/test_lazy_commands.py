from __future__ import annotations

import pytest

import click
from click.lazy import LazyCommandManifest
from click.lazy import resolve_duplicate_manifests
from click.lazy import scan_and_register_lazy_commands


def _forbidden_loader() -> click.Command:
    raise AssertionError("lazy command must not be materialized during listing")


def _lazy_group() -> click.Group:
    cli = click.Group(name="cli", help="Server CLI")
    cli.add_command(
        click.LazyCommand(
            "zeta",
            _forbidden_loader,
            short_help="Zeta command",
        )
    )
    cli.add_command(
        click.LazyCommand(
            "alpha",
            _forbidden_loader,
            short_help="Alpha command",
        )
    )
    cli.add_command(
        click.LazyCommand(
            "hidden",
            _forbidden_loader,
            short_help="Hidden command",
            hidden=True,
        )
    )
    return cli


def _eager_group() -> click.Group:
    cli = click.Group(name="cli", help="Server CLI")

    @cli.command(name="zeta", short_help="Zeta command")
    def zeta() -> None:
        pass

    @cli.command(name="alpha", short_help="Alpha command")
    def alpha() -> None:
        pass

    @cli.command(name="hidden", hidden=True, short_help="Hidden command")
    def hidden() -> None:
        pass

    return cli


def test_lazy_help_matches_eager_help_without_loading(runner):
    lazy_result = runner.invoke(_lazy_group(), ["--help"])
    eager_result = runner.invoke(_eager_group(), ["--help"])

    assert lazy_result.exit_code == 0, lazy_result.output
    assert lazy_result.output == eager_result.output
    assert "Commands:\n" in lazy_result.output
    assert "alpha  Alpha command" in lazy_result.output
    assert "zeta   Zeta command" in lazy_result.output
    assert "hidden" not in lazy_result.output.split("Commands:", 1)[1]


def test_lazy_completion_uses_short_help_without_loading():
    cli = _lazy_group()
    ctx = click.Context(cli)

    items = cli.shell_complete(ctx, "")

    assert [(item.value, item.help) for item in items] == [
        ("alpha", "Alpha command"),
        ("zeta", "Zeta command"),
    ]

    matching = cli.shell_complete(ctx, "al")
    assert [(item.value, item.help) for item in matching] == [
        ("alpha", "Alpha command"),
    ]

    assert all(
        isinstance(command, click.LazyCommand) for command in cli.commands.values()
    )


def test_lazy_command_is_built_once_and_reused_for_200_calls(runner):
    builds = 0
    invocations = 0

    def factory() -> click.Command:
        nonlocal builds
        builds += 1

        @click.command(name="alpha")
        def alpha() -> None:
            nonlocal invocations
            invocations += 1
            click.echo("alpha")

        return alpha

    cli = click.Group(name="cli")
    cli.add_command(click.LazyCommand("alpha", factory, short_help="Alpha command"))

    for _ in range(200):
        result = runner.invoke(cli, ["alpha"])
        assert result.exit_code == 0, result.output
        assert result.output == "alpha\n"

    assert builds == 1
    assert invocations == 200

    resolved = cli.commands["alpha"]
    assert isinstance(resolved, click.Command)
    assert not isinstance(resolved, click.LazyCommand)

    ctx = click.Context(cli)
    assert cli.get_command(ctx, "alpha") is resolved


def test_lazy_subgroup_is_not_rebuilt_on_second_invocation(runner):
    builds = 0

    def build_outer() -> click.Group:
        nonlocal builds
        builds += 1
        outer = click.Group(name="outer")

        @outer.command(name="inner", short_help="Inner command")
        def inner() -> None:
            click.echo("inner")

        return outer

    cli = click.Group(name="cli")
    cli.add_command(click.LazyCommand("outer", build_outer, short_help="Outer group"))

    for _ in range(2):
        result = runner.invoke(cli, ["outer", "inner"])
        assert result.exit_code == 0, result.output
        assert result.output == "inner\n"

    assert builds == 1
    outer = cli.commands["outer"]
    assert isinstance(outer, click.Group)
    assert outer.commands["inner"] is outer.commands["inner"]


def test_unknown_command_suggestions_use_names_without_materializing(runner):
    loaded: set[str] = set()

    def loader(name: str) -> click.Command:
        def load() -> click.Command:
            loaded.add(name)
            return click.Command(name)

        return load

    cli = click.Group(name="cli")
    for name in ("push", "declare", "refine"):
        cli.add_command(
            click.LazyCommand(name, loader(name), short_help=f"{name} help")
        )

    result = runner.invoke(cli, ["pause"])

    assert result.exit_code == 2
    assert "No such command 'pause'." in result.output
    assert "Did you mean 'push'?" in result.output
    assert loaded == set()

    with pytest.raises(click.NoSuchCommand) as exc_info:
        cli.main(["pause"], standalone_mode=False)

    assert exc_info.value.possibilities == ["push"]


def test_help_works_when_lazy_dependency_module_is_missing(runner):
    cli = click.Group(name="cli")
    cli.add_command(
        click.LazyCommand.from_import_path(
            "cloud",
            "definitely_missing_cloud_sdk_for_click_tests:cli",
            short_help="Manage cloud resources",
        )
    )

    help_result = runner.invoke(cli, ["--help"])
    assert help_result.exit_code == 0, help_result.output
    assert "cloud" in help_result.output
    assert "Manage cloud resources" in help_result.output

    invoke_result = runner.invoke(cli, ["cloud"])
    assert invoke_result.exit_code == 1
    assert isinstance(invoke_result.exception, ModuleNotFoundError)


def test_lazy_import_path_loads_real_command(tmp_path, monkeypatch, runner):
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path / "lazy_plugin_module.py").write_text(
        "import click\n\n"
        "@click.command()\n"
        "def cli():\n"
        '    click.echo("imported command")\n',
        encoding="utf-8",
    )

    cli = click.Group(name="cli")
    cli.add_command(
        click.LazyCommand.from_import_path(
            "probe", "lazy_plugin_module:cli", short_help="Probe command"
        )
    )

    result = runner.invoke(cli, ["probe"])
    assert result.exit_code == 0, result.output
    assert result.output == "imported command\n"
    assert isinstance(cli.commands["probe"], click.Command)
    assert not isinstance(cli.commands["probe"], click.LazyCommand)


def test_duplicate_registration_keeps_existing_add_command_last_wins(runner):
    cli = click.Group(name="cli")
    cli.add_command(click.LazyCommand("shared", _forbidden_loader, short_help="first"))
    cli.add_command(click.LazyCommand("shared", _forbidden_loader, short_help="second"))

    result = runner.invoke(cli, ["--help"])
    assert result.exit_code == 0
    assert "shared  second" in result.output
    assert "first" not in result.output


def test_manifest_scan_uses_deterministic_duplicate_winner(tmp_path, runner):
    first = tmp_path / "aaa-plugin"
    second = tmp_path / "zzz-plugin"
    first.mkdir()
    second.mkdir()

    (first / "click-commands.json").write_text(
        '{"commands": ['
        '{"name":"shared","import_path":"aaa:cli","short_help":"A shared"},'
        '{"name":"alpha","import_path":"aaa:alpha","short_help":"Alpha"}'
        "]}\n",
        encoding="utf-8",
    )
    (second / "click-commands.json").write_text(
        '{"commands": ['
        '{"name":"shared","import_path":"zzz:cli","short_help":"Z shared",'
        '"priority":10},'
        '{"name":"beta","import_path":"zzz:beta","short_help":"Beta"}'
        "]}\n",
        encoding="utf-8",
    )

    cli = click.Group(name="cli")
    registered = scan_and_register_lazy_commands(cli, tmp_path)

    assert len(registered) == 3
    shared = cli.commands["shared"]
    assert isinstance(shared, click.LazyCommand)
    assert shared.short_help == "Z shared"

    result = runner.invoke(cli, ["--help"])
    assert result.exit_code == 0, result.output
    assert "alpha   Alpha" in result.output
    assert "beta    Beta" in result.output
    assert "shared  Z shared" in result.output
    assert "A shared" not in result.output


def test_duplicate_manifest_tie_break_is_stable():
    manifests = [
        LazyCommandManifest(
            name="shared",
            import_path="one:cli",
            short_help="one",
            source="/plugins/a/click-commands.json",
        ),
        LazyCommandManifest(
            name="shared",
            import_path="two:cli",
            short_help="two",
            source="/plugins/z/click-commands.json",
        ),
    ]

    winners = resolve_duplicate_manifests(manifests)
    assert len(winners) == 1
    assert winners[0].short_help == "two"


def test_command_collection_help_uses_source_metadata_without_loading(runner):
    loads = 0

    def loader() -> click.Command:
        nonlocal loads
        loads += 1
        return click.Command("remote")

    source = click.Group(name="source")
    source.add_command(click.LazyCommand("remote", loader, short_help="Remote command"))
    collection = click.CommandCollection(name="collection", sources=[source])

    result = runner.invoke(collection, ["--help"])
    assert result.exit_code == 0, result.output
    assert "remote  Remote command" in result.output
    assert loads == 0


def test_manifest_validation_rejects_missing_short_help(tmp_path):
    manifest = tmp_path / "click-commands.json"
    manifest.write_text('{"name":"bad","import_path":"bad:cli"}\n', encoding="utf-8")

    from click.lazy import discover_manifests

    with pytest.raises(ValueError, match="short_help"):
        discover_manifests(tmp_path)
