# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""MCP Apps: a page contributed by a plugin, named by a tool.

Launch the tests:
```
$ pytest tests/test_apps_extension.py -v
```
"""

from __future__ import annotations

from typing import Any

import pytest
from mcp.client.extension import advertise
from mcp.server.mcpserver import Context
from mcp_protocol_helpers import LEGACY, MODERN, connected, text_of
from reactor import PluginManifest

from reactor_mcp_server import McpExtension, build_host, tool
from reactor_mcp_server.extensions import apps
from reactor_mcp_server.extensions.apps import (
    APP_MIME_TYPE,
    UI_EXTENSION,
    UI_RESOURCES,
    ResourceCsp,
    ResourcePermissions,
    UiResource,
    client_supports_ui,
)

JOIN = "ui://teams/join.html"
JOIN_HTML = "<!doctype html><html><body><button>Join</button></body></html>"
PAGE = UiResource(
    uri=JOIN,
    html=JOIN_HTML,
    title="Join a team",
    csp=ResourceCsp(connect_domains=["https://api.example.com"]),
    permissions=ResourcePermissions(clipboard_write={}),
    prefers_border=True,
)


class Teams(McpExtension):
    def manifest(self) -> PluginManifest:
        return PluginManifest(name="teams", version="1.0.0")

    def contributions(self):
        return ((UI_RESOURCES, PAGE),)

    @tool(ui=JOIN)
    async def join_team(self, team: str, ctx: Context) -> str:
        """Join a team."""
        return f"Joined {team}" + (" (shown)" if client_supports_ui(ctx) else "")

    @tool()
    async def quick(self) -> str:
        """An ordinary tool."""
        return "quick"


@pytest.fixture
def server() -> Any:
    return build_host([Teams(), apps.extension()]).build().server


async def tools_of(session: Any) -> dict[str, Any]:
    listed = await session.request("tools/list")
    return {item["name"]: item for item in listed["tools"]}


async def test_the_tool_names_its_page_and_the_page_is_served(server: Any) -> None:
    async with connected(server, MODERN, [UI_EXTENSION]) as session:
        discovered = await session.request("server/discover")
        tools = await tools_of(session)
        listed = await session.request("resources/list")
        read = await session.request("resources/read", {"uri": JOIN})
    assert UI_EXTENSION in discovered["capabilities"]["extensions"]
    assert tools["join_team"]["_meta"] == {"ui": {"resourceUri": JOIN}}
    assert "_meta" not in tools["quick"]
    [resource] = [item for item in listed["resources"] if item["uri"] == JOIN]
    assert resource["mimeType"] == APP_MIME_TYPE and resource["title"] == "Join a team"
    [content] = read["contents"]
    assert content["mimeType"] == APP_MIME_TYPE and content["text"] == JOIN_HTML
    assert content["_meta"] == {
        "ui": {
            "csp": {"connectDomains": ["https://api.example.com"]},
            "permissions": {"clipboardWrite": {}},
            "prefersBorder": True,
        }
    }


async def test_a_tool_with_a_page_still_answers_text(server: Any) -> None:
    async with connected(server, MODERN) as session:
        tools = await tools_of(session)
        plain = await session.call("join_team", {"team": "blue"})
    assert tools["join_team"]["_meta"] == {"ui": {"resourceUri": JOIN}}
    assert text_of(plain) == "Joined blue"


async def test_a_tool_knows_whether_the_client_shows_pages(server: Any) -> None:
    from mcp.client import Client  # noqa: PLC0415

    declared = [advertise(UI_EXTENSION, {"mimeTypes": [APP_MIME_TYPE]})]
    for mode in (MODERN, LEGACY):
        async with Client(server, mode=mode, extensions=declared, cache=None) as client:
            shown = await client.call_tool("join_team", {"team": "blue"})
        assert shown.content[0].text == "Joined blue (shown)"
    # Declared without the mime type: not a client that renders this page.
    async with connected(server, MODERN, [UI_EXTENSION]) as session:
        assert text_of(await session.call("join_team", {"team": "blue"})) == "Joined blue"


def test_it_is_an_extension_of_one_plugin_with_its_point() -> None:
    extension = apps.extension()
    assert extension.manifest.name == "mcp-apps"
    [(manifest, _plugin)] = extension.plugins
    assert manifest.contribution_points == [UI_RESOURCES.id]
    assert manifest.activation_events == ["onContributionPoint:mcp.protocol.extensions"]


def test_a_tool_with_a_page_needs_the_extension() -> None:
    with pytest.raises(ValueError, match="join_team declares ui"):
        build_host([Teams()]).build()


def test_a_page_nobody_contributed_is_refused() -> None:
    class Lost(McpExtension):
        def manifest(self) -> PluginManifest:
            return PluginManifest(name="lost", version="1.0.0")

        @tool(ui="ui://lost/page.html")
        async def lost(self) -> str:
            """Shows a page that is not there."""
            return "lost"

    with pytest.raises(ValueError, match="ui://lost/page.html, which nobody contributed"):
        build_host([Lost(), apps.extension()]).build()


def test_a_page_is_a_ui_uri_with_html_contributed_once() -> None:
    with pytest.raises(ValueError):
        UiResource(uri="https://example.com/page.html", html=JOIN_HTML)
    with pytest.raises(ValueError):
        UiResource(uri=JOIN, html="")

    class Again(McpExtension):
        def manifest(self) -> PluginManifest:
            return PluginManifest(name="again", version="1.0.0")

        def contributions(self):
            return ((UI_RESOURCES, PAGE),)

    with pytest.raises(ValueError):
        build_host([Teams(), Again(), apps.extension()]).build()
