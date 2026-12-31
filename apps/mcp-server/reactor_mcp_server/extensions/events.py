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

Delivery is **poll**: the server holds nothing per client, which is what a
server without sessions can promise. ``events/stream`` (push on an open
request) and ``events/subscribe`` (webhooks) are not served; each event type
lists ``poll`` as its one delivery mode, so a client picks it.

Three rules.

**An occurrence is read by its audience only.** The principal of the request
(subject, client, tenant — the verified token's) is matched against the
audience the publisher gave; an occurrence for somebody else is not skipped
visibly, it is not there.

**A cursor that cannot be resumed says so.** A position the log no longer
holds — rotated out, or from another process — answers ``truncated: true``
and starts from what is left, so a client knows it missed something.

**Nothing is bound to a connection.** A cursor is the whole subscription.

@module reactor_mcp_server.extensions.events
"""

from __future__ import annotations

import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping, Optional, Protocol, Sequence, Union

from mcp.server.extension import Extension, MethodBinding
from mcp.server.mcpserver import require_client_extension
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, PaginatedRequestParams, RequestParams
from mcp.types.version import MODERN_PROTOCOL_VERSIONS
from reactor import ExtensionManifest, PluginManifest, ReactorExtension, define_contribution_point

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

#: The extension's error codes.
NOT_FOUND = -32023
FORBIDDEN = -32024

_MODERN = frozenset(MODERN_PROTOCOL_VERSIONS)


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

    def described(self) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "name": self.name,
            "description": self.description,
            "delivery": ["poll"],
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

    def readable_by(self, principal: Principal) -> bool:
        if self.audience is None:
            return True
        for allowed in self.audience:
            if (
                allowed.tenant == principal.tenant
                and allowed.subject == principal.subject
                and allowed.client_id in ("", principal.client_id)
            ):
                return True
        return False

    def occurrence(self) -> dict[str, Any]:
        return {
            "eventId": self.event_id,
            "name": self.name,
            "timestamp": self.timestamp,
            "data": dict(self.data),
            "cursor": self.cursor,
        }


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
        kept = Event(
            event_id=event.event_id,
            name=event.name,
            timestamp=event.timestamp,
            data=event.data,
            audience=event.audience,
            cursor=self._cursor(self._next),
        )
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
        )


# --- The protocol ------------------------------------------------------------


class PollEventsRequestParams(RequestParams):
    """``events/poll``."""

    name: str
    arguments: Optional[dict[str, Any]] = None
    cursor: Optional[str] = None
    max_age_ms: Optional[int] = None
    max_events: Optional[int] = None


@dataclass(frozen=True)
class EventSettings:
    """How a host's events behave."""

    #: The most occurrences one poll answers.
    max_events: int = 100
    #: What a client is told to wait before the next poll.
    next_poll_ms: int = 2000


class EventsProtocol(ProtocolExtension):
    """The events extension on a host: one log and the types declared."""

    identifier = EVENTS_EXTENSION

    def __init__(
        self, settings: Optional[EventSettings] = None, log: Optional[EventLog] = None
    ) -> None:
        self.settings = settings or EventSettings()
        self._log: Optional[EventLog] = log
        #: The types declared, once a server was built.
        self._known: Optional[set[str]] = None

    @property
    def log(self) -> EventLog:
        if self._log is None:
            self._log = MemoryEventLog()
        return self._log

    def extension(self, build: ProtocolBuild) -> Extension:
        logs = build.values(EVENT_LOGS)
        if len(logs) > 1:
            raise ValueError(f"{len(logs)} event logs were contributed: a host keeps one")
        if logs:
            self._log = logs[0]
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
    ) -> Event:
        """Keep one occurrence of the event type `name`.

        `audience` says who may read it: principals, or :data:`EVERYONE`.
        `event_id` is the upstream system's own id when there is one, so a
        client can discard a duplicate.
        """
        if self._known is not None and name not in self._known:
            raise ValueError(f"{name} is not an event type this server declared")
        if isinstance(audience, _Everyone):
            readers: Optional[tuple[Principal, ...]] = None
        else:
            readers = tuple(audience)
            if not readers:
                raise ValueError(f"An occurrence of {name} has nobody to read it")
        return await self.log.append(
            Event(
                event_id=event_id or f"evt_{uuid.uuid4().hex}",
                name=name,
                timestamp=datetime.now(timezone.utc)
                .isoformat(timespec="milliseconds")
                .replace("+00:00", "Z"),
                data=dict(data),
                audience=readers,
            )
        )


