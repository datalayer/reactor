# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""Events: what happened while nobody was asking.

The MCP Events extension (``io.modelcontextprotocol/events``), as a reactor
extension. A server's plugin declares its event types
(:data:`EVENT_TYPES`), the server publishes occurrences
(:func:`publish`) saying **who may read each one**, and a client reads them
with a cursor it keeps::

    events/list                      the event types, with their schemas
    events/poll {name, cursor}       the occurrences since the cursor
    events/stream {name, cursor}     the same, pushed on the open request

Two delivery modes of the extension are served, and a client picks one.
**Poll** holds nothing per client: a cursor is the whole subscription.
**Push** (``events/stream``) is a request that stays open: the server
confirms it (``notifications/events/active``), sends each occurrence as it is
published (``notifications/events/event``), says it is alive with the
position it reached (``notifications/events/heartbeat``), and ends it when
access is withdrawn (``notifications/events/terminated``). Every one carries
the id of the request in ``_meta["io.modelcontextprotocol/subscriptionId"]``.
The third mode, webhooks (``events/subscribe``, ``events/unsubscribe``), is
not served.

A stream is the poll with a wait in place of the interval: the same log, the
same cursor, the same ``truncated`` for a gap, the same audience. What it
holds is bounded — a few occurrences per stream, a few streams per principal
— and nothing a client does holds a publisher: :func:`publish` hands the
occurrence to a :class:`~reactor_mcp_server.bus.Bus` and returns. A stream
that falls behind reads the log from its cursor, as a poll would; one whose
client stopped reading is ended, and the client resumes from its cursor.

Three rules.

**An occurrence is read by its audience only.** The principal of the request
(subject, client, tenant — the verified token's) is matched against the
audience the publisher gave; an occurrence for somebody else is not skipped
visibly, it is not there.

**A cursor that cannot be resumed says so.** A position the log no longer
holds — rotated out, or from another process — answers ``truncated: true``
and starts from what is left, so a client knows it missed something.

**Nothing is bound to a connection.** A cursor is the whole subscription: a
stream that ends is opened again, on any replica, from the cursor.

@module reactor_mcp_server.extensions.events
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping, Optional, Protocol, Sequence, Union

from mcp import Method
from mcp.server.extension import Extension, MethodBinding
from mcp.server.mcpserver import require_client_extension
from mcp.shared.exceptions import MCPError
from mcp.shared.subscriptions import SUBSCRIPTION_ID_META_KEY
from mcp.types import INVALID_PARAMS, INVALID_REQUEST, PaginatedRequestParams, RequestParams
from mcp.types.version import MODERN_PROTOCOL_VERSIONS
from reactor import ExtensionManifest, PluginManifest, ReactorExtension, define_contribution_point

from reactor_mcp_server.bus import Bus, MemoryBus
from reactor_mcp_server.extension import McpExtension
from reactor_mcp_server.oauth import current_access_token
from reactor_mcp_server.points import on_protocol
from reactor_mcp_server.protocol import (
    Principal,
    ProtocolBuild,
    ProtocolExtension,
    current_principal,
)

#: The extension identifier.
EVENTS_EXTENSION = "io.modelcontextprotocol/events"

#: The event types a server offers: :class:`EventType`, by name.
EVENT_TYPES = define_contribution_point("mcp.events.types")

#: Where occurrences are kept: one :class:`EventLog`. Nothing contributed
#: keeps them in this process (:class:`MemoryEventLog`).
EVENT_LOGS = define_contribution_point("mcp.events.logs")

#: What carries an occurrence to the streams of every replica: one
#: :class:`~reactor_mcp_server.bus.Bus`. Nothing contributed reaches the
#: streams of this process (:class:`~reactor_mcp_server.bus.MemoryBus`).
EVENT_BUSES = define_contribution_point("mcp.events.buses")

#: The extension's error codes.
NOT_FOUND = -32023
FORBIDDEN = -32024
RESOURCE_EXHAUSTED = -32025
UNSUPPORTED = -32026

#: The bus of events, and the one of this process.
EventBus = Bus
MemoryEventBus = MemoryBus

logger = logging.getLogger(__name__)

_MODERN = frozenset(MODERN_PROTOCOL_VERSIONS)

# What a stream sends, by the names the extension gives them.
_ACTIVE_NOTIFICATION: Method[Any, None] = Method("notifications/events/active", dict)
_EVENT_NOTIFICATION: Method[Any, None] = Method("notifications/events/event", dict)
_HEARTBEAT_NOTIFICATION: Method[Any, None] = Method("notifications/events/heartbeat", dict)
_TERMINATED_NOTIFICATION: Method[Any, None] = Method("notifications/events/terminated", dict)


@dataclass(frozen=True)
class EventType:
    """An event type a server offers, as ``events/list`` describes it."""

    name: str
    #: JSON Schema of ``data`` in an occurrence.
    schema: Mapping[str, Any] = field(default_factory=dict)
    description: str = ""
    title: str = ""
    #: The OAuth scopes a caller's token must carry to read this type, on a
    #: host that verifies tokens.
    scopes: tuple[str, ...] = ()
    #: JSON Schema of the subscription arguments (``events/poll`` ``arguments``).
    input_schema: Mapping[str, Any] = field(default_factory=lambda: {"type": "object"})
    #: Whether an occurrence's ``data`` answers a subscription's arguments:
    #: given the arguments and the data. ``None``: every occurrence does.
    matches: Optional[Callable[[Mapping[str, Any], Mapping[str, Any]], bool]] = None

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("An event type needs a name")
        object.__setattr__(self, "scopes", tuple(self.scopes))

    def described(self, delivery: Sequence[str] = ("poll",)) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "delivery": list(delivery),
            "inputSchema": dict(self.input_schema),
            "payloadSchema": dict(self.schema),
        }
        if self.title:
            entry["title"] = self.title
        return entry


