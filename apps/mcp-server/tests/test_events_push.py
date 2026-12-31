# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""Events pushed: ``events/stream``, the poll with a wait in place of the
interval.

The same log, cursor, ``truncated`` and audience as the poll; a publisher
that never waits for a client; what a stream holds bounded; a stream ended
when its principal's standing changes; two replicas joined by a bus.

Every interleaving is driven by yields and by waiting for what is sent: no
test sleeps.

Launch the tests:
```
$ pytest tests/test_events_push.py -v
```
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from contextlib import closing
from typing import Any, Iterator

import httpx
import pytest
import uvicorn
from mcp.server.auth.provider import AccessToken
from mcp.server.session import ServerSession
from mcp.shared.exceptions import MCPError
from mcp.types import METHOD_NOT_FOUND, MISSING_REQUIRED_CLIENT_CAPABILITY
from mcp_protocol_helpers import MODERN, Caller, Hearing, connected, envelope, settle
from reactor import PluginManifest

from reactor_mcp_server import (
    Bus,
    McpExtension,
    MemoryBus,
    Principal,
    build_host,
    create_mcp_app,
    tool,
)
from reactor_mcp_server.extensions import events
from reactor_mcp_server.extensions.events import (
    EVENT_BUSES,
    EVENT_TYPES,
    EVENTS_EXTENSION,
    EVERYONE,
    FORBIDDEN,
    NOT_FOUND,
    RESOURCE_EXHAUSTED,
    UNSUPPORTED,
    EventSettings,
    EventsProtocol,
    EventType,
    MemoryEventLog,
    Revocation,
    end_subscriptions,
    publish,
)

ACTIVE = "notifications/events/active"
EVENT = "notifications/events/event"
HEARTBEAT = "notifications/events/heartbeat"
TERMINATED = "notifications/events/terminated"
SUBSCRIPTION = "io.modelcontextprotocol/subscriptionId"

ADA = Principal(subject="ada")
GRACE = Principal(subject="grace")

MESSAGE = EventType(
    name="session.message",
    description="A message was written in a session",
    input_schema={"type": "object", "properties": {"session": {"type": "string"}}},
    matches=lambda arguments, data: (
        "session" not in arguments or arguments["session"] == data.get("session")
    ),
)
AUDIT = EventType(name="audit.entry", description="An audit entry", scopes=("audit:read",))


class Sessions(McpExtension):
    def manifest(self) -> PluginManifest:
        return PluginManifest(name="sessions", version="1.0.0")

    def contributions(self):
        return ((EVENT_TYPES, MESSAGE), (EVENT_TYPES, AUDIT))

    @tool()
    async def say(self, n: int) -> str:
        """Publish one occurrence, for everyone."""
        await publish("session.message", {"n": n}, EVERYONE)
        return "said"

    @tool()
    async def streams(self) -> int:
        """How many streams are open."""
        return events._active().subscriptions()  # noqa: SLF001

    @tool()
    async def revoke(self) -> str:
        """End every stream."""
        end_subscriptions(reason="Left the team")
        return "revoked"


def hears() -> Hearing:
    return Hearing(EVENTS_EXTENSION, [ACTIVE, EVENT, HEARTBEAT, TERMINATED])


def made(settings: EventSettings | None = None, **more: Any) -> tuple[Any, EventsProtocol]:
    """A server that speaks events, and its protocol."""
    extension = events.extension(settings, **more)
    protocol = extension.plugins[0][1].protocol
    return build_host([Sessions(), extension]).build().server, protocol


@pytest.fixture
def caller(monkeypatch: pytest.MonkeyPatch) -> Caller:
    who = Caller(monkeypatch)
    who.is_("ada")
    return who


async def refused(session: Any, method: str, params: dict[str, Any]) -> MCPError:
    with pytest.raises(MCPError) as error:
        await session.request(method, params)
    return error.value


async def active(hearing: Hearing) -> dict[str, Any]:
    method, params = await hearing.next()
    assert method == ACTIVE, (method, params)
    return params


async def numbers(hearing: Hearing, count: int) -> list[int]:
    """The `n` of the next `count` occurrences pushed."""
    found = []
    for _ in range(count):
        method, params = await hearing.next()
        assert method == EVENT, (method, params)
        found.append(params["data"]["n"])
    return found


