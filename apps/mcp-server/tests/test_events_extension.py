# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""Events: occurrences a client reads with a cursor it keeps.

An occurrence is read by its audience only, a cursor that cannot be resumed
says so, and nothing is bound to a connection.

Launch the tests:
```
$ pytest tests/test_events_extension.py -v
```
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, METHOD_NOT_FOUND, MISSING_REQUIRED_CLIENT_CAPABILITY
from mcp_protocol_helpers import LEGACY, MODERN, Caller, connected, envelope, verifier
from reactor import PluginManifest
from starlette.testclient import TestClient

from reactor_mcp_server import (
    McpExtension,
    OAuthExtension,
    Principal,
    ProtectedResource,
    build_host,
    create_mcp_app,
    tool,
)
from reactor_mcp_server.extensions import events
from reactor_mcp_server.extensions.events import (
    EVENT_BUSES,
    EVENT_LOGS,
    EVENT_TYPES,
    EVENTS_EXTENSION,
    EVERYONE,
    FORBIDDEN,
    NOT_FOUND,
    Event,
    EventSettings,
    EventType,
    MemoryEventLog,
    publish,
)

DECLARES = [EVENTS_EXTENSION]
ADA = Principal(subject="ada")
GRACE = Principal(subject="grace")

MESSAGE = EventType(
    name="session.message",
    title="Session message",
    description="A message was written in a session",
    schema={"type": "object", "properties": {"session": {"type": "string"}}},
    input_schema={"type": "object", "properties": {"session": {"type": "string"}}},
    matches=lambda arguments, data: (
        "session" not in arguments or arguments["session"] == data.get("session")
    ),
)
AUDIT = EventType(name="audit.entry", description="An audit entry", scopes=("audit:read",))


class Sessions(McpExtension):
    """A plugin that declares event types, and a tool like any other."""

    def manifest(self) -> PluginManifest:
        return PluginManifest(name="sessions", version="1.0.0")

    def contributions(self):
        return ((EVENT_TYPES, MESSAGE), (EVENT_TYPES, AUDIT))

    @tool()
    async def quick(self) -> str:
        """An ordinary tool."""
        return "quick"


@pytest.fixture
def caller(monkeypatch: pytest.MonkeyPatch) -> Caller:
    who = Caller(monkeypatch)
    who.is_("ada")
    return who


@pytest.fixture
def server() -> Any:
    settings = EventSettings(max_events=3, next_poll_ms=500)
    return build_host([Sessions(), events.extension(settings)]).build().server


async def refused(session: Any, method: str, params: dict[str, Any]) -> MCPError:
    with pytest.raises(MCPError) as error:
        await session.request(method, params)
    return error.value


async def start(session: Any, name: str = "session.message") -> str:
    """The cursor of now."""
    page = await session.request("events/poll", {"name": name})
    assert page["events"] == []
    return page["cursor"]


