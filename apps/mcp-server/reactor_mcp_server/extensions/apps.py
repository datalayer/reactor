# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""MCP Apps: a tool whose answer a host can show as a page.

The MCP Apps extension (``io.modelcontextprotocol/ui``), as a reactor
extension. A server's plugin contributes its pages (:data:`UI_RESOURCES`)
and names one on a tool::

    class Teams(McpExtension):
        def contributions(self):
            return [(UI_RESOURCES, UiResource("ui://teams/join.html", JOIN_HTML))]

        @tool(ui="ui://teams/join.html")
        async def join_team(self, team: str) -> str:
            return f"Joined {team}"          # what a client without pages reads

The page is served as ``text/html;profile=mcp-app`` with its ``_meta.ui``
(``csp``, ``permissions``, ``domain``, ``prefersBorder``), and the tool is
listed with ``_meta.ui.resourceUri``: what a host needs to render the page
in a sandboxed frame and hand it the tool's result.

**A tool with a page still answers text.** A client that did not declare the
extension is listed the same tool and shows what it returned; a tool that
wants to answer differently asks :func:`client_supports_ui`.

Everything is decided when a server is built: a tool naming a page nobody
contributed is refused there, not found missing by a host.

@module reactor_mcp_server.extensions.apps
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Optional, Sequence

from mcp.server.apps import (
    APP_MIME_TYPE,
    EXTENSION_ID,
    Apps,
    ResourceCsp,
    ResourcePermissions,
    client_supports_apps,
)
from mcp.server.extension import Extension
from reactor import ExtensionManifest, PluginManifest, ReactorExtension, define_contribution_point

from reactor_mcp_server.extension import McpExtension
from reactor_mcp_server.points import on_protocol
from reactor_mcp_server.protocol import ProtocolBuild, ProtocolExtension
from reactor_mcp_server.tools import ToolSpec

__all__ = [
    "APP_MIME_TYPE",
    "UI_EXTENSION",
    "UI_RESOURCES",
    "AppsPlugin",
    "AppsProtocol",
    "ResourceCsp",
    "ResourcePermissions",
    "UiResource",
    "client_supports_ui",
    "extension",
]

#: The extension identifier.
UI_EXTENSION = EXTENSION_ID

#: The pages a server offers: :class:`UiResource`, by URI.
UI_RESOURCES = define_contribution_point("mcp.ui.resources")


@dataclass(frozen=True)
class UiResource:
    """A page a host renders for a tool."""

    #: ``ui://server/page.html``: what a tool names in ``@tool(ui=…)``.
    uri: str
    #: The HTML document.
    html: str
    #: The origins the page may reach (``_meta.ui.csp``). None: none.
    csp: Optional[ResourceCsp] = None
    #: What the frame may use: camera, microphone, geolocation, clipboard.
    permissions: Optional[ResourcePermissions] = None
    #: Whether the host should draw a border around the page.
    prefers_border: Optional[bool] = None
    #: A dedicated origin for the page, where a host gives one.
    domain: Optional[str] = None
    name: str = ""
    title: str = ""
    description: str = ""

    def __post_init__(self) -> None:
        if not self.uri.startswith("ui://"):
            raise ValueError(f"A ui resource is a ui:// URI, not {self.uri!r}")
        if not self.html:
            raise ValueError(f"The ui resource {self.uri} has no HTML")


def client_supports_ui(ctx: Any) -> bool:
    """Whether the client of this request renders pages: it declared the
    extension with the ``text/html;profile=mcp-app`` mime type. For a tool
    that answers a client without pages differently."""
    return client_supports_apps(ctx)


class AppsProtocol(ProtocolExtension):
    """The apps extension on a host."""

    identifier = UI_EXTENSION
    tool_fields = frozenset({"ui"})

    def _pages(self, build: ProtocolBuild) -> dict[str, UiResource]:
        pages: dict[str, UiResource] = {}
        for value in build.values(UI_RESOURCES):
            if not isinstance(value, UiResource):
                raise ValueError(f"{value!r} was contributed as a ui resource and is not one")
            if value.uri in pages:
                raise ValueError(f"The ui resource {value.uri} was contributed twice")
            pages[value.uri] = value
        return pages

    def tool(self, spec: ToolSpec, build: ProtocolBuild) -> ToolSpec:
        if not spec.ui:
            return spec
        if "ui" in spec.meta:
            raise ValueError(
                f"Tool {spec.name}: _meta.ui is written from ui=…, not given in meta"
            )
        return replace(spec, meta={**spec.meta, "ui": {"resourceUri": spec.ui}})

    def extension(self, build: ProtocolBuild) -> Extension:
        pages = self._pages(build)
        for spec in build.tools:
            if spec.ui and spec.ui not in pages:
                raise ValueError(
                    f"Tool {spec.name} shows {spec.ui}, which nobody contributed: "
                    "contribute a UiResource with that URI (UI_RESOURCES)"
                )
        apps = Apps()
        for page in pages.values():
            apps.add_html_resource(
                page.uri,
                page.html,
                name=page.name or None,
                title=page.title or None,
                description=page.description or None,
                csp=page.csp,
                permissions=page.permissions,
                domain=page.domain,
                prefers_border=page.prefers_border,
            )
        return apps


class AppsPlugin(McpExtension):
    """The plugin that makes a host serve pages."""

    def __init__(self) -> None:
        self.protocol = AppsProtocol()

    def manifest(self) -> PluginManifest:
        from reactor_mcp_server import __version__  # noqa: PLC0415

        return PluginManifest(
            name="mcp-apps",
            version=__version__,
            display_name="MCP Apps",
            description="Pages a host renders for a tool (io.modelcontextprotocol/ui)",
            activation_events=[on_protocol()],
            contribution_points=[UI_RESOURCES.id],
        )

    def toolsets(self) -> Sequence[Any]:
        return ()

    def protocol_extensions(self) -> Sequence[Any]:
        return (self.protocol,)


def extension() -> ReactorExtension:
    """The MCP Apps extension, for ``McpHost.add`` and the entry point
    ``reactor.mcp.extensions``."""
    plugin = AppsPlugin()
    return ReactorExtension(
        manifest=ExtensionManifest(
            name="mcp-apps",
            display_name="MCP Apps",
            description="Pages a host renders for a tool",
        ),
        plugins=[(plugin.manifest(), plugin)],
    )