class TestAStream:
    async def test_push_is_listed_beside_poll(self, caller: Caller) -> None:
        server, _ = made()
        async with connected(server, MODERN, [EVENTS_EXTENSION]) as session:
            listed = await session.request("events/list")
        assert listed["events"][0]["delivery"] == ["poll", "push"]

    async def test_it_is_confirmed_then_sent_what_is_published(self, caller: Caller) -> None:
        server, protocol = made()
        hearing = hears()
        async with connected(server, MODERN, hearing=[hearing]) as session:
            await protocol.publish("session.message", {"n": 0}, [ADA])
            stream = session.open("events/stream", {"name": "session.message"})
            confirmed = await active(hearing)
            assert confirmed["truncated"] is False
            assert confirmed["heartbeatMs"] == 30_000
            subscription = confirmed["_meta"][SUBSCRIPTION]
            kept = await protocol.publish("session.message", {"n": 1}, [ADA])
            method, pushed = await hearing.next()
            stream.cancel()
        assert method == EVENT
        # An occurrence, as a poll writes it, with the position after it.
        assert pushed == {
            "eventId": kept.event_id,
            "name": "session.message",
            "timestamp": kept.timestamp,
            "data": {"n": 1},
            "cursor": kept.cursor,
            "_meta": {SUBSCRIPTION: subscription},
        }
        # Nothing from before the stream: without a cursor it starts from now.
        assert hearing.nothing()

    async def test_a_cursor_is_resumed_and_is_the_polls(self, caller: Caller) -> None:
        server, protocol = made()
        hearing = hears()
        async with connected(server, MODERN, hearing=[hearing]) as session:
            start = (await session.request("events/poll", {"name": "session.message"}))["cursor"]
            for n in range(3):
                await protocol.publish("session.message", {"n": n}, [ADA])
            stream = session.open("events/stream", {"name": "session.message", "cursor": start})
            assert (await active(hearing))["cursor"] == start
            assert await numbers(hearing, 3) == [0, 1, 2]
            await protocol.publish("session.message", {"n": 3}, [ADA])
            method, last = await hearing.next()
            stream.cancel()
            # The cursor a stream gave is read from by a poll, and the other way.
            page = await session.request(
                "events/poll", {"name": "session.message", "cursor": last["cursor"]}
            )
        assert last["data"] == {"n": 3}
        assert page["events"] == [] and page["truncated"] is False

    async def test_a_gap_is_said_and_delivery_goes_on(self, caller: Caller) -> None:
        server, protocol = made()
        hearing = hears()
        await protocol.publish("session.message", {"n": 0}, [ADA])
        async with connected(server, MODERN, hearing=[hearing]) as session:
            stream = session.open(
                "events/stream", {"name": "session.message", "cursor": "another-log:7"}
            )
            confirmed = await active(hearing)
            assert confirmed["truncated"] is True
            assert confirmed["cursor"] != "another-log:7"
            assert await numbers(hearing, 1) == [0]
            stream.cancel()

    async def test_more_than_a_stream_holds_is_read_from_the_log(self, caller: Caller) -> None:
        server, protocol = made(EventSettings(max_buffered_events=2, max_events=2))
        hearing = hears()
        async with connected(server, MODERN, hearing=[hearing]) as session:
            stream = session.open("events/stream", {"name": "session.message"})
            await active(hearing)
            [held] = protocol._streams["session.message"].values()  # noqa: SLF001
            # Seven published before the stream runs once: it holds two at
            # most, then none, and reads the log from its cursor.
            for n in range(7):
                await protocol.publish("session.message", {"n": n}, [ADA])
                assert len(held.buffer) <= 2
            assert held.replay and not held.buffer
            assert await numbers(hearing, 7) == [0, 1, 2, 3, 4, 5, 6]
            await protocol.publish("session.message", {"n": 7}, [ADA])
            assert await numbers(hearing, 1) == [7]
            await settle()
            stream.cancel()
        # Each once: what was both read and handed is sent one time.
        assert hearing.nothing()

    async def test_the_bus_may_only_wake_a_stream(self, caller: Caller) -> None:
        server, protocol = made(EventSettings(deliver_from_bus=False))
        hearing = hears()
        async with connected(server, MODERN, hearing=[hearing]) as session:
            stream = session.open("events/stream", {"name": "session.message"})
            await active(hearing)
            [held] = protocol._streams["session.message"].values()  # noqa: SLF001
            await protocol.publish("session.message", {"n": 0}, [ADA])
            assert held.replay and not held.buffer
            assert await numbers(hearing, 1) == [0]
            stream.cancel()

    async def test_arguments_filter_what_is_pushed(self, caller: Caller) -> None:
        server, protocol = made()
        hearing = hears()
        async with connected(server, MODERN, hearing=[hearing]) as session:
            stream = session.open(
                "events/stream", {"name": "session.message", "arguments": {"session": "s1"}}
            )
            await active(hearing)
            await protocol.publish("session.message", {"session": "s2", "n": 0}, [ADA])
            await protocol.publish("session.message", {"session": "s1", "n": 1}, [ADA])
            assert await numbers(hearing, 1) == [1]
            stream.cancel()

    async def test_a_heartbeat_carries_the_position(self, caller: Caller) -> None:
        server, protocol = made(EventSettings(min_heartbeat_ms=1))
        hearing = hears()
        async with connected(server, MODERN, hearing=[hearing]) as session:
            stream = session.open("events/stream", {"name": "session.message", "heartbeatMs": 1})
            confirmed = await active(hearing)
            assert confirmed["heartbeatMs"] == 1
            method, beat = await hearing.next()
            stream.cancel()
        assert method == HEARTBEAT
        assert beat["cursor"] == confirmed["cursor"]
        assert beat["_meta"] == confirmed["_meta"]

    async def test_a_suggested_heartbeat_is_kept_within_bounds(self, caller: Caller) -> None:
        server, _ = made()
        hearing = hears()
        async with connected(server, MODERN, hearing=[hearing]) as session:
            fast = session.open("events/stream", {"name": "session.message", "heartbeatMs": 1})
            assert (await active(hearing))["heartbeatMs"] == 1_000
            slow = session.open(
                "events/stream", {"name": "session.message", "heartbeatMs": 3_600_000}
            )
            assert (await active(hearing))["heartbeatMs"] == 60_000
            fast.cancel()
            slow.cancel()

    async def test_closing_the_request_ends_the_subscription(self, caller: Caller) -> None:
        server, protocol = made()
        hearing = hears()
        async with connected(server, MODERN, hearing=[hearing]) as session:
            stream = session.open("events/stream", {"name": "session.message"})
            await active(hearing)
            assert protocol.subscriptions() == protocol.subscriptions(Principal("ada", "tests")) == 1
            stream.cancel()
            await settle()
            assert protocol.subscriptions() == 0
            # Nobody listens: a publish walks no stream.
            assert protocol._streams == {}  # noqa: SLF001


