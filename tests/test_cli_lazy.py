# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""A plugin's command group listed by its name and line, imported when it runs."""

from __future__ import annotations

import re
import subprocess
import sys
import textwrap

import pytest
import typer
from typer.testing import CliRunner

import reactor
from reactor import PluginManifest, PluginPlatform
from reactor.cli import Typer, add_lazy_typer, extend

runner = CliRunner()

LINE = "Say hello, and count."


def plain(text: str) -> str:
    """The text a terminal shows: no colours (CI forces them on)."""
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


@pytest.fixture()
def lazy_module(tmp_path, monkeypatch):
    """A module of its own, so whether it was imported can be read in sys.modules."""
    package = tmp_path / "lazy_hello"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "cli.py").write_text(
        textwrap.dedent(
            '''
            import typer

            app = typer.Typer(help="Say hello, and count.\\n\\nThe long help of the group.")


            @app.callback()
            def main(loud: bool = typer.Option(False, "--loud", help="Shout.")) -> None:
                """Say hello, and count."""


            @app.command()
            def hello(name: str) -> None:
                """Greet someone."""
                typer.echo(f"hello {name}")


            @app.command()
            def count(upto: int = 2) -> None:
                """Count up."""
                typer.echo(" ".join(str(n) for n in range(1, upto + 1)))
            '''
        )
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    yield "lazy_hello.cli"
    for name in ("lazy_hello.cli", "lazy_hello"):
        sys.modules.pop(name, None)


def _host(target: str) -> typer.Typer:
    host = Typer(name="host")

    @host.command()
    def own() -> None:
        """The host's own command."""

    add_lazy_typer(host, f"{target}:app", name="hello-group", help=LINE)
    return host


def test_the_listing_imports_nothing(lazy_module):
    result = runner.invoke(_host(lazy_module), ["--help"])

    assert result.exit_code == 0, result.output
    assert "hello-group" in plain(result.output)
    assert LINE in plain(result.output)
    assert lazy_module not in sys.modules


def test_a_command_runs_with_its_options(lazy_module):
    host = _host(lazy_module)

    assert runner.invoke(host, ["hello-group", "hello", "Ada"]).output == "hello Ada\n"
    assert runner.invoke(host, ["hello-group", "--loud", "count", "--upto", "3"]).output == "1 2 3\n"
    assert lazy_module in sys.modules


def test_the_group_help_is_the_application_s(lazy_module):
    result = runner.invoke(_host(lazy_module), ["hello-group", "--help"])
    output = plain(result.output)

    assert result.exit_code == 0, output
    assert "The long help of the group." in output
    assert "Usage: host hello-group" in output
    # Alphabetical, as every reactor group: count before hello.
    assert output.index("│ count") < output.index("│ hello")


def test_a_plugin_registers_it_through_the_platform(lazy_module):
    class _Plugin:
        def provide_cli(self, cli) -> None:
            add_lazy_typer(cli, f"{lazy_module}:app", name="hello-group", help=LINE)

    platform = PluginPlatform()
    platform.register_plugin(PluginManifest(name="hello", version="1.0.0"), _Plugin())
    host = typer.Typer(name="host")

    @host.command()
    def own() -> None:
        """The host's own command."""

    assert extend(host, platform) == ["hello"]
    assert LINE in plain(runner.invoke(host, ["--help"]).output)
    assert lazy_module not in sys.modules
    assert runner.invoke(host, ["hello-group", "hello", "Grace"]).output == "hello Grace\n"


def test_an_application_that_cannot_be_imported_fails_its_command_only(lazy_module):
    host = _host(lazy_module)
    add_lazy_typer(host, "lazy_hello.missing:app", name="broken", help="Never there.")

    assert runner.invoke(host, ["--help"]).exit_code == 0
    assert runner.invoke(host, ["broken", "anything"]).exit_code != 0


def test_import_reactor_cli_loads_no_fastapi():
    code = "import sys, reactor.cli; print('fastapi' in sys.modules)"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)

    assert result.stdout.strip() == "False"


def test_every_public_name_is_importable():
    for name in reactor.__all__:
        assert getattr(reactor, name) is not None
    assert reactor.SlashCommandRegistry.__name__ == "SlashCommandRegistry"
    with pytest.raises(AttributeError):
        reactor.not_a_name  # noqa: B018


def test_the_registration_options_reach_the_loaded_group(lazy_module):
    host = Typer(name="host")
    add_lazy_typer(
        host,
        f"{lazy_module}:app",
        name="hello-group",
        help=LINE,
        context_settings={"help_option_names": ["-h", "--help"]},
    )

    result = runner.invoke(host, ["hello-group", "-h"])
    output = plain(result.output)

    assert result.exit_code == 0, output
    # The application's long help, not the listing's line only.
    assert "The long help of the group." in output
    assert runner.invoke(host, ["hello-group", "hello", "Ada"]).output == "hello Ada\n"


def test_a_registration_callback_replaces_the_application_s(lazy_module):
    calls = []
    host = Typer(name="host")
    add_lazy_typer(
        host,
        f"{lazy_module}:app",
        name="hello-group",
        help=LINE,
        callback=lambda: calls.append("registered"),
        invoke_without_command=True,
    )

    result = runner.invoke(host, ["hello-group"])

    assert result.exit_code == 0, result.output
    assert calls == ["registered"]


def test_sandbox_executor_is_importable_from_both_modules():
    from reactor.executor import SandboxExecutor
    from reactor.sandbox import SandboxExecutor as FromSandbox

    assert FromSandbox is SandboxExecutor


def test_import_reactor_cli_and_executor_load_no_fastapi():
    code = "import sys, reactor.cli, reactor.executor, reactor.reactor; print('fastapi' in sys.modules)"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)

    assert result.stdout.strip() == "False"