class TestTheExtension:
    async def test_the_server_declares_it_and_lists_its_types(
        self, server: Any, caller: Caller
    ) -> None:
        async with connected(server, MODERN, DECLARES) as session:
            discovered = await session.request("server/discover")
            assert EVENTS_EXTENSION in discovered["capabilities"]["extensions"]
            listed = await session.request("events/list")
        assert listed["events"] == [
            {
                "name": "session.message",
                "title": "Session message",
                "description": "A message was written in a session",
                "delivery": ["poll", "push"],
                "inputSchema": {"type": "object", "properties": {"session": {"type": "string"}}},
                "payloadSchema": {"type": "object", "properties": {"session": {"type": "string"}}},
            }
        ]

    async def test_a_type_with_scopes_is_listed_for_who_holds_them(
        self, server: Any, caller: Caller
    ) -> None:
        caller.is_("ada", "audit:read")
        async with connected(server, MODERN, DECLARES) as session:
            listed = await session.request("events/list")
        assert [item["name"] for item in listed["events"]] == ["audit.entry", "session.message"]

    async def test_a_poll_starts_from_now_and_reads_what_came_after(
        self, server: Any, caller: Caller
    ) -> None:
        await publish("session.message", {"session": "s1", "text": "before"}, [ADA])
        async with connected(server, MODERN, DECLARES) as session:
            cursor = await start(session)
            sent = await publish("session.message", {"session": "s1", "text": "after"}, [ADA])
            page = await session.request("events/poll", {"name": "session.message", "cursor": cursor})
            again = await session.request(
                "events/poll", {"name": "session.message", "cursor": page["cursor"]}
            )
        assert page["events"] == [
            {
                "eventId": sent.event_id,
                "name": "session.message",
                "timestamp": sent.timestamp,
                "data": {"session": "s1", "text": "after"},
                "cursor": sent.cursor,
            }
        ]
        assert sent.event_id.startswith("evt_") and sent.timestamp.endswith("Z")
        assert page["truncated"] is False and page["hasMore"] is False
        assert page["nextPollMs"] == 500
        assert again["events"] == [] and again["cursor"] == page["cursor"]

    async def test_a_page_is_bounded_and_says_there_is_more(
        self, server: Any, caller: Caller
    ) -> None:
        async with connected(server, MODERN, DECLARES) as session:
            cursor = await start(session)
            for n in range(5):
                await publish("session.message", {"n": n}, [ADA])
            first = await session.request("events/poll", {"name": "session.message", "cursor": cursor})
            rest = await session.request(
                "events/poll", {"name": "session.message", "cursor": first["cursor"], "maxEvents": 1}
            )
            error = await refused(
                session, "events/poll", {"name": "session.message", "cursor": cursor, "maxEvents": 0}
            )
        assert [item["data"]["n"] for item in first["events"]] == [0, 1, 2]
        assert first["hasMore"] is True and first["nextPollMs"] == 0
        assert [item["data"]["n"] for item in rest["events"]] == [3]
        assert rest["hasMore"] is True
        assert error.error.code == INVALID_PARAMS

    async def test_arguments_filter_what_a_subscription_reads(
        self, server: Any, caller: Caller
    ) -> None:
        async with connected(server, MODERN, DECLARES) as session:
            cursor = await start(session)
            await publish("session.message", {"session": "s1"}, [ADA])
            await publish("session.message", {"session": "s2"}, [ADA])
            page = await session.request(
                "events/poll",
                {"name": "session.message", "cursor": cursor, "arguments": {"session": "s2"}},
            )
        assert [item["data"]["session"] for item in page["events"]] == ["s2"]

    async def test_an_unknown_type_and_a_type_out_of_scope(
        self, server: Any, caller: Caller
    ) -> None:
        async with connected(server, MODERN, DECLARES) as session:
            unknown = await refused(session, "events/poll", {"name": "nothing"})
            forbidden = await refused(session, "events/poll", {"name": "audit.entry"})
        assert unknown.error.code == NOT_FOUND and unknown.error.data == {"kind": "event"}
        assert forbidden.error.code == FORBIDDEN

    async def test_a_cursor_of_another_log_is_truncated(self, server: Any, caller: Caller) -> None:
        await publish("session.message", {"n": 0}, [ADA])
        async with connected(server, MODERN, DECLARES) as session:
            page = await session.request(
                "events/poll", {"name": "session.message", "cursor": "gone:12"}
            )
        assert page["truncated"] is True
        assert [item["data"]["n"] for item in page["events"]] == [0]