class TestWhoIsSent:
    async def test_an_occurrence_is_pushed_to_its_audience_only(self, caller: Caller) -> None:
        server, protocol = made()
        hearing = hears()
        async with connected(server, MODERN, hearing=[hearing]) as session:
            stream = session.open("events/stream", {"name": "session.message"})
            await active(hearing)
            await protocol.publish("session.message", {"n": 0}, [GRACE])
            await protocol.publish("session.message", {"n": 1}, [GRACE, ADA])
            await protocol.publish("session.message", {"n": 2}, EVERYONE)
            assert await numbers(hearing, 2) == [1, 2]
            stream.cancel()

    async def test_never_its_own_act_when_the_publisher_names_the_actor(
        self, caller: Caller
    ) -> None:
        server, protocol = made()
        hearing = hears()
        async with connected(server, MODERN, hearing=[hearing]) as session:
            start = (await session.request("events/poll", {"name": "session.message"}))["cursor"]
            stream = session.open("events/stream", {"name": "session.message"})
            await active(hearing)
            await protocol.publish("session.message", {"n": 0}, [ADA, GRACE], actor=ADA)
            await protocol.publish("session.message", {"n": 1}, EVERYONE, actor=ADA)
            await protocol.publish("session.message", {"n": 2}, [ADA, GRACE], actor=GRACE)
            assert await numbers(hearing, 1) == [2]
            stream.cancel()
            # The poll says the same: one rule, in the occurrence.
            page = await session.request(
                "events/poll", {"name": "session.message", "cursor": start}
            )
            caller.is_("grace")
            hers = await session.request(
                "events/poll", {"name": "session.message", "cursor": start}
            )
        assert [item["data"]["n"] for item in page["events"]] == [2]
        assert [item["data"]["n"] for item in hers["events"]] == [0, 1]

    async def test_a_stream_is_refused_as_a_poll_is(self, caller: Caller) -> None:
        server, _ = made()
        async with connected(server, MODERN) as session:
            undeclared = await refused(session, "events/stream", {"name": "session.message"})
        async with connected(server, MODERN, [EVENTS_EXTENSION]) as session:
            unknown = await refused(session, "events/stream", {"name": "nothing"})
            scoped = await refused(session, "events/stream", {"name": "audit.entry"})
        assert undeclared.error.code == MISSING_REQUIRED_CLIENT_CAPABILITY
        assert unknown.error.code == NOT_FOUND and unknown.error.data == {"kind": "event"}
        assert scoped.error.code == FORBIDDEN

    async def test_a_host_may_serve_poll_alone(self, caller: Caller) -> None:
        server, _ = made(EventSettings(push=False))
        async with connected(server, MODERN, [EVENTS_EXTENSION]) as session:
            listed = await session.request("events/list")
            error = await refused(session, "events/stream", {"name": "session.message"})
        assert listed["events"][0]["delivery"] == ["poll"]
        assert error.error.code == METHOD_NOT_FOUND

    async def test_a_principal_holds_a_bounded_number_of_streams(self, caller: Caller) -> None:
        server, protocol = made(EventSettings(max_subscriptions_per_principal=2))
        hearing = hears()
        async with connected(server, MODERN, hearing=[hearing]) as session:
            first = session.open("events/stream", {"name": "session.message"})
            second = session.open("events/stream", {"name": "session.message"})
            await active(hearing)
            await active(hearing)
            error = await refused(session, "events/stream", {"name": "session.message"})
            assert error.error.code == RESOURCE_EXHAUSTED
            assert error.error.data == {"limit": "subscriptions", "max": 2}
            # Somebody else is not counted against ada, and ada polls on.
            caller.is_("grace")
            hers = session.open("events/stream", {"name": "session.message"})
            await active(hearing)
            caller.is_("ada")
            page = await session.request("events/poll", {"name": "session.message"})
            assert page["events"] == []
            first.cancel()
            await settle()
            third = session.open("events/stream", {"name": "session.message"})
            await active(hearing)
            assert protocol.subscriptions() == 3
            for stream in (second, hers, third):
                stream.cancel()

    async def test_a_server_holds_a_bounded_number_of_streams(self, caller: Caller) -> None:
        server, _ = made(EventSettings(max_subscriptions=1))
        hearing = hears()
        async with connected(server, MODERN, hearing=[hearing]) as session:
            first = session.open("events/stream", {"name": "session.message"})
            await active(hearing)
            caller.is_("grace")
            error = await refused(session, "events/stream", {"name": "session.message"})
            first.cancel()
        assert error.error.code == RESOURCE_EXHAUSTED
        assert error.error.data == {"limit": "subscriptions", "max": 1}


