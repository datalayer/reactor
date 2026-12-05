# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""What a reactor says on a terminal while it starts.

One place for the startup output of `reactor` (and of any host served through
:func:`reactor.host.serve`): a header, the extensions discovered, what each
plugin says as it starts, and the address the server listens on.

Plugins speak through :func:`plugin_echo` rather than ``print``, so their lines
come out tagged and styled like the host's own::

    from reactor.console import plugin_echo

    class MyPlugin:
        @hookimpl
        def on_reactor_start(self, tenant_id=None):
            plugin_echo("my-extension", "Markdown Tools started")

Everything goes through `rich <https://rich.readthedocs.io>`_, which drops the
colours when the output is not a terminal or ``NO_COLOR`` is set, so a log file
or a pipe reads as plain text.

@module reactor.console
"""

from __future__ import annotations

import zlib
from importlib.metadata import PackageNotFoundError, version
from typing import TYPE_CHECKING, Any

from rich.console import Console
from rich.table import Table
from rich.text import Text

if TYPE_CHECKING:
    from .reactor import PluginPlatform

#: Colours a plugin's tag is drawn in, picked by its name so it keeps one.
TAG_STYLES = ("cyan", "magenta", "green", "yellow", "blue", "bright_cyan", "bright_magenta")

_console: Console | None = None


def get_console() -> Console:
    """The console every startup line is written to (standard output)."""
    global _console
    if _console is None:
        _console = Console(highlight=False)
    return _console


def set_console(console: Console | None) -> None:
    """Replace the console — for tests, or a host that records its output."""
    global _console
    _console = console


def reactor_version() -> str | None:
    try:
        return version("datalayer_reactor")
    except PackageNotFoundError:
        return None


def tag_style(name: str) -> str:
    """The style of ``name``'s tag: stable across runs, distinct between names."""
    return TAG_STYLES[zlib.crc32(name.encode()) % len(TAG_STYLES)]


def print_header(subtitle: str | None = None) -> None:
    """``⚛️  Reactor 1.2.3 · subtitle``."""
    line = Text.assemble("⚛️  ", ("Reactor", "bold"))
    installed = reactor_version()
    if installed:
        line.append(f" {installed}", style="dim")
    if subtitle:
        line.append(f" · {subtitle}", style="dim")
    get_console().print(line)


def extensions_table(extensions: list[dict[str, Any]]) -> Table:
    """The discovered extensions: name, version, and the plugins each delivered."""
    table = Table(box=None, show_edge=False, pad_edge=False, padding=(0, 2, 0, 0), header_style="bold dim")
    table.add_column("", no_wrap=True)
    table.add_column("Extension", no_wrap=True)
    table.add_column("Version", style="dim", no_wrap=True)
    table.add_column("Plugins", style="dim")
    for extension in extensions:
        label = Text.assemble((extension["name"], f"bold {tag_style(extension['name'])}"))
        title = extension.get("display_name")
        if title and title != extension["name"]:
            label.append(f"  {title}")
        table.add_row(
            extension.get("emoji") or "🧩",
            label,
            extension.get("version") or "",
            str(len(extension.get("plugins") or [])),
        )
    return table


def print_extensions(platform: PluginPlatform, names: list[str]) -> None:
    """The extensions ``names`` of ``platform``, as a compact table."""
    console = get_console()
    if not names:
        console.print("🧩 [dim]No extensions installed in this environment.[/dim]")
        return
    wanted = set(names)
    extensions = [extension for extension in platform.list_extensions() if extension["name"] in wanted]
    console.print(Text.assemble("🧩 ", ("Extensions", "bold"), (f" ({len(extensions)})", "dim")))
    console.print(extensions_table(extensions))


def plugin_echo(name: str, message: str) -> None:
    """One line from a plugin, tagged with ``name``: ``  ▸ cms-pro  AI Writing Assistant started``."""
    get_console().print(Text.assemble("  ▸ ", (name, f"bold {tag_style(name)}"), "  ", message))


def serving_url(host: str, port: int) -> str:
    """The address to open for a server bound to ``host``:``port``."""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    return f"http://{host}:{port}"


def print_serving(host: str, port: int) -> None:
    """``🚀 Serving on http://127.0.0.1:8787``, once the socket is bound."""
    url = serving_url(host, port)
    line = Text.assemble("🚀 ", ("Serving on ", "bold"), (url, "bold green underline"))
    if host in ("0.0.0.0", "::"):
        line.append("  (every interface)", style="dim")
    get_console().print(line)