class TestWhoReads:
    async def test_an_occurrence_is_read_by_its_audience_only(
        self, server: Any, caller: Caller
    ) -> None:
        async with connected(server, MODERN, DECLARES) as session:
            cursor = await start(session)
            await publish("session.message", {"for": "ada"}, [ADA])
            await publish("session.message", {"for": "grace"}, [GRACE])
            await publish("session.message", {"for": "both"}, [ADA, GRACE])
            await publish("session.message", {"for": "all"}, EVERYONE)
            poll = {"name": "session.message", "cursor": cursor, "maxEvents": 3}
            ada = await session.request("events/poll", poll)
            caller.is_("grace")
            grace = await session.request("events/poll", poll)
            caller.is_("mallory")
            mallory = await session.request("events/poll", poll)
            caller.is_nobody()
            nobody = await session.request("events/poll", poll)
        assert [item["data"]["for"] for item in ada["events"]] == ["ada", "both", "all"]
        assert [item["data"]["for"] for item in grace["events"]] == ["grace", "both", "all"]
        assert [item["data"]["for"] for item in mallory["events"]] == ["all"]
        assert [item["data"]["for"] for item in nobody["events"]] == ["all"]

    async def test_an_audience_may_name_one_client_of_a_subject(
        self, server: Any, caller: Caller
    ) -> None:
        async with connected(server, MODERN, DECLARES) as session:
            cursor = await start(session)
            await publish(
                "session.message", {"n": 0}, [Principal(subject="ada", client_id="laptop")]
            )
            poll = {"name": "session.message", "cursor": cursor}
            other = await session.request("events/poll", poll)
            caller.is_("ada", client="laptop")
            same = await session.request("events/poll", poll)
        assert other["events"] == []
        assert [item["data"]["n"] for item in same["events"]] == [0]

    async def test_another_tenant_reads_nothing(self, caller: Caller) -> None:
        host = build_host([Sessions(), events.extension()])
        server = host.build(tenant_id="acme").server
        async with connected(server, MODERN, DECLARES) as session:
            cursor = await start(session)
            await publish("session.message", {"n": 0}, [ADA])
            await publish("session.message", {"n": 1}, [Principal(subject="ada", tenant="acme")])
            page = await session.request("events/poll", {"name": "session.message", "cursor": cursor})
        assert [item["data"]["n"] for item in page["events"]] == [1]

    async def test_an_occurrence_needs_a_reader_and_a_declared_type(self, server: Any) -> None:
        with pytest.raises(ValueError, match="nobody to read"):
            await publish("session.message", {}, [])
        with pytest.raises(ValueError, match="not an event type"):
            await publish("session.unknown", {}, EVERYONE)

    async def test_a_cursor_is_read_from_any_connection(self, server: Any, caller: Caller) -> None:
        async with connected(server, MODERN, DECLARES) as session:
            cursor = await start(session)
        await publish("session.message", {"n": 0}, [ADA])
        async with connected(server, MODERN, DECLARES) as session:
            page = await session.request("events/poll", {"name": "session.message", "cursor": cursor})
        assert [item["data"]["n"] for item in page["events"]] == [0]

    def test_over_stateless_http_with_tokens(self) -> None:
        resource = ProtectedResource(
            resource="https://mcp.example.com/mcp",
            authorization_servers=("https://auth.example.com",),
            scopes_supported=("audit:read",),
        )
        host = build_host(
            [Sessions(), events.extension(), OAuthExtension(resource, verifier=verifier)],
            name="tests",
        )
        with TestClient(create_mcp_app(host), base_url="http://127.0.0.1:8000") as client:

            def poll(bearer: str, name: str, cursor: Any = None) -> dict[str, Any]:
                params = {"name": name} if cursor is None else {"name": name, "cursor": cursor}
                return client.post(
                    "/mcp", **envelope("events/poll", params, declares=DECLARES, bearer=bearer)
                ).json()

            cursor = poll("ada|", "session.message")["result"]["cursor"]
            asyncio.run(publish("session.message", {"n": 0}, [ADA]))
            ada = poll("ada|", "session.message", cursor)["result"]
            grace = poll("grace|", "session.message", cursor)["result"]
            audit = poll("ada|", "audit.entry")
            auditor = poll("ada|audit:read", "audit.entry")
        assert [item["data"]["n"] for item in ada["events"]] == [0]
        assert grace["events"] == []
        assert audit["error"]["code"] == FORBIDDEN
        assert auditor["result"]["events"] == []


class TestAClientThatDeclaresNothing:
    async def test_is_served_plainly_and_cannot_poll(self, server: Any, caller: Caller) -> None:
        async with connected(server, MODERN) as session:
            called = await session.call("quick")
            assert called["content"][0]["text"] == "quick"
            error = await refused(session, "events/poll", {"name": "session.message"})
        assert error.error.code == MISSING_REQUIRED_CLIENT_CAPABILITY

    async def test_an_earlier_revision_has_no_events(self, server: Any, caller: Caller) -> None:
        async with connected(server, LEGACY, DECLARES) as session:
            error = await refused(session, "events/poll", {"name": "session.message"})
        assert error.error.code == METHOD_NOT_FOUND