class TestStanding:
    async def test_a_principal_whose_standing_changed_is_told_and_closed(
        self, caller: Caller
    ) -> None:
        server, protocol = made()
        hearing = hears()
        async with connected(server, MODERN, hearing=[hearing]) as session:
            ada_s1 = session.open(
                "events/stream", {"name": "session.message", "arguments": {"session": "s1"}}
            )
            s1 = (await active(hearing))["_meta"][SUBSCRIPTION]
            ada_s2 = session.open(
                "events/stream", {"name": "session.message", "arguments": {"session": "s2"}}
            )
            await active(hearing)
            caller.is_("grace")
            grace_s1 = session.open(
                "events/stream", {"name": "session.message", "arguments": {"session": "s1"}}
            )
            await active(hearing)
            assert protocol.subscriptions() == 3

            # Ada left the team of s1: that stream, and no other.
            protocol.end_subscriptions(ADA, arguments={"session": "s1"}, reason="Left the team")
            method, told = await hearing.next()
            result = await asyncio.wait_for(ada_s1, 5)
            assert method == TERMINATED
            assert told == {
                "error": {
                    "code": FORBIDDEN,
                    "message": "Forbidden",
                    "data": {"reason": "Left the team"},
                },
                "_meta": {SUBSCRIPTION: s1},
            }
            assert result["_meta"][SUBSCRIPTION] == s1
            assert protocol.subscriptions() == 2
            assert not ada_s2.done() and not grace_s1.done()

            # Opened again, it is authorized again: here nothing refuses it.
            caller.is_("ada")
            again = session.open(
                "events/stream", {"name": "session.message", "arguments": {"session": "s1"}}
            )
            await active(hearing)

            # Everybody of one event type (a type withdrawn).
            protocol.end_subscriptions(name="session.message")
            for _ in range(3):
                assert (await hearing.next())[0] == TERMINATED
            await asyncio.wait_for(asyncio.gather(ada_s2, grace_s1, again), 5)
            assert protocol.subscriptions() == 0

    async def test_a_revocation_names_a_client_or_any(self, caller: Caller) -> None:
        server, protocol = made()
        hearing = hears()
        async with connected(server, MODERN, hearing=[hearing]) as session:
            stream = session.open("events/stream", {"name": "session.message"})
            await active(hearing)
            protocol.end_subscriptions(Principal(subject="ada", client_id="another"))
            protocol.end_subscriptions(Principal(subject="ada", tenant="elsewhere"))
            protocol.end_subscriptions(ADA, name="audit.entry")
            await settle()
            assert protocol.subscriptions() == 1 and hearing.nothing()
            protocol.end_subscriptions(Principal(subject="ada", client_id="tests"))
            assert (await hearing.next())[0] == TERMINATED
            await asyncio.wait_for(stream, 5)

    async def test_a_server_that_stops_closes_its_streams_without_an_error(
        self, caller: Caller
    ) -> None:
        server, protocol = made()
        hearing = hears()
        async with connected(server, MODERN, hearing=[hearing]) as session:
            stream = session.open("events/stream", {"name": "session.message"})
            await active(hearing)
            protocol.close()
            result = await asyncio.wait_for(stream, 5)
        assert result["resultType"] == "complete"
        assert protocol.subscriptions() == 0 and hearing.nothing()

    async def test_a_stream_ends_with_the_token_that_opened_it(self, caller: Caller) -> None:
        server, protocol = made()
        hearing = hears()
        caller.token = AccessToken(
            token="ada", client_id="tests", scopes=[], subject="ada", expires_at=int(time.time()) - 1
        )
        async with connected(server, MODERN, hearing=[hearing]) as session:
            stream = session.open("events/stream", {"name": "session.message"})
            await active(hearing)
            # No error: the client opens it again, from its cursor, with a new token.
            result = await asyncio.wait_for(stream, 5)
        assert result["resultType"] == "complete"
        assert protocol.subscriptions() == 0 and hearing.nothing()


