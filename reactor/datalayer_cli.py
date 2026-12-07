# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""`datalayer reactor`: the `reactor` command, inside the Datalayer CLI.

The reactor ships its own command line, `reactor`; installed beside the
Datalayer CLI it registers itself there too, through the ``datalayer.cli``
entry point every extension of that CLI uses::

    [project.entry-points."datalayer.cli"]
    reactor = "reactor.datalayer_cli:plugin"

`datalayer reactor …` is `reactor …`: the same commands, options and help,
the extensions installed beside it included. The reactor's application is
started only when the command runs, so the Datalayer CLI's other commands do
not pay for discovering its extensions a second time.
"""

from __future__ import annotations

import sys
from typing import Any

import typer

from .types import PluginManifest

manifest = PluginManifest(
    name="reactor",
    version="1.0.0",
    description="The `reactor` command line, as `datalayer reactor`.",
    author="Datalayer",
    emoji="⚛️",
    tags=["cli"],
)


def run_reactor_cli(ctx: typer.Context) -> None:
    """Serve and inspect a Datalayer Reactor platform: `reactor`, with its own options and help."""
    from .cli import main

    # The process's own arguments are given back, whatever `reactor` ends with.
    original = sys.argv
    sys.argv = ["reactor", *ctx.args]
    try:
        main()
    finally:
        sys.argv = original


class ReactorDatalayerCliExtension:
    """Registers `reactor` as a command of the Datalayer CLI."""

    def provide_cli(self, cli: Any) -> None:
        cli.command(
            "reactor",
            help="Serve and inspect a Datalayer Reactor platform: the `reactor` command, with its own options and help.",
            context_settings={
                "allow_extra_args": True,
                "ignore_unknown_options": True,
                # Everything after `reactor` is the reactor's, a nested
                # command's `--` included: nothing is parsed here.
                "allow_interspersed_args": False,
                "help_option_names": [],
            },
        )(run_reactor_cli)


def plugin() -> tuple[PluginManifest, ReactorDatalayerCliExtension]:
    """What the `datalayer.cli` entry point resolves to."""
    return manifest, ReactorDatalayerCliExtension()
