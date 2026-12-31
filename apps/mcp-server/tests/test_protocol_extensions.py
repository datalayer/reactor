# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""What every protocol extension needs from the host.

A plugin contributes what a server speaks beyond the core protocol; every
server the host builds carries it; a client is asked what it declared, in the
form its revision has; and what the host advertises is read from what was
contributed.

Launch the tests:
```
$ pytest tests/test_protocol_extensions.py -v
```
"""

from __future__ import annotations

from typing import Any

import pytest
from mcp.server.extension import Extension, MethodBinding
from mcp.server.mcpserver import Context, MCPServer
from mcp.types import RequestParams
from mcp_protocol_helpers import LEGACY, MODERN, connected, text_of
from reactor import ExtensionManifest, PluginManifest, ReactorExtension, define_contribution_point

from reactor_mcp_server import (
    PROTOCOL_EXTENSIONS,
    McpExtension,
    ProtocolExtension,
    Toolset,
    build_host,
    client_settings,
    client_supports,
    on_protocol,
    parse_selection,
    tool,
)

ECHO = "com.example/echo"


class Echo(Extension):
    """An SDK extension as a server would write one: a method and a setting."""

    identifier = ECHO

    def settings(self) -> dict[str, Any]:
        return {"loud": True}

    def methods(self):
        async def echo(ctx: Any, params: Any) -> dict[str, Any]:
            return {"declared": client_supports(ctx, ECHO)}

        return [MethodBinding("echo/say", RequestParams, echo)]


class Speaks(McpExtension):
    """A plugin that makes every server of its host speak `com.example/echo`."""

    def manifest(self) -> PluginManifest:
        return PluginManifest(name="speaks", version="1.0.0", activation_events=[on_protocol()])

    def toolsets(self):
        return ()

    def protocol_extensions(self):
        return (Echo(),)


class Notes(McpExtension):
    def manifest(self) -> PluginManifest:
        return PluginManifest(name="notes", version="1.0.0")

    @tool()
    async def asks(self, ctx: Context) -> str:
        """Whether the caller declared the echo extension, and with what."""
        settings = client_settings(ctx, ECHO)
        return f"{client_supports(ctx, ECHO)} {dict(settings) if settings is not None else None}"


class Benchmarks(McpExtension):
    def manifest(self) -> PluginManifest:
        return PluginManifest(name="benchmarks", version="1.0.0")

    def toolsets(self):
        return (Toolset(name="benchmarks", default=False),)

    @tool()
    async def run(self) -> str:
        """Run."""
        return "ran"


class TestEveryServerCarriesThem:
    def test_a_host_without_any_serves_the_core_protocol(self) -> None:
        built = build_host([Notes()]).build()
        assert built.extensions == ()
        assert "extensions" not in built.protocol["capabilities"]

    def test_the_plugin_is_held_until_the_host_reads_what_it_speaks(self) -> None:
        host = build_host([Notes(), Speaks()])
        held = {plugin["name"]: plugin["activated"] for plugin in host.platform.list_plugins()}
        assert held == {"notes": True, "speaks": False}
        host.build()
        assert all(plugin["activated"] for plugin in host.platform.list_plugins())

    def test_each_selection_and_each_tenant_gets_them(self) -> None:
        host = build_host([Notes(), Benchmarks(), Speaks()])
        for built in (
            host.build(),
            host.build(parse_selection("only=benchmarks")),
            host.build(tenant_id="acme"),
        ):
            assert [item.identifier for item in built.extensions] == [ECHO]
            assert built.protocol["extensions"] == {ECHO: {"loud": True}}

    def test_one_registered_after_a_server_was_built_is_served(self) -> None:
        host = build_host([Notes()])
        assert host.build().extensions == ()
        host.add(Speaks())
        assert [item.identifier for item in host.build().extensions] == [ECHO]

    def test_a_factory_that_drops_them_is_refused(self) -> None:
        host = build_host(
            [Notes(), Speaks()],
            server_factory=lambda name, instructions, extensions: MCPServer(name=name),
        )
        with pytest.raises(ValueError, match="without com.example/echo"):
            host.build()

    def test_one_extension_is_served_once(self) -> None:
        class Again(Speaks):
            def manifest(self) -> PluginManifest:
                return PluginManifest(name="again", version="1.0.0")

        host = build_host([Notes(), Speaks(), Again()])
        with pytest.raises(ValueError, match="contributed twice"):
            host.build()

    def test_a_reactor_extension_groups_its_plugins(self) -> None:
        speaks = Speaks()
        host = build_host(
            [Notes(), ReactorExtension(ExtensionManifest(name="echo"), [(speaks.manifest(), speaks)])]
        )
        assert host.platform.list_extensions()[0]["plugins"] == ["speaks"]
        assert PROTOCOL_EXTENSIONS.id in host.platform.list_plugins()[1]["contribution_points"]
        assert [item.identifier for item in host.build().extensions] == [ECHO]


class TestWhatWasDeclaredIsServedOrRefused:
    def test_a_task_tool_without_the_tasks_extension_is_refused(self) -> None:
        class Slow(McpExtension):
            def manifest(self) -> PluginManifest:
                return PluginManifest(name="slow", version="1.0.0")

            @tool(task="optional")
            async def crunch(self) -> str:
                """Crunch."""
                return "done"

        host = build_host([Slow()])
        with pytest.raises(ValueError, match="crunch declares task='optional'"):
            host.build()
        with pytest.raises(ValueError, match="crunch declares task='optional'"):
            host.check()

    def test_a_tool_with_a_page_without_the_apps_extension_is_refused(self) -> None:
        class Board(McpExtension):
            def manifest(self) -> PluginManifest:
                return PluginManifest(name="board", version="1.0.0")

            @tool(ui="ui://board/view.html")
            async def show(self) -> str:
                """Show."""
                return "shown"

        with pytest.raises(ValueError, match="show declares ui="):
            build_host([Board()]).build()

    def test_a_contribution_nobody_reads_is_refused(self) -> None:
        nowhere = define_contribution_point("mcp.nowhere")

        class Lost(Notes):
            def contributions(self):
                return [(nowhere, object())]

        with pytest.raises(ValueError, match="notes contributed at mcp.nowhere"):
            build_host([Lost()]).build()

    def test_a_task_mode_is_one_of_two(self) -> None:
        with pytest.raises(ValueError, match="task is 'optional', 'required' or None"):
            tool(task="maybe")(lambda: None)
        with pytest.raises(ValueError, match="ui is a ui:// URI"):
            tool(ui="https://example.com")(lambda: None)


class TestNegotiation:
    """Both forms: per request (2026-07-28), and once in `initialize`."""

    @pytest.mark.parametrize("mode", [MODERN, LEGACY])
    async def test_a_client_that_declared_it_is_seen(self, mode: str) -> None:
        server = build_host([Notes(), Speaks()]).build().server
        async with connected(server, mode, declares=[ECHO]) as session:
            assert text_of(await session.call("asks")) == "True {}"
            assert (await session.request("echo/say"))["declared"] is True

    @pytest.mark.parametrize("mode", [MODERN, LEGACY])
    async def test_a_client_that_declared_nothing_is_not(self, mode: str) -> None:
        server = build_host([Notes(), Speaks()]).build().server
        async with connected(server, mode) as session:
            assert text_of(await session.call("asks")) == "False None"
            assert (await session.request("echo/say"))["declared"] is False

    def test_the_request_envelope_is_read_where_the_sdk_recorded_nothing(self) -> None:
        class Bare:
            session = None
            meta = {
                "io.modelcontextprotocol/clientCapabilities": {
                    "extensions": {ECHO: {"volume": 11}}
                }
            }

        assert client_supports(Bare(), ECHO)
        assert client_settings(Bare(), ECHO) == {"volume": 11}
        assert not client_supports(Bare(), "com.example/other")
        assert client_settings(Bare(), "com.example/other") is None


class TestDiscoveryIsReadFromWhatWasContributed:
    async def test_server_discover_answers_what_the_host_describes(self) -> None:
        host = build_host([Notes(), Speaks()], name="tests")
        described = host.describe_protocol()
        async with connected(host.build().server, MODERN) as session:
            discovered = await session.request("server/discover")
        assert discovered["capabilities"]["extensions"] == {ECHO: {"loud": True}}
        assert discovered["capabilities"] == described["capabilities"]
        assert described["name"] == "tests"
        assert "2026-07-28" in described["protocolVersions"]
        assert "2025-11-25" in described["protocolVersions"]

    async def test_initialize_answers_them_too(self) -> None:
        server = build_host([Notes(), Speaks()]).build().server
        async with connected(server, LEGACY) as session:
            capabilities = session.client.server_capabilities
        assert capabilities.extensions == {ECHO: {"loud": True}}

    def test_it_is_made_with_the_server_and_kept(self) -> None:
        host = build_host([Notes(), Speaks()])
        assert host.describe_protocol() is host.describe_protocol()

    def test_an_extension_adds_what_it_had_before_it_was_one(self) -> None:
        class Old(ProtocolExtension):
            identifier = "com.example/old"

            def capabilities(self, build):
                return {"old": {"ready": True}}

            def card(self, build):
                return {"keys": ["k1"]}

        class Olden(Speaks):
            def protocol_extensions(self):
                return (Old(),)

        described = build_host([Notes(), Olden()]).describe_protocol()
        assert described["capabilities"]["old"] == {"ready": True}
        assert described["extensionsInfo"] == {"com.example/old": {"keys": ["k1"]}}