class TestAClientThatDoesNotRead:
    async def test_a_publisher_never_waits_and_the_stream_is_ended(
        self, caller: Caller, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        server, protocol = made(EventSettings(max_buffered_events=4, send_timeout_seconds=0.05))
        hearing = hears()
        stuck = asyncio.Event()
        writing = asyncio.Event()
        notify = ServerSession.notify

        async def never_written(self: Any, method: Any, params: Any) -> None:
            if method.name == EVENT:
                # The write of a client that stopped reading.
                writing.set()
                await stuck.wait()
            await notify(self, method, params)

        monkeypatch.setattr(ServerSession, "notify", never_written)
        async with connected(server, MODERN, hearing=[hearing]) as session:
            stream = session.open("events/stream", {"name": "session.message"})
            await active(hearing)
            [held] = protocol._streams["session.message"].values()  # noqa: SLF001
            await protocol.publish("session.message", {"n": 0}, [ADA])
            await writing.wait()
            # The stream is in a write that does not return. Every publish
            # returns all the same, and what the stream holds stays bounded.
            for n in range(1, 50):
                await asyncio.wait_for(protocol.publish("session.message", {"n": n}, [ADA]), 1)
                assert len(held.buffer) <= 4
            # Ended, once the write took too long; the client resumes by poll.
            await asyncio.wait_for(stream, 5)
            assert protocol.subscriptions() == 0
            page = await session.request("events/poll", {"name": "session.message", "cursor": held.cursor})
        assert [item["data"]["n"] for item in page["events"]][:3] == [0, 1, 2]


class TestTwoReplicas:
    """Two hosts — two processes of one server — joined by a log and a bus."""

    async def test_a_publish_on_one_reaches_a_stream_on_the_other(self, caller: Caller) -> None:
        log, bus = MemoryEventLog(), MemoryBus()
        one, publisher = made(log=log, bus=bus)
        other, subscriber = made(log=log, bus=bus)
        hearing = hears()
        async with connected(other, MODERN, hearing=[hearing]) as session:
            stream = session.open("events/stream", {"name": "session.message"})
            await active(hearing)
            assert (publisher.subscriptions(), subscriber.subscriptions()) == (0, 1)
            kept = await publisher.publish("session.message", {"n": 0}, [ADA])
            method, pushed = await hearing.next()
            assert (method, pushed["eventId"], pushed["cursor"]) == (EVENT, kept.event_id, kept.cursor)

            # A standing changed on one replica ends the stream held by the other.
            publisher.end_subscriptions(ADA)
            assert (await hearing.next())[0] == TERMINATED
            await asyncio.wait_for(stream, 5)
        assert subscriber.subscriptions() == 0

    async def test_a_log_that_keeps_its_own_copy_still_says_who_did_it(
        self, caller: Caller
    ) -> None:
        class Copying(MemoryEventLog):
            async def append(self, event: Any) -> Any:
                kept = await super().append(event)
                return type(kept)(
                    event_id=kept.event_id,
                    name=kept.name,
                    timestamp=kept.timestamp,
                    data=kept.data,
                    audience=kept.audience,
                    cursor=kept.cursor,
                )

        server, protocol = made(log=Copying())
        hearing = hears()
        async with connected(server, MODERN, hearing=[hearing]) as session:
            stream = session.open("events/stream", {"name": "session.message"})
            await active(hearing)
            await protocol.publish("session.message", {"n": 0}, EVERYONE, actor=ADA)
            await protocol.publish("session.message", {"n": 1}, EVERYONE)
            assert await numbers(hearing, 1) == [1]
            stream.cancel()

    async def test_a_bus_is_contributed_like_a_log(self, caller: Caller) -> None:
        heard: list[Any] = []

        class Recording(MemoryBus):
            def publish(self, message: Any) -> None:
                heard.append(message)
                super().publish(message)

        bus: Bus = Recording()

        class Shared(McpExtension):
            def manifest(self) -> PluginManifest:
                return PluginManifest(name="shared", version="1.0.0")

            def contributions(self):
                return ((EVENT_BUSES, bus),)

        extension = events.extension()
        protocol = extension.plugins[0][1].protocol
        build_host([Sessions(), Shared(), extension]).build()
        assert protocol.bus is bus
        kept = await protocol.publish("session.message", {"n": 0}, EVERYONE)
        protocol.end_subscriptions(ADA, reason="gone")
        assert heard == [kept, Revocation(principal=ADA, reason="gone")]

    def test_two_buses_are_refused(self) -> None:
        class Two(McpExtension):
            def manifest(self) -> PluginManifest:
                return PluginManifest(name="two", version="1.0.0")

            def contributions(self):
                return ((EVENT_BUSES, MemoryBus()), (EVENT_BUSES, MemoryBus()))

        with pytest.raises(ValueError, match="2 event buses"):
            build_host([Sessions(), Two(), events.extension()]).build()

    def test_a_listener_that_raises_starves_nobody(self) -> None:
        bus = MemoryBus()
        heard: list[str] = []

        def raises(message: Any) -> None:
            raise RuntimeError("broken")

        bus.subscribe(raises)
        leave = bus.subscribe(heard.append)
        bus.publish("one")
        leave()
        leave()
        bus.publish("two")
        assert heard == ["one"]


# --- Over HTTP, for real -----------------------------------------------------


def a_free_port() -> int:
    with closing(socket.socket()) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def serving(**options: Any) -> Iterator[str]:
    host = build_host([Sessions(), events.extension(EventSettings(min_heartbeat_ms=1))], name="tests")
    app = create_mcp_app(host, path="/mcp", **options)
    port = a_free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        threading.Event().wait(0.05)
    assert server.started, "the test server did not start"
    try:
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture(scope="module")
def served() -> Iterator[str]:
    yield from serving()


async def frames(lines: Any) -> Any:
    """The JSON-RPC messages of an SSE response, as they come."""
    async for line in lines:
        if line.startswith("data:"):
            yield json.loads(line[5:])


async def called(client: httpx.AsyncClient, url: str, name: str, arguments: dict[str, Any]) -> Any:
    answer = await client.post(
        url, **envelope("tools/call", {"name": name, "arguments": arguments})
    )
    body = answer.json() if "json" in answer.headers["content-type"] else None
    if body is None:
        body = [json.loads(line[5:]) for line in answer.text.splitlines() if line.startswith("data:")][-1]
    return body["result"]["structuredContent"]["result"]


class TestOverHttp:
    async def test_events_are_frames_of_the_open_request(self, served: str) -> None:
        opened = envelope(
            "events/stream", {"name": "session.message", "heartbeatMs": 60_000}, declares=[EVENTS_EXTENSION]
        )
        async with httpx.AsyncClient(timeout=10) as client:
            async with client.stream("POST", served, **opened) as response:
                assert response.status_code == 200
                assert response.headers["content-type"].startswith("text/event-stream")
                stream = frames(response.aiter_lines())
                confirmed = await anext(stream)
                assert confirmed["method"] == ACTIVE
                assert confirmed["params"]["_meta"] == {SUBSCRIPTION: 1}
                assert await called(client, served, "streams", {}) == 1
                # Published from another request, pushed on this one.
                await called(client, served, "say", {"n": 7})
                pushed = await anext(stream)
                assert pushed["method"] == EVENT and pushed["params"]["data"] == {"n": 7}
                assert pushed["params"]["cursor"]

                # Ended by the server: told why, then the result as the last frame.
                await called(client, served, "revoke", {})
                ended = await anext(stream)
                final = await anext(stream)
                assert ended["method"] == TERMINATED
                assert ended["params"]["error"]["data"] == {"reason": "Left the team"}
                assert final["id"] == 1 and final["result"]["resultType"] == "complete"
            assert await called(client, served, "streams", {}) == 0

    async def test_a_client_that_goes_frees_its_stream(self, served: str) -> None:
        opened = envelope("events/stream", {"name": "session.message"}, declares=[EVENTS_EXTENSION])
        async with httpx.AsyncClient(timeout=10) as client:
            async with client.stream("POST", served, **opened) as response:
                stream = frames(response.aiter_lines())
                assert (await anext(stream))["method"] == ACTIVE
                assert await called(client, served, "streams", {}) == 1
            # The connection is closed. Each call below is a round trip the
            # server takes its turn in; the stream is gone within a few.
            for _ in range(50):
                if await called(client, served, "streams", {}) == 0:
                    break
            else:
                pytest.fail("the stream of a client that went was kept")

    async def test_an_endpoint_that_answers_json_alone_cannot_push(self) -> None:
        for url in serving(app_options={"json_response": True}):
            opened = envelope(
                "events/stream", {"name": "session.message"}, declares=[EVENTS_EXTENSION]
            )
            async with httpx.AsyncClient(timeout=10) as client:
                answer = (await client.post(url, **opened)).json()
                polled = (
                    await client.post(
                        url,
                        **envelope(
                            "events/poll", {"name": "session.message"}, declares=[EVENTS_EXTENSION]
                        ),
                    )
                ).json()
            assert answer["error"]["code"] == UNSUPPORTED
            assert answer["error"]["data"] == {"feature": "deliveryMode", "value": "push"}
            assert polled["result"]["events"] == []