class _Everyone:
    def __repr__(self) -> str:
        return "EVERYONE"


#: The audience of an occurrence any caller of the server may read.
EVERYONE = _Everyone()

#: Who may read an occurrence: principals, or :data:`EVERYONE`. A principal
#: without a client is that subject through any client.
Audience = Union[Iterable[Principal], _Everyone]


@dataclass(frozen=True)
class Event:
    """One occurrence, as a log keeps it."""

    event_id: str
    name: str
    timestamp: str
    data: Mapping[str, Any]
    #: The principals that may read it; ``None``: everyone.
    audience: Optional[tuple[Principal, ...]] = None
    #: The position after this occurrence, given by the log.
    cursor: str = ""
    #: Who did it, when the publisher says so: never told of its own act,
    #: though it is in the audience. Without a client: through any client.
    actor: Optional[Principal] = None

    def readable_by(self, principal: Principal) -> bool:
        if self.actor is not None and _is(self.actor, principal):
            return False
        if self.audience is None:
            return True
        return any(_is(allowed, principal) for allowed in self.audience)

    def occurrence(self) -> dict[str, Any]:
        return {
            "eventId": self.event_id,
            "name": self.name,
            "timestamp": self.timestamp,
            "data": dict(self.data),
            "cursor": self.cursor,
        }


def _is(named: Principal, principal: Principal) -> bool:
    """Whether `principal` is the one `named`: the same tenant and subject,
    through the client named or, when none is, through any."""
    return (
        named.tenant == principal.tenant
        and named.subject == principal.subject
        and named.client_id in ("", principal.client_id)
    )


@dataclass(frozen=True)
class Revocation:
    """The standing of a principal changed: the streams it names end.

    Published on the bus by :meth:`EventsProtocol.end_subscriptions`, so the
    streams of every replica hear it. Plain data, as an occurrence is.
    """

    #: Whose streams; ``None``: everybody's. Without a client: any client's.
    principal: Optional[Principal] = None
    #: The event type; empty: every type.
    name: str = ""
    #: The subscription arguments a stream must carry (each key, equal).
    arguments: Mapping[str, Any] = field(default_factory=dict)
    reason: str = "Access revoked"


@dataclass(frozen=True)
class EventPage:
    """What a log answers a read with."""

    events: tuple[Event, ...]
    #: The position after what was read: what the client keeps.
    cursor: str
    #: The cursor given could not be resumed: occurrences were skipped.
    truncated: bool = False
    #: More is there now: read again at once.
    has_more: bool = False
    #: Where the read started when it is not the cursor given (set with
    #: `truncated`): the position a stream tells its client it resumed from.
    start: str = ""


