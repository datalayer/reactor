# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""`datalayer reactor` is `reactor`: the plugin the Datalayer CLI discovers."""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path

import typer
from typer.testing import CliRunner

from reactor import datalayer_cli


def test_the_entry_point_advertises_the_plugin() -> None:
    pyproject = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text()
    )
    points = pyproject["project"]["entry-points"]["datalayer.cli"]
    assert points == {"reactor": "reactor.datalayer_cli:plugin"}


def test_datalayer_reactor_runs_reactor_with_its_arguments(monkeypatch) -> None:
    seen: list[list[str]] = []
    monkeypatch.setattr("reactor.cli.main", lambda: seen.append(list(sys.argv)))
    host = typer.Typer()

    @host.callback()
    def root() -> None:
        """A host CLI."""

    manifest, extension = datalayer_cli.plugin()
    assert manifest.name == "reactor"
    extension.provide_cli(host)
    result = CliRunner().invoke(host, ["reactor", "extensions", "list", "--help"])
    assert result.exit_code == 0, result.output
    assert seen == [["reactor", "extensions", "list", "--help"]]