class _Events(Extension):
    """The SDK extension of one built server: ``events/list`` and
    ``events/poll``, over the types that server's tenant declared."""

    identifier = EVENTS_EXTENSION

    def __init__(
        self, protocol: EventsProtocol, types: Mapping[str, EventType], tenant_id: Optional[str]
    ) -> None:
        self._protocol = protocol
        self._types = dict(types)
        self._tenant = tenant_id
        self._described = [self._types[name] for name in sorted(self._types)]

    def methods(self) -> Sequence[MethodBinding]:
        return (
            MethodBinding("events/list", PaginatedRequestParams, self._list, _MODERN),
            MethodBinding("events/poll", PollEventsRequestParams, self._poll, _MODERN),
        )

    @staticmethod
    def _holds(event_type: EventType) -> bool:
        if not event_type.scopes:
            return True
        token = current_access_token()
        return token is not None and set(event_type.scopes) <= set(token.scopes)

    async def _list(self, ctx: Any, params: Any) -> dict[str, Any]:
        return {"events": [item.described() for item in self._described if self._holds(item)]}

    async def _poll(self, ctx: Any, params: Any) -> dict[str, Any]:
        # Never an event to a client that did not say it reads them.
        require_client_extension(ctx, EVENTS_EXTENSION)
        event_type = self._types.get(params.name)
        if event_type is None:
            raise MCPError(
                code=NOT_FOUND, message=f"Unknown event: {params.name}", data={"kind": "event"}
            )
        if not self._holds(event_type):
            raise MCPError(code=FORBIDDEN, message=f"Not permitted to read {params.name}")
        settings = self._protocol.settings
        limit = settings.max_events
        if params.max_events is not None:
            if params.max_events < 1:
                raise MCPError(code=INVALID_PARAMS, message="maxEvents is at least 1")
            limit = min(limit, params.max_events)
        page = await self._protocol.log.read(
            params.cursor, (event_type.name,), current_principal(self._tenant), limit
        )
        events = page.events
        truncated = page.truncated
        if event_type.matches is not None:
            arguments = params.arguments or {}
            events = tuple(item for item in events if event_type.matches(arguments, item.data))
        if params.max_age_ms is not None and params.cursor is not None and events:
            oldest = datetime.now(timezone.utc).timestamp() - params.max_age_ms / 1000
            recent = tuple(item for item in events if _seconds(item.timestamp) >= oldest)
            truncated = truncated or len(recent) != len(events)
            events = recent
        return {
            "events": [item.occurrence() for item in events],
            "cursor": page.cursor,
            "truncated": truncated,
            "hasMore": page.has_more,
            "nextPollMs": 0 if page.has_more else settings.next_poll_ms,
        }


def _seconds(timestamp: str) -> float:
    return datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()


# --- The reactor extension ---------------------------------------------------

#: The events protocol of this process's host, for :func:`publish`.
_ACTIVE: Optional[EventsProtocol] = None


async def publish(
    name: str,
    data: Mapping[str, Any],
    audience: Audience,
    *,
    event_id: str = "",
) -> Event:
    """Publish one occurrence on this process's host.

    ::

        await publish(
            "session.message",
            {"session": uid, "from": author},
            audience=[Principal(subject=member) for member in members],
        )

    :raises RuntimeError: when the host did not load the events extension.
    """
    if _ACTIVE is None:
        raise RuntimeError(
            "No host of this process loaded the events extension "
            "(reactor_mcp_server.extensions.events)"
        )
    return await _ACTIVE.publish(name, data, audience, event_id=event_id)


class EventsPlugin(McpExtension):
    """The plugin that makes a host speak events."""

    def __init__(
        self, settings: Optional[EventSettings] = None, log: Optional[EventLog] = None
    ) -> None:
        self.protocol = EventsProtocol(settings, log)
        global _ACTIVE
        _ACTIVE = self.protocol

    def manifest(self) -> PluginManifest:
        from reactor_mcp_server import __version__  # noqa: PLC0415

        return PluginManifest(
            name="mcp-events",
            version=__version__,
            display_name="MCP Events",
            description="Occurrences a client reads with a cursor (io.modelcontextprotocol/events)",
            activation_events=[on_protocol()],
            contribution_points=[EVENT_TYPES.id, EVENT_LOGS.id],
        )

    def toolsets(self) -> Sequence[Any]:
        return ()

    def protocol_extensions(self) -> Sequence[Any]:
        return (self.protocol,)

    def on_stop(self) -> None:
        global _ACTIVE
        if _ACTIVE is self.protocol:
            _ACTIVE = None


def extension(
    settings: Optional[EventSettings] = None, log: Optional[EventLog] = None
) -> ReactorExtension:
    """The Events extension, for ``McpHost.add`` and the entry point
    ``reactor.mcp.extensions``. `log` is where occurrences are kept when no
    plugin contributes one."""
    plugin = EventsPlugin(settings, log)
    return ReactorExtension(
        manifest=ExtensionManifest(
            name="mcp-events",
            display_name="MCP Events",
            description="Occurrences a client reads with a cursor",
        ),
        plugins=[(plugin.manifest(), plugin)],
    )