class EventLog(Protocol):
    """Where occurrences are kept. Both methods are bounded."""

    async def append(self, event: Event) -> Event:
        """Keep an occurrence and answer it with its cursor."""
        ...

    async def read(
        self,
        cursor: Optional[str],
        types: Sequence[str],
        principal: Principal,
        limit: int,
    ) -> EventPage:
        """The occurrences of `types` after `cursor` that `principal` may
        read, `limit` at most. ``None`` is now: nothing is replayed."""
        ...


class MemoryEventLog:
    """Occurrences in this process: the last `capacity` of them.

    A cursor is this log's name and a position. A position that rotated out,
    or the cursor of another log (a restart, another process), is answered
    from what is held and marked ``truncated``. A read examines `scan` held
    occurrences at most, whoever asks: a caller whose occurrences are far
    apart is told to read again, never made to wait for the whole log.
    """

    def __init__(self, *, capacity: int = 10_000, scan: int = 1_000) -> None:
        self._name = uuid.uuid4().hex[:12]
        self._events: deque[Event] = deque(maxlen=capacity)
        #: The position of the next occurrence appended.
        self._next = 0
        self._scan = scan

    def _cursor(self, position: int) -> str:
        return f"{self._name}:{position}"

    async def append(self, event: Event) -> Event:
        self._next += 1
        kept = replace(event, cursor=self._cursor(self._next))
        self._events.append(kept)
        return kept

    async def read(
        self,
        cursor: Optional[str],
        types: Sequence[str],
        principal: Principal,
        limit: int,
    ) -> EventPage:
        if cursor is None:
            return EventPage(events=(), cursor=self._cursor(self._next))
        oldest = self._next - len(self._events)
        name, _, position = cursor.partition(":")
        truncated = name != self._name or not position.isdigit()
        start = oldest if truncated else int(position)
        if start < oldest or start > self._next:
            truncated, start = True, oldest
        wanted = set(types)
        found: list[Event] = []
        examined = start
        end = min(self._next, start + self._scan)
        while examined < end and len(found) < limit:
            event = self._events[examined - oldest]
            examined += 1
            if event.name in wanted and event.readable_by(principal):
                found.append(event)
        return EventPage(
            events=tuple(found),
            cursor=self._cursor(examined),
            truncated=truncated,
            has_more=examined < self._next,
            start=self._cursor(start) if truncated else "",
        )


# --- The protocol ------------------------------------------------------------


class PollEventsRequestParams(RequestParams):
    """``events/poll``."""

    name: str
    arguments: Optional[dict[str, Any]] = None
    cursor: Optional[str] = None
    max_age_ms: Optional[int] = None
    max_events: Optional[int] = None


class StreamEventsRequestParams(RequestParams):
    """``events/stream``: one subscription, pushed on the open request."""

    name: str
    arguments: Optional[dict[str, Any]] = None
    cursor: Optional[str] = None
    max_age_ms: Optional[int] = None
    heartbeat_ms: Optional[int] = None


@dataclass(frozen=True)
class EventSettings:
    """How a host's events behave."""

    #: The most occurrences one poll answers, and one read of a stream takes.
    max_events: int = 100
    #: What a client is told to wait before the next poll.
    next_poll_ms: int = 2000
    #: Whether ``events/stream`` is served. Off: poll alone, as each type lists.
    push: bool = True
    #: The heartbeat of a stream whose client suggests none, and the bounds a
    #: suggestion is kept within.
    heartbeat_ms: int = 30_000
    min_heartbeat_ms: int = 1_000
    max_heartbeat_ms: int = 60_000
    #: The streams one principal (subject, client, tenant) holds open at most.
    max_subscriptions_per_principal: int = 16
    #: The streams this process holds open at most.
    max_subscriptions: int = 10_000
    #: The occurrences a stream holds for a client that reads slower than
    #: they come. Past it the stream holds none and reads the log from its
    #: cursor, as a poll would.
    max_buffered_events: int = 256
    #: The longest one write to a client may take; past it the stream is
    #: ended, and the client resumes from its cursor.
    send_timeout_seconds: float = 30.0
    #: Whether a stream sends an occurrence as the bus hands it. Off: the bus
    #: only wakes the stream, which reads every occurrence from the log —
    #: for a log whose order is settled after the append.
    deliver_from_bus: bool = True


