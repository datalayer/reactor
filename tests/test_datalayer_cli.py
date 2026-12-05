# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""`datalayer reactor` is `reactor`: the plugin the Datalayer CLI discovers."""

from __future__ import annotations

import sys
from importlib.metadata import entry_points

import typer
from typer.testing import CliRunner

from reactor import datalayer_cli


def test_the_entry_point_advertises_the_plugin() -> None:
    points = {point.name: point.value for point in entry_points(group="datalayer.cli")}
    assert points.get("reactor") == "reactor.datalayer_cli:plugin"


def _host() -> typer.Typer:
    host = typer.Typer()

    @host.callback()
    def root() -> None:
        """A host CLI."""

    manifest, extension = datalayer_cli.plugin()
    assert manifest.name == "reactor"
    extension.provide_cli(host)
    return host


def _run(monkeypatch, argv: list[str]) -> list[list[str]]:
    seen: list[list[str]] = []
    monkeypatch.setattr("reactor.cli.main", lambda: seen.append(list(sys.argv)))
    result = CliRunner().invoke(_host(), argv)
    assert result.exit_code == 0, result.output
    return seen


def test_datalayer_reactor_runs_reactor_with_its_arguments(monkeypatch) -> None:
    seen = _run(monkeypatch, ["reactor", "extensions", "list", "--help"])
    assert seen == [["reactor", "extensions", "list", "--help"]]


def test_a_nested_commands_separator_reaches_reactor(monkeypatch) -> None:
    seen = _run(monkeypatch, ["reactor", "commands", "run", "some-command", "--", "--help"])
    assert seen == [["reactor", "commands", "run", "some-command", "--", "--help"]]


def test_the_process_arguments_are_given_back(monkeypatch) -> None:
    before = list(sys.argv)
    _run(monkeypatch, ["reactor", "extensions", "list"])
    assert sys.argv == before


def test_the_process_arguments_are_given_back_when_reactor_exits(monkeypatch) -> None:
    before = list(sys.argv)

    def exits() -> None:
        raise SystemExit(2)

    monkeypatch.setattr("reactor.cli.main", exits)
    CliRunner().invoke(_host(), ["reactor", "nope"])
    assert sys.argv == before
