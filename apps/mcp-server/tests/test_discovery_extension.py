# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""Discovery and authorization metadata: what a client reads before it
connects, written from what was contributed.

Launch the tests:
```
$ pytest tests/test_discovery_extension.py -v
```
"""

from __future__ import annotations

from typing import Any

import pytest
from mcp.types.version import HANDSHAKE_PROTOCOL_VERSIONS, MODERN_PROTOCOL_VERSIONS
from mcp_protocol_helpers import MODERN, connected, envelope, verifier
from reactor import PluginManifest
from starlette.testclient import TestClient

from reactor_mcp_server import (
    McpExtension,
    OAuthExtension,
    ProtectedResource,
    Toolset,
    build_host,
    create_mcp_app,
    on_toolset,
    tool,
)
from reactor_mcp_server.extensions import (
    apps,
    authorization,
    discovery,
    events,
    skills,
    tasks,
)
from reactor_mcp_server.extensions.apps import UI_EXTENSION, UI_RESOURCES, UiResource
from reactor_mcp_server.extensions.authorization import (
    CLIENT_CREDENTIALS,
    ENTERPRISE_MANAGED,
    GRANTS,
    Grant,
)
from reactor_mcp_server.extensions.discovery import CARD_MEDIA_TYPE, CARD_SCHEMA, ServerCard
from reactor_mcp_server.extensions.events import EVENT_TYPES, EVENTS_EXTENSION, EventType
from reactor_mcp_server.extensions.skills import SKILLS, SKILLS_EXTENSION, SkillDefinition
from reactor_mcp_server.extensions.tasks import TASKS_EXTENSION

BASE = "http://127.0.0.1:8000"
RESOURCE = ProtectedResource(
    resource="https://mcp.example.com/mcp",
    authorization_servers=("https://auth.example.com",),
    scopes_supported=("work:run",),
)


class Platform(McpExtension):
    """A server that declares one of everything."""

    def manifest(self) -> PluginManifest:
        return PluginManifest(name="platform", version="1.0.0")

    def toolsets(self):
        return (Toolset(name="platform"),)

    def contributions(self):
        return (
            (EVENT_TYPES, EventType(name="team.joined")),
            (
                SKILLS,
                SkillDefinition(name="handover", description="Hand over", instructions="Say it."),
            ),
            (UI_RESOURCES, UiResource("ui://teams/join.html", "<html></html>")),
            (GRANTS, CLIENT_CREDENTIALS),
            (GRANTS, ENTERPRISE_MANAGED),
        )

    @tool(task="optional", ui="ui://teams/join.html")
    async def join_team(self, team: str) -> str:
        """Join a team."""
        return f"Joined {team}"


def everything(card: Any = None) -> list[Any]:
    return [
        Platform(),
        tasks.extension(),
        events.extension(),
        skills.extension(),
        apps.extension(),
        authorization.extension(),
        discovery.extension(card),
    ]


class TestTheCard:
    def test_it_is_served_beside_the_endpoint_from_what_was_contributed(self) -> None:
        host = build_host(
            everything(
                ServerCard(
                    name="com.example/platform",
                    version="3.2.1",
                    title="Platform",
                    description="Teams and sessions",
                    website_url="https://example.com",
                )
            ),
            name="platform",
        )
        with TestClient(create_mcp_app(host), base_url=BASE) as client:
            answer = client.get("/mcp/server-card")
        assert answer.status_code == 200
        assert answer.headers["content-type"].startswith(CARD_MEDIA_TYPE)
        assert answer.headers["access-control-allow-origin"] == "*"
        card = answer.json()
        [remote] = card.pop("remotes")
        assert card == {
            "$schema": CARD_SCHEMA,
            "name": "com.example/platform",
            "version": "3.2.1",
            "title": "Platform",
            "description": "Teams and sessions",
            "websiteUrl": "https://example.com",
        }
        assert remote["type"] == "streamable-http"
        assert remote["url"] == f"{BASE}/mcp"
        assert remote["supportedProtocolVersions"] == [
            *HANDSHAKE_PROTOCOL_VERSIONS,
            *MODERN_PROTOCOL_VERSIONS,
        ]
        info = remote["extensionsInfo"]
        assert set(info) == {
            TASKS_EXTENSION,
            EVENTS_EXTENSION,
            SKILLS_EXTENSION,
            UI_EXTENSION,
            CLIENT_CREDENTIALS.name,
            ENTERPRISE_MANAGED.name,
        }
        assert info[SKILLS_EXTENSION] == {"directoryRead": True}
        assert info[CLIENT_CREDENTIALS.name]["grantType"] == "client_credentials"
        assert (
            info[ENTERPRISE_MANAGED.name]["grantProfile"]
            == "urn:ietf:params:oauth:grant-profile:id-jag"
        )

    def test_it_says_what_the_connection_then_declares(self) -> None:
        host = build_host(everything(), name="platform")
        with TestClient(create_mcp_app(host), base_url=BASE) as client:
            [remote] = client.get("/mcp/server-card").json()["remotes"]
            discovered = client.post("/mcp", **envelope("server/discover")).json()["result"]
        declared = discovered["capabilities"]["extensions"]
        assert set(declared) <= set(remote["extensionsInfo"])
        for identifier, settings in declared.items():
            assert remote["extensionsInfo"][identifier] == settings
        assert host.describe_protocol()["extensions"] == declared

    def test_it_is_open_names_the_public_url_and_wakes_nothing(self) -> None:
        class Held(Platform):
            """Held back until a URL names its toolset."""

            def manifest(self) -> PluginManifest:
                return PluginManifest(
                    name="held", version="1.0.0", activation_events=[on_toolset("held")]
                )

            def toolsets(self):
                return (Toolset(name="held", default=False),)

        host = build_host(
            [Held(), *everything()[1:], OAuthExtension(RESOURCE, verifier=verifier)],
            name="platform",
        )
        with TestClient(create_mcp_app(host), base_url=BASE) as client:
            answer = client.get("/mcp/server-card")
            again = client.get("/mcp/server-card")
            refused = client.post("/mcp", **envelope("server/discover"))
        assert answer.status_code == 200 and refused.status_code == 401
        card = answer.json()
        assert card == again.json()
        assert card["name"] == "reactor/platform"
        assert card["remotes"][0]["url"] == "https://mcp.example.com/mcp"
        assert TASKS_EXTENSION in card["remotes"][0]["extensionsInfo"]
        assert host._built == {}
        assert not any(
            plugin["activated"] for plugin in host.platform.list_plugins() if plugin["name"] == "held"
        )

    def test_a_host_without_the_extension_has_no_card(self) -> None:
        host = build_host(everything()[:-1], name="platform")
        with TestClient(create_mcp_app(host), base_url=BASE) as client:
            assert client.get("/mcp/server-card").status_code != 200

    def test_a_card_name_is_namespaced(self) -> None:
        with pytest.raises(ValueError):
            ServerCard(name="platform")


class TestAuthorizationMetadata:
    async def test_grants_are_discovery_not_capabilities(self) -> None:
        host = build_host(everything(), name="platform")
        described = host.describe_protocol()
        assert described["extensionsInfo"][CLIENT_CREDENTIALS.name] == {
            "grantType": "client_credentials",
            "description": "A client signs in as itself, without a person",
        }
        assert CLIENT_CREDENTIALS.name not in described["extensions"]
        async with connected(host.build().server, MODERN) as session:
            discovered = await session.request("server/discover")
        assert CLIENT_CREDENTIALS.name not in discovered["capabilities"]["extensions"]

    def test_grants_without_the_extension_are_refused(self) -> None:
        loaded = everything()[:5]
        with pytest.raises(ValueError, match="mcp.authorization.grants"):
            build_host(loaded).build()

    def test_a_grant_names_how(self) -> None:
        with pytest.raises(ValueError):
            Grant(name="com.example/none")
        assert authorization.extension().plugins[0][0].contribution_points == [GRANTS.id]


class TestNothingLoaded:
    async def test_a_host_with_no_protocol_extension_serves_plain_mcp(self) -> None:
        class Plain(McpExtension):
            def manifest(self) -> PluginManifest:
                return PluginManifest(name="plain", version="1.0.0")

            @tool()
            async def quick(self) -> str:
                """An ordinary tool."""
                return "quick"

        host = build_host([Plain()])
        assert host.describe_extensions() == {"extensions": {}, "extensionsInfo": {}}
        async with connected(host.build().server, MODERN) as session:
            discovered = await session.request("server/discover")
            called = await session.call("quick")
        assert not discovered["capabilities"].get("extensions")
        assert called["content"][0]["text"] == "quick"