class _Subscription:
    """One open stream: who reads, what, and the little it holds.

    Everything here is touched from the event loop only, and :meth:`offer`
    and :meth:`end` never wait: they are what a publisher runs.
    """

    def __init__(
        self,
        principal: Principal,
        event_type: EventType,
        arguments: Mapping[str, Any],
        settings: EventSettings,
    ) -> None:
        self.principal = principal
        self.name = event_type.name
        self.arguments = dict(arguments)
        self._matches = event_type.matches
        self._direct = settings.deliver_from_bus
        self._capacity = max(1, settings.max_buffered_events)
        #: The position after what the client was sent.
        self.cursor: Optional[str] = None
        #: Occurrences handed by the bus and not sent yet.
        self.buffer: deque[Event] = deque()
        #: The log is to be read from the cursor before anything else is sent.
        self.replay = False
        #: Why access was withdrawn, once it was: the stream says so and ends.
        self.reason: Optional[str] = None
        #: The server is closing it: it ends with its result, and no error.
        self.closing = False
        self.wake = asyncio.Event()
        # The ids sent last, so an occurrence both read and handed is sent once.
        self._sent: deque[str] = deque()
        self._sent_ids: set[str] = set()

    def offer(self, event: Event) -> None:
        """Take an occurrence the bus hands, if it is this stream's."""
        if self.reason is not None or self.closing or not event.readable_by(self.principal):
            return
        if self._matches is not None and not self._matches(self.arguments, event.data):
            return
        if self.replay:
            # The log is about to be read, and has it.
            pass
        elif not self._direct or len(self.buffer) >= self._capacity:
            # Behind: hold nothing, and read the log from the cursor.
            self.buffer.clear()
            self.replay = True
        else:
            self.buffer.append(event)
        self.wake.set()

    def end(self, reason: str) -> None:
        """Access was withdrawn."""
        if self.reason is None:
            self.reason = reason
            self.buffer.clear()
            self.wake.set()

    def close(self) -> None:
        """The server ends it, with nothing to reproach its client."""
        self.closing = True
        self.buffer.clear()
        self.wake.set()

    def revoked_by(self, revocation: Revocation) -> bool:
        if revocation.principal is not None and not _is(revocation.principal, self.principal):
            return False
        return all(
            key in self.arguments and self.arguments[key] == value
            for key, value in revocation.arguments.items()
        )

    def first(self, event_id: str) -> bool:
        """Whether this occurrence was not sent lately; it is noted as sent."""
        if event_id in self._sent_ids:
            return False
        self._sent.append(event_id)
        self._sent_ids.add(event_id)
        if len(self._sent) > self._capacity:
            self._sent_ids.discard(self._sent.popleft())
        return True