class TestTheReactorExtension:
    def test_it_is_an_extension_of_one_plugin_with_its_points(self) -> None:
        extension = events.extension()
        assert extension.manifest.name == "mcp-events"
        [(manifest, _plugin)] = extension.plugins
        assert manifest.contribution_points == [EVENT_TYPES.id, EVENT_LOGS.id, EVENT_BUSES.id]
        assert manifest.activation_events == ["onContributionPoint:mcp.protocol.extensions"]

    def test_event_types_without_the_extension_are_refused(self) -> None:
        with pytest.raises(ValueError, match="mcp.events.types"):
            build_host([Sessions()]).build()

    async def test_a_contributed_log_keeps_the_occurrences(self, caller: Caller) -> None:
        log = MemoryEventLog()

        class Kept(McpExtension):
            def manifest(self) -> PluginManifest:
                return PluginManifest(name="kept", version="1.0.0")

            def contributions(self):
                return ((EVENT_LOGS, log),)

        server = build_host([Sessions(), Kept(), events.extension()]).build().server
        sent = await publish("session.message", {"n": 0}, [ADA])
        page = await log.read(f"{sent.cursor.split(':')[0]}:0", ["session.message"], ADA, 10)
        assert [item.event_id for item in page.events] == [sent.event_id]
        assert server is not None

    def test_a_type_declared_twice_is_refused(self) -> None:
        class Again(McpExtension):
            def manifest(self) -> PluginManifest:
                return PluginManifest(name="again", version="1.0.0")

            def contributions(self):
                return ((EVENT_TYPES, EventType(name="session.message")),)

        with pytest.raises(ValueError):
            build_host([Sessions(), Again(), events.extension()]).build()


class TestMemoryEventLog:
    @staticmethod
    def event(n: int, name: str = "a", audience: Any = None) -> Event:
        return Event(
            event_id=f"e{n}",
            name=name,
            timestamp="2026-01-01T00:00:00.000Z",
            data={"n": n},
            audience=audience,
        )

    async def test_it_keeps_the_last_and_says_what_rotated_out(self) -> None:
        log = MemoryEventLog(capacity=3)
        begin = (await log.read(None, ["a"], ADA, 10)).cursor
        for n in range(5):
            await log.append(self.event(n))
        page = await log.read(begin, ["a"], ADA, 10)
        assert page.truncated is True
        assert [item.data["n"] for item in page.events] == [2, 3, 4]
        after = await log.read(page.cursor, ["a"], ADA, 10)
        assert after.truncated is False and after.events == ()

    async def test_a_read_examines_a_bounded_stretch(self) -> None:
        log = MemoryEventLog(scan=2)
        begin = (await log.read(None, ["a"], ADA, 10)).cursor
        for n in range(4):
            await log.append(self.event(n, audience=(GRACE,) if n < 3 else (ADA,)))
        first = await log.read(begin, ["a"], ADA, 10)
        second = await log.read(first.cursor, ["a"], ADA, 10)
        assert first.events == () and first.has_more is True
        assert [item.data["n"] for item in second.events] == [3] and second.has_more is False

    async def test_types_are_read_apart(self) -> None:
        log = MemoryEventLog()
        begin = (await log.read(None, ["a"], ADA, 10)).cursor
        await log.append(self.event(0, "a"))
        await log.append(self.event(1, "b"))
        page = await log.read(begin, ["b"], ADA, 10)
        assert [item.data["n"] for item in page.events] == [1]

    async def test_a_cursor_that_is_no_cursor_is_truncated(self) -> None:
        log = MemoryEventLog()
        await log.append(self.event(0))
        for cursor in ("", "nonsense", "x:y", "x:999"):
            page = await log.read(cursor, ["a"], ADA, 10)
            assert page.truncated is True and len(page.events) == 1
