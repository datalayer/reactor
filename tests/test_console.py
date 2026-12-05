# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""What `reactor` prints while it starts, and how it is served.

Two things are pinned here. The output: a header, the extensions as a table,
plugins' lines tagged with their name, the address once bound — and plain text
when the output is not a terminal. And the serving: bare `reactor` used to hand
`serve` its `typer.Option` objects, every one truthy, so `reload` was on and
uvicorn exited at once asking for an import string.
"""

from __future__ import annotations

import io
import json

import pytest
from fastapi import FastAPI
from rich.console import Console
from typer.testing import CliRunner

from reactor import PluginManifest, PluginPlatform, console, create_reactor_host, host
from reactor.cli import app as reactor_cli
from reactor.extensions import ExtensionManifest, ReactorExtension


@pytest.fixture
def output():
    """The startup console, recorded, as it would be in a pipe (no colours)."""
    buffer = io.StringIO()
    console.set_console(Console(file=buffer, width=100, highlight=False))
    yield buffer
    console.set_console(None)


def platform_with(name: str = "cms-pro", title: str = "Pro", version: str = "0.1.0") -> PluginPlatform:
    platform = PluginPlatform(extension_group="nothing.installed.here")
    platform.register_extension_object(
        ReactorExtension(
            manifest=ExtensionManifest(name=name, display_name=title, emoji="⭐", version=version),
            plugins=[(PluginManifest(name=f"{name}.writer", version="1.0.0"), object())],
        )
    )
    return platform


def test_the_extensions_print_as_a_table(output: io.StringIO) -> None:
    console.print_extensions(platform_with(), ["cms-pro"])
    text = output.getvalue()
    assert "🧩 Extensions (1)" in text
    [row] = [line for line in text.splitlines() if "cms-pro" in line]
    assert row.split() == ["⭐", "cms-pro", "Pro", "0.1.0", "1"]


def test_no_extensions_says_so(output: io.StringIO) -> None:
    console.print_extensions(platform_with(), [])
    assert "No extensions installed" in output.getvalue()


def test_a_plugin_line_is_tagged_with_its_name(output: io.StringIO) -> None:
    console.plugin_echo("cms", "Markdown Tools started")
    assert output.getvalue() == "  ▸ cms  Markdown Tools started\n"


def test_the_header_and_the_address(output: io.StringIO) -> None:
    console.print_header("serving")
    console.print_serving("127.0.0.1", 8787)
    console.print_serving("0.0.0.0", 9000)
    lines = output.getvalue().splitlines()
    assert lines[0].startswith("⚛️  Reactor") and lines[0].endswith("· serving")
    assert lines[1] == "🚀 Serving on http://127.0.0.1:8787"
    assert lines[2] == "🚀 Serving on http://0.0.0.0:9000  (every interface)"
    assert "\x1b[" not in output.getvalue()


def test_ipv6_addresses_are_bracketed() -> None:
    assert console.serving_url("::1", 8787) == "http://[::1]:8787"


def test_a_tag_keeps_its_colour() -> None:
    assert console.tag_style("cms-pro") == console.tag_style("cms-pro")
    assert console.tag_style("cms-pro") in console.TAG_STYLES


def test_colours_on_a_terminal_and_none_with_no_color(monkeypatch) -> None:
    terminal = io.StringIO()
    console.set_console(Console(file=terminal, force_terminal=True, highlight=False))
    try:
        console.plugin_echo("cms", "started")
        assert "\x1b[" in terminal.getvalue()
        monkeypatch.setenv("NO_COLOR", "1")
        plain = io.StringIO()
        console.set_console(Console(file=plain, force_terminal=True, highlight=False))
        console.plugin_echo("cms", "started")
        assert "\x1b[3" not in plain.getvalue()
    finally:
        console.set_console(None)


def test_a_host_announces_what_it_discovered_before_starting() -> None:
    seen: list[tuple[PluginPlatform, list[str]]] = []
    platform = PluginPlatform(extension_group="nothing.installed.here")
    create_reactor_host(platform, discover=True, announce=lambda p, names: seen.append((p, names)))
    assert seen == [(platform, [])]


# Serving.


def capture_serve(monkeypatch) -> list[dict]:
    calls: list[dict] = []

    def fake(build_app, kwargs=None, **options):
        calls.append({"build_app": build_app, "kwargs": kwargs, **options})

    monkeypatch.setattr("reactor.host.serve_factory", fake)
    return calls


def test_bare_reactor_serves_with_the_real_defaults(monkeypatch, output) -> None:
    calls = capture_serve(monkeypatch)
    result = CliRunner().invoke(reactor_cli, [])
    assert result.exit_code == 0, result.output
    [call] = calls
    assert call["build_app"] is host.create_base_app
    assert call["kwargs"] == {"with_ui": True, "ui": None, "announce": True}
    assert (call["host"], call["port"], call["reload"]) == ("127.0.0.1", 8787, False)
    assert "Reactor" in output.getvalue()


def test_serve_reload_is_passed_through(monkeypatch, output) -> None:
    calls = capture_serve(monkeypatch)
    result = CliRunner().invoke(reactor_cli, ["serve", "--port", "9000", "--reload", "--no-ui"])
    assert result.exit_code == 0, result.output
    [call] = calls
    assert call["kwargs"]["with_ui"] is False
    assert (call["port"], call["reload"]) == (9000, True)


def test_reload_with_an_application_object_is_refused() -> None:
    with pytest.raises(ValueError, match="import string"):
        host.run_reactor_host(FastAPI(), reload=True)


def test_serve_factory_reloads_through_an_import_string(monkeypatch) -> None:
    runs: list[tuple] = []
    monkeypatch.setattr("reactor.host.run_reactor_host", lambda app, **options: runs.append((app, options)))
    monkeypatch.delenv(host.FACTORY_ENVIRONMENT, raising=False)
    host.serve_factory(host.create_base_app, {"with_ui": False}, port=9000, reload=True)
    [(app, options)] = runs
    assert app == "reactor.host:app_from_environment"
    assert options == {"host": "127.0.0.1", "port": 9000, "reload": True, "factory": True}
    assert json.loads(host.os.environ[host.FACTORY_ENVIRONMENT]) == {
        "factory": "reactor.host:create_base_app",
        "kwargs": {"with_ui": False},
    }


def test_serve_factory_without_reload_builds_the_application(monkeypatch) -> None:
    runs: list[tuple] = []
    monkeypatch.setattr("reactor.host.run_reactor_host", lambda app, **options: runs.append((app, options)))
    built = FastAPI()
    host.serve_factory(lambda **kwargs: built, port=9000)
    assert runs == [(built, {"host": "127.0.0.1", "port": 9000})]


def test_a_local_factory_cannot_reload() -> None:
    def build() -> FastAPI:
        return FastAPI()

    with pytest.raises(ValueError, match="module-level"):
        host.serve_factory(build, reload=True)


def test_the_reloading_process_rebuilds_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv(
        host.FACTORY_ENVIRONMENT,
        json.dumps({"factory": "fastapi:FastAPI", "kwargs": {"title": "Rebuilt"}}),
    )
    assert host.app_from_environment().title == "Rebuilt"