class EventsProtocol(ProtocolExtension):
    """The events extension on a host: one log, one bus, the types declared
    and the streams open in this process."""

    identifier = EVENTS_EXTENSION

    def __init__(
        self,
        settings: Optional[EventSettings] = None,
        log: Optional[EventLog] = None,
        bus: Optional[Bus] = None,
    ) -> None:
        self.settings = settings or EventSettings()
        self._log: Optional[EventLog] = log
        self._bus: Optional[Bus] = None
        self._leave: Optional[Callable[[], None]] = None
        #: The types declared, once a server was built.
        self._known: Optional[set[str]] = None
        #: The open streams, by event type: what a publish walks.
        self._streams: dict[str, dict[int, _Subscription]] = {}
        self._held: dict[str, int] = {}
        self._open = 0
        if bus is not None:
            self._listen_to(bus)

    @property
    def log(self) -> EventLog:
        if self._log is None:
            self._log = MemoryEventLog()
        return self._log

    @property
    def bus(self) -> Bus:
        """What carries an occurrence to the streams: the bus contributed, the
        one given, or this process's own."""
        if self._bus is None:
            self._listen_to(MemoryBus())
        assert self._bus is not None
        return self._bus

    def _listen_to(self, bus: Bus) -> None:
        if bus is self._bus:
            return
        if self._leave is not None:
            self._leave()
        self._bus = bus
        self._leave = bus.subscribe(self._heard)

    def close(self) -> None:
        """Leave the bus and end the streams of this process."""
        if self._leave is not None:
            self._leave()
            self._leave = None
        for streams in self._streams.values():
            for stream in streams.values():
                stream.close()

    def extension(self, build: ProtocolBuild) -> Extension:
        logs = build.values(EVENT_LOGS)
        if len(logs) > 1:
            raise ValueError(f"{len(logs)} event logs were contributed: a host keeps one")
        if logs:
            self._log = logs[0]
        buses = build.values(EVENT_BUSES)
        if len(buses) > 1:
            raise ValueError(f"{len(buses)} event buses were contributed: a host keeps one")
        if buses:
            self._listen_to(buses[0])
        types: dict[str, EventType] = {}
        for value in build.values(EVENT_TYPES):
            if not isinstance(value, EventType):
                raise ValueError(f"{value!r} was contributed as an event type and is not one")
            if value.name in types:
                raise ValueError(f"The event type {value.name} was declared twice")
            types[value.name] = value
        self._known = (self._known or set()) | set(types)
        return _Events(self, types, build.tenant_id)

    async def publish(
        self,
        name: str,
        data: Mapping[str, Any],
        audience: Audience,
        *,
        event_id: str = "",
        actor: Optional[Principal] = None,
    ) -> Event:
        """Keep one occurrence of the event type `name`, and hand it to the
        streams that follow it.

        `audience` says who may read it: principals, or :data:`EVERYONE`.
        `event_id` is the upstream system's own id when there is one, so a
        client can discard a duplicate. `actor` is who did it: in the
        audience or not, it is never told of its own act.

        The log is the one thing waited for. No client is: the occurrence is
        handed to the bus, which never waits, and each stream sends it in its
        own time.
        """
        if self._known is not None and name not in self._known:
            raise ValueError(f"{name} is not an event type this server declared")
        if isinstance(audience, _Everyone):
            readers: Optional[tuple[Principal, ...]] = None
        else:
            readers = tuple(audience)
            if not readers:
                raise ValueError(f"An occurrence of {name} has nobody to read it")
        kept = await self.log.append(
            Event(
                event_id=event_id or f"evt_{uuid.uuid4().hex}",
                name=name,
                timestamp=datetime.now(timezone.utc)
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z"),
                data=dict(data),
                audience=readers,
                actor=actor,
            )
        )
        if actor is not None and kept.actor is None:
            # A log that keeps its own copy still answers who did it.
            kept = replace(kept, actor=actor)
        self.bus.publish(kept)
        return kept

    def end_subscriptions(
        self,
        principal: Optional[Principal] = None,
        *,
        name: str = "",
        arguments: Optional[Mapping[str, Any]] = None,
        reason: str = "Access revoked",
    ) -> None:
        """End the streams of a principal whose standing changed, on every
        replica: each is told ``notifications/events/terminated`` (Forbidden,
        with `reason`) and closed.

        `principal` without a client is that subject through any client;
        ``None`` is everybody (an event type withdrawn). `name` keeps it to
        one event type, `arguments` to the streams that carry each of these
        subscription arguments. A stream opened again is authorized again,
        as any request is. Never waits.
        """
        self.bus.publish(
            Revocation(principal=principal, name=name, arguments=dict(arguments or {}), reason=reason)
        )

    def subscriptions(self, principal: Optional[Principal] = None) -> int:
        """How many streams are open in this process — of one principal
        (subject, client, tenant), or of everybody."""
        return self._open if principal is None else self._held.get(principal.key, 0)

    # -- the streams of this process -----------------------------------------

    def _heard(self, message: Any) -> None:
        """What the bus calls: O(streams of that event type), nothing waited."""
        if isinstance(message, Event):
            streams = self._streams.get(message.name)
            if streams:
                for stream in streams.values():
                    stream.offer(message)
        elif isinstance(message, Revocation):
            names = (message.name,) if message.name else tuple(self._streams)
            for name in names:
                for stream in self._streams.get(name, {}).values():
                    if stream.revoked_by(message):
                        stream.end(message.reason)

    def _opened(
        self, principal: Principal, event_type: EventType, arguments: Mapping[str, Any]
    ) -> _Subscription:
        settings = self.settings
        held = self._held.get(principal.key, 0)
        if held >= settings.max_subscriptions_per_principal:
            raise MCPError(
                code=RESOURCE_EXHAUSTED,
                message=(
                    f"{held} event streams are open for this caller: close one, or poll"
                ),
                data={"limit": "subscriptions", "max": settings.max_subscriptions_per_principal},
            )
        if self._open >= settings.max_subscriptions:
            raise MCPError(
                code=RESOURCE_EXHAUSTED,
                message="This server holds as many event streams as it can: poll",
                data={"limit": "subscriptions", "max": settings.max_subscriptions},
            )
        # The bus is listened to before the first stream is: nothing is missed.
        _ = self.bus
        stream = _Subscription(principal, event_type, arguments, settings)
        self._streams.setdefault(event_type.name, {})[id(stream)] = stream
        self._held[principal.key] = held + 1
        self._open += 1
        return stream

    def _closed(self, stream: _Subscription) -> None:
        streams = self._streams.get(stream.name)
        if streams is None or streams.pop(id(stream), None) is None:
            return
        if not streams:
            del self._streams[stream.name]
        held = self._held.get(stream.principal.key, 0) - 1
        if held > 0:
            self._held[stream.principal.key] = held
        else:
            self._held.pop(stream.principal.key, None)
        self._open -= 1


def _streams_notifications(ctx: Any) -> bool:
    """Whether the request can carry notifications before its answer.

    The one transport that cannot is streamable HTTP answering JSON alone
    (``json_response``): what is sent there is dropped, so a stream would be
    silent. Anything not known to be that is taken to stream.
    """
    outbound = getattr(getattr(ctx, "session", None), "_request_outbound", None)
    return outbound is None or getattr(outbound, "sink", outbound) is not None


class _Events(Extension):
    """The SDK extension of one built server: ``events/list``, ``events/poll``
    and ``events/stream``, over the types that server's tenant declared."""

    identifier = EVENTS_EXTENSION

    def __init__(
        self, protocol: EventsProtocol, types: Mapping[str, EventType], tenant_id: Optional[str]
    ) -> None:
        self._protocol = protocol
        self._types = dict(types)
        self._tenant = tenant_id
        self._described = [self._types[name] for name in sorted(self._types)]
        self._delivery = ("poll", "push") if protocol.settings.push else ("poll",)

    def methods(self) -> Sequence[MethodBinding]:
        bindings = [
            MethodBinding("events/list", PaginatedRequestParams, self._list, _MODERN),
            MethodBinding("events/poll", PollEventsRequestParams, self._poll, _MODERN),
        ]
        if self._protocol.settings.push:
            bindings.append(
                MethodBinding("events/stream", StreamEventsRequestParams, self._stream, _MODERN)
            )
        return tuple(bindings)

    @staticmethod
    def _holds(event_type: EventType) -> bool:
        if not event_type.scopes:
            return True
        token = current_access_token()
        return token is not None and set(event_type.scopes) <= set(token.scopes)

    def _asked(self, ctx: Any, name: str) -> EventType:
        """The event type a poll or a stream names, for a caller that may
        read it."""
        # Never an event to a client that did not say it reads them.
        require_client_extension(ctx, EVENTS_EXTENSION)
        event_type = self._types.get(name)
        if event_type is None:
            raise MCPError(
                code=NOT_FOUND, message=f"Unknown event: {name}", data={"kind": "event"}
            )
        if not self._holds(event_type):
            raise MCPError(code=FORBIDDEN, message=f"Not permitted to read {name}")
        return event_type

    async def _list(self, ctx: Any, params: Any) -> dict[str, Any]:
        return {
            "events": [
                item.described(self._delivery) for item in self._described if self._holds(item)
            ]
        }

    async def _poll(self, ctx: Any, params: Any) -> dict[str, Any]:
        event_type = self._asked(ctx, params.name)
        settings = self._protocol.settings
        limit = settings.max_events
        if params.max_events is not None:
            if params.max_events < 1:
                raise MCPError(code=INVALID_PARAMS, message="maxEvents is at least 1")
            limit = min(limit, params.max_events)
        page = await self._protocol.log.read(
            params.cursor, (event_type.name,), current_principal(self._tenant), limit
        )
        events, truncated = _selected(
            page, event_type, params.arguments, params.max_age_ms if params.cursor else None
        )
        return {
            "events": [item.occurrence() for item in events],
            "cursor": page.cursor,
            "truncated": truncated,
            "hasMore": page.has_more,
            "nextPollMs": 0 if page.has_more else settings.next_poll_ms,
        }

    async def _stream(self, ctx: Any, params: Any) -> dict[str, Any]:
        """One subscription, pushed until the client closes the request, the
        principal's access is withdrawn, or its token expires."""
        event_type = self._asked(ctx, params.name)
        subscription_id = ctx.request_id
        if subscription_id is None:
            raise MCPError(code=INVALID_REQUEST, message="events/stream requires a request id")
        if not _streams_notifications(ctx):
            raise MCPError(
                code=UNSUPPORTED,
                message="This endpoint answers JSON alone and cannot push: poll",
                data={"feature": "deliveryMode", "value": "push"},
            )
        protocol = self._protocol
        settings = protocol.settings
        principal = current_principal(self._tenant)
        token = current_access_token()
        expires_at = getattr(token, "expires_at", None)
        #: Monotonic seconds at which the token that opened the stream ends.
        deadline = (
            time.monotonic() + (expires_at - time.time()) if expires_at is not None else None
        )
        suggested = params.heartbeat_ms or settings.heartbeat_ms
        heartbeat_ms = max(settings.min_heartbeat_ms, min(settings.max_heartbeat_ms, suggested))
        meta = {SUBSCRIPTION_ID_META_KEY: subscription_id}
        types = (event_type.name,)
        send = ctx.session.notify

        async def tell(method: Method[Any, None], body: dict[str, Any]) -> None:
            async with asyncio.timeout(settings.send_timeout_seconds):
                await send(method, {**body, "_meta": meta})

        # Listened to before the log is first read: an occurrence published
        # meanwhile is held, not missed.
        stream = protocol._opened(principal, event_type, params.arguments or {})  # noqa: SLF001
        stream.cursor = params.cursor

        async def catch_up(first: bool) -> None:
            """Read the log from the cursor, as a poll does, and send it."""
            page = await protocol.log.read(stream.cursor, types, principal, settings.max_events)
            events, truncated = _selected(
                page,
                event_type,
                stream.arguments,
                params.max_age_ms if first and stream.cursor is not None else None,
            )
            if first or truncated:
                # A gap is said, on the stream, and delivery goes on.
                resumed = stream.cursor if events and stream.cursor is not None else page.cursor
                await tell(
                    _ACTIVE_NOTIFICATION,
                    {
                        "cursor": page.start or resumed,
                        "truncated": truncated,
                        "heartbeatMs": heartbeat_ms,
                    },
                )
            for event in events:
                if stream.first(event.event_id):
                    await tell(_EVENT_NOTIFICATION, event.occurrence())
                stream.cursor = event.cursor or stream.cursor
            stream.cursor = page.cursor
            if page.has_more:
                stream.replay = True

        try:
            await catch_up(True)
            while True:
                if stream.reason is not None:
                    await tell(
                        _TERMINATED_NOTIFICATION,
                        {
                            "error": {
                                "code": FORBIDDEN,
                                "message": "Forbidden",
                                "data": {"reason": stream.reason},
                            }
                        },
                    )
                    break
                if stream.closing:
                    break
                wait = heartbeat_ms / 1000
                if deadline is not None:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        # The token ended: the client opens it again with a new one.
                        break
                    wait = min(wait, left)
                if stream.replay:
                    stream.replay = False
                    await catch_up(False)
                elif stream.buffer:
                    event = stream.buffer.popleft()
                    if stream.first(event.event_id):
                        await tell(_EVENT_NOTIFICATION, event.occurrence())
                    stream.cursor = event.cursor or stream.cursor
                else:
                    # Nothing was awaited since the checks above: a publish
                    # cannot fall between them and the wait.
                    stream.wake.clear()
                    try:
                        async with asyncio.timeout(wait):
                            await stream.wake.wait()
                    except TimeoutError:
                        if deadline is None or time.monotonic() < deadline:
                            await tell(_HEARTBEAT_NOTIFICATION, {"cursor": stream.cursor})
        except TimeoutError:
            # A client that stopped reading: ended, without a publisher ever
            # having waited for it. It resumes from its cursor.
            logger.info("An event stream of %s was ended: its client reads too slowly", stream.name)
        finally:
            protocol._closed(stream)  # noqa: SLF001
        return {"_meta": meta}


def _selected(
    page: EventPage,
    event_type: EventType,
    arguments: Optional[Mapping[str, Any]],
    max_age_ms: Optional[int],
) -> tuple[tuple[Event, ...], bool]:
    """What of a page answers a subscription, and whether something was
    skipped: the same for a poll and for a stream."""
    events = page.events
    truncated = page.truncated
    if event_type.matches is not None:
        given = arguments or {}
        events = tuple(item for item in events if event_type.matches(given, item.data))
    if max_age_ms is not None and events:
        oldest = datetime.now(timezone.utc).timestamp() - max_age_ms / 1000
        recent = tuple(item for item in events if _seconds(item.timestamp) >= oldest)
        truncated = truncated or len(recent) != len(events)
        events = recent
    return events, truncated


def _seconds(timestamp: str) -> float:
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()


# --- The reactor extension ---------------------------------------------------

#: The events protocol of this process's host, for :func:`publish`.
_ACTIVE: Optional[EventsProtocol] = None


def _active() -> EventsProtocol:
    if _ACTIVE is None:
        raise RuntimeError(
            "No host of this process loaded the events extension "
            "(reactor_mcp_server.extensions.events)"
        )
    return _ACTIVE


async def publish(
    name: str,
    data: Mapping[str, Any],
    audience: Audience,
    *,
    event_id: str = "",
    actor: Optional[Principal] = None,
) -> Event:
    """Publish one occurrence on this process's host.

    ::

        await publish(
            "session.message",
            {"session": uid, "from": author},
            audience=[Principal(subject=member) for member in members],
            actor=Principal(subject=author),      # never told of its own
        )

    :raises RuntimeError: when the host did not load the events extension.
    """
    return await _active().publish(name, data, audience, event_id=event_id, actor=actor)


def end_subscriptions(
    principal: Optional[Principal] = None,
    *,
    name: str = "",
    arguments: Optional[Mapping[str, Any]] = None,
    reason: str = "Access revoked",
) -> None:
    """End the event streams of a principal whose standing changed, on this
    process's host and, through its bus, on every replica
    (:meth:`EventsProtocol.end_subscriptions`).

    :raises RuntimeError: when the host did not load the events extension.
    """
    _active().end_subscriptions(principal, name=name, arguments=arguments, reason=reason)


class EventsPlugin(McpExtension):
    """The plugin that makes a host speak events."""

    def __init__(
        self,
        settings: Optional[EventSettings] = None,
        log: Optional[EventLog] = None,
        bus: Optional[Bus] = None,
    ) -> None:
        self.protocol = EventsProtocol(settings, log, bus)
        global _ACTIVE
        _ACTIVE = self.protocol

    def manifest(self) -> PluginManifest:
        from reactor_mcp_server import __version__  # noqa: PLC0415

        return PluginManifest(
            name="mcp-events",
            version=__version__,
            display_name="MCP Events",
            description=(
                "Occurrences a client reads with a cursor, by poll or pushed "
                "(io.modelcontextprotocol/events)"
            ),
            activation_events=[on_protocol()],
            contribution_points=[EVENT_TYPES.id, EVENT_LOGS.id, EVENT_BUSES.id],
        )

    def toolsets(self) -> Sequence[Any]:
        return ()

    def protocol_extensions(self) -> Sequence[Any]:
        return (self.protocol,)

    def on_stop(self) -> None:
        global _ACTIVE
        self.protocol.close()
        if _ACTIVE is self.protocol:
            _ACTIVE = None


def extension(
    settings: Optional[EventSettings] = None,
    log: Optional[EventLog] = None,
    bus: Optional[Bus] = None,
) -> ReactorExtension:
    """The Events extension, for ``McpHost.add`` and the entry point
    ``reactor.mcp.extensions``. `log` is where occurrences are kept and `bus`
    what carries them to the streams, when no plugin contributes one."""
    plugin = EventsPlugin(settings, log, bus)
    return ReactorExtension(
        manifest=ExtensionManifest(
            name="mcp-events",
            display_name="MCP Events",
            description="Occurrences a client reads with a cursor, by poll or pushed",
        ),
        plugins=[(plugin.manifest(), plugin)],
    )
