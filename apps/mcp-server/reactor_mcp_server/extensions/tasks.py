# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""Tasks: a call whose answer outlives the request that asked for it.

The MCP Tasks extension (``io.modelcontextprotocol/tasks``), as a reactor
extension. A host that loads it honours ``@tool(task="optional")`` and
``@tool(task="required")``: the call answers a **task**, the work goes
on, and the client asks for the outcome whenever it likes — from another
connection, after a reconnect, from a server that keeps no session.

Both shapes of the protocol are spoken, and a client gets the one it asked in:

* **the extension** (revision 2026-07-28): the client declares the extension,
  the *server* decides, ``tools/call`` answers ``resultType: "task"``,
  ``tasks/get`` carries the ``result`` or the ``error``, ``tasks/update``
  answers the ``inputRequests``, ``tasks/cancel`` is acknowledged;
* **specification 2025-11-25**: the *client* asks with a ``task`` object in
  the request, ``tools/list`` says which tools take one
  (``execution.taskSupport``), and ``tasks/get``, ``tasks/result`` (which
  waits for the end), ``tasks/list`` and ``tasks/cancel`` are served.

**A short call answers inline.** In the extension's shape the server decides
call by call, and a call of an ``optional`` tool that ends within
:attr:`TaskSettings.inline_seconds` answers what the plain call would: no
task is created, none is ever visible. A call still running at the bound
answers a task, and the work it started is the task's: nothing runs twice.
A ``required`` tool, a call carrying an idempotency key and a handler that
asks for input or says its ending early are tasks at once. Specification
2025-11-25 has no such window: a request that carries ``task`` is answered
a task (its *Result Retrieval* rule 1).

Four rules, and most of the code is one of them.

**Never a task to a client that did not ask.** A client that declared nothing
gets the plain call of an ``optional`` tool, and a refusal of a ``required``
one. A task handed to a client that does not know what one is would be read
as the tool's output.

**A task belongs to whoever created it.** The record keeps the principal
(subject, client, tenant) of the verified token at creation and the scopes
its tool required. Every ``tasks/*`` call from anybody else answers "no such
task" — the answer for one that never existed.

**A failure is a failed task, not an empty one**, and **an expired task is
gone, not empty**.

**A change of status is told to who follows it, and nobody waits for that.**
In the extension's shape the creator follows its tasks on a
``subscriptions/listen`` stream (``notifications.taskIds``) and is sent
``notifications/tasks`` with the whole task, as ``tasks/get`` would answer
it; in specification 2025-11-25 the connection that created the task is sent
``notifications/tasks/status``. Polling answers the same either way: a
notification is an addition, never the only way to know.

**Nothing is bound to a connection.** The record is found by its id and its
principal; the work runs in this process, and its record lives in a
:class:`TaskStore` a server may put elsewhere
(:data:`TASK_STORES`).

@module reactor_mcp_server.extensions.tasks
"""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import time
import uuid
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Mapping, Optional, Protocol, Sequence

from mcp import Method
from mcp.server.extension import Extension, MethodBinding
from mcp.server.mcpserver import MCPServer, require_client_extension
from mcp.shared.exceptions import MCPError
from mcp.shared.subscriptions import SUBSCRIPTION_ID_META_KEY
from mcp.types import (
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    CancelTaskRequestParams,
    GetTaskPayloadRequestParams,
    GetTaskRequestParams,
    PaginatedRequestParams,
    RequestParams,
    TaskStatusNotification,
)
from mcp.types.version import HANDSHAKE_PROTOCOL_VERSIONS, MODERN_PROTOCOL_VERSIONS
from pydantic import BaseModel
from reactor import ExtensionManifest, PluginManifest, ReactorExtension, define_contribution_point

from reactor_mcp_server.bus import Bus, MemoryBus
from reactor_mcp_server.extension import McpExtension
from reactor_mcp_server.oauth import current_access_token
from reactor_mcp_server.points import on_protocol
from reactor_mcp_server.protocol import (
    Principal,
    ProtocolBuild,
    ProtocolExtension,
    client_supports,
    current_principal,
)

logger = logging.getLogger(__name__)

#: The extension identifier.
TASKS_EXTENSION = "io.modelcontextprotocol/tasks"

#: Where a server says where its tasks are kept: one :class:`TaskStore`.
#: Nothing contributed keeps them in this process (:class:`MemoryTaskStore`).
TASK_STORES = define_contribution_point("mcp.tasks.stores")

#: What carries a change of status to the streams of every replica: one
#: :class:`~reactor_mcp_server.bus.Bus`. Nothing contributed reaches the
#: streams of this process (:class:`~reactor_mcp_server.bus.MemoryBus`).
TASK_BUSES = define_contribution_point("mcp.tasks.buses")

#: Who else decides whether a caller holds a task: callables taking the
#: :class:`TaskRecord` and answering whether the caller of this request may
#: see it — a token narrowed to fewer scopes than the task's, a deployment's
#: own rule. Asked after the owner and the tool's scopes, on every ``tasks/*``
#: call and for every notification; a task one of them refuses does not exist
#: for that caller.
TASK_GUARDS = define_contribution_point("mcp.tasks.guards")

#: The limit a caller reached (the Events extension's general-purpose code).
RESOURCE_EXHAUSTED = -32025

#: The statuses from which nothing more happens.
TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})

#: Where a client puts a key that makes a retried ``tools/call`` one task.
IDEMPOTENCY_KEY_META = "io.datalayer/idempotency-key"

#: How a message is tied to a task in specification 2025-11-25.
RELATED_TASK_META = "io.modelcontextprotocol/related-task"

_MODERN = frozenset(MODERN_PROTOCOL_VERSIONS)
_HANDSHAKE = frozenset(HANDSHAKE_PROTOCOL_VERSIONS)

# What a ``subscriptions/listen`` stream that follows tasks sends.
_ACKNOWLEDGED: Method[Any, None] = Method("notifications/subscriptions/acknowledged", dict)
_TASK_NOTIFICATION: Method[Any, None] = Method("notifications/tasks", dict)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# --- The record, and where it is kept ---------------------------------------


@dataclass
class TaskRecord:
    """One task, as a store keeps it. Plain data: a store may write it
    anywhere."""

    task_id: str
    #: Who created it. Nobody else is ever told it exists.
    owner: Principal = field(default_factory=Principal)
    tool: str = ""
    status: str = "working"
    status_message: Optional[str] = None
    created_at: str = field(default_factory=_now)
    last_updated_at: str = field(default_factory=_now)
    #: Milliseconds the task is kept after its work ended; ``None``: no limit.
    ttl_ms: Optional[int] = None
    #: What the call answered, as the wire carries it (a ``CallToolResult``).
    result: Optional[dict[str, Any]] = None
    #: Why it failed: a JSON-RPC error object (``code``, ``message``, ``data``).
    error: Optional[dict[str, Any]] = None
    #: What the task asks while ``input_required``, by key.
    input_requests: dict[str, Any] = field(default_factory=dict)
    #: Who must answer them, when it is not the owner.
    answerer: Optional[Principal] = None
    #: The scopes the tool required at creation; a reader still holds them.
    scopes: tuple[str, ...] = ()
    #: What the client called this call, so a retry is one task.
    idempotency_key: str = ""
    #: A digest of the call the key was used for.
    request_hash: str = ""
    #: What the work produced so far (:meth:`Task.partial`); the result of a
    #: task cancelled before it returned.
    partial: Optional[dict[str, Any]] = None
    #: Monotonic seconds at the end of the work, for expiry.
    finished_at: Optional[float] = None
    #: The record of the server's own this task stands for (:meth:`Task.bind`):
    #: a message, a job, a run. Empty: none.
    external_id: str = ""

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES

    def expired(self, now: Optional[float] = None) -> bool:
        """Past its retention: counted from the end of the work, so a task is
        never dropped while it runs nor in the instant it ends."""
        if self.ttl_ms is None or self.finished_at is None:
            return False
        moment = time.monotonic() if now is None else now
        return (moment - self.finished_at) * 1000 >= self.ttl_ms


class TaskStore(Protocol):
    """Where tasks live between the call that made one and the calls that
    read it. Every method is bounded: by a key, or by a limit."""

    async def create(self, record: TaskRecord) -> TaskRecord:
        """Keep a new task. Raises :class:`TaskLimitReached` when its owner
        may hold no more."""
        ...

    async def get(self, task_id: str) -> Optional[TaskRecord]:
        """The task, or ``None`` for one unknown or expired."""
        ...

    async def update(self, task_id: str, **changes: Any) -> Optional[TaskRecord]:
        """Change a task and answer it. A terminal task keeps its status,
        result and error: the first ending is the ending."""
        ...

    async def list(self, owner: Principal, *, limit: int) -> list[TaskRecord]:
        """The live tasks of one principal, newest first, `limit` at most."""
        ...

    async def find_by_key(self, key: str, owner: Principal) -> Optional[TaskRecord]:
        """The task a call of this principal under this idempotency key made."""
        ...

    async def wait(self, task_id: str, timeout: float) -> Optional[TaskRecord]:
        """The task once it is terminal, or as it is after `timeout` seconds.
        A wait, not a poll: woken by the update that ends the task."""
        ...


class TaskLimitReached(Exception):
    """A principal holds as many running tasks as the store keeps for one."""


class MemoryTaskStore:
    """Tasks in this process.

    Indexed by id and by principal, so no call walks every task: a read is a
    lookup, a list is one principal's own. Expiry is applied when a principal's
    tasks are touched, not on a timer. A principal holds `max_per_owner` at
    most: its ended tasks are dropped oldest first to make room, and when all
    of them are still running the next one is refused.
    """

    def __init__(self, *, max_per_owner: int = 1000) -> None:
        self._tasks: dict[str, TaskRecord] = {}
        self._owned: dict[str, dict[str, None]] = {}
        self._keys: dict[tuple[str, str], str] = {}
        self._ended: dict[str, asyncio.Event] = {}
        self._max = max_per_owner

    def _drop(self, record: TaskRecord) -> None:
        self._tasks.pop(record.task_id, None)
        self._ended.pop(record.task_id, None)
        owned = self._owned.get(record.owner.key)
        if owned is not None:
            owned.pop(record.task_id, None)
            if not owned:
                del self._owned[record.owner.key]
        if record.idempotency_key:
            self._keys.pop((record.owner.key, record.idempotency_key), None)

    def _live(self, task_id: Optional[str]) -> Optional[TaskRecord]:
        record = self._tasks.get(task_id) if task_id else None
        if record is not None and record.expired():
            self._drop(record)
            return None
        return record

    async def create(self, record: TaskRecord) -> TaskRecord:
        owned = self._owned.setdefault(record.owner.key, {})
        if len(owned) >= self._max:
            now = time.monotonic()
            ended = [self._tasks[task_id] for task_id in owned if self._tasks[task_id].is_terminal]
            # The expired first, then the oldest ended: insertion order.
            ended.sort(key=lambda item: not item.expired(now))
            for stale in ended[: len(owned) - self._max + 1]:
                self._drop(stale)
            owned = self._owned.setdefault(record.owner.key, {})
            if len(owned) >= self._max:
                raise TaskLimitReached(
                    f"{self._max} tasks are running for this caller; wait for one to end"
                )
        self._tasks[record.task_id] = record
        owned[record.task_id] = None
        self._ended[record.task_id] = asyncio.Event()
        if record.idempotency_key:
            self._keys[(record.owner.key, record.idempotency_key)] = record.task_id
        return record

    async def get(self, task_id: str) -> Optional[TaskRecord]:
        return self._live(task_id)

    async def update(self, task_id: str, **changes: Any) -> Optional[TaskRecord]:
        record = self._tasks.get(task_id)
        if record is None:
            return None
        if record.is_terminal:
            for name in ("status", "result", "error", "status_message"):
                changes.pop(name, None)
        for name, value in changes.items():
            setattr(record, name, value)
        if changes:
            record.last_updated_at = _now()
        if record.is_terminal and record.finished_at is None:
            record.finished_at = time.monotonic()
            ended = self._ended.get(task_id)
            if ended is not None:
                ended.set()
        return record

    async def list(self, owner: Principal, *, limit: int) -> list[TaskRecord]:
        found: list[TaskRecord] = []
        for task_id in reversed(list(self._owned.get(owner.key, ()))):
            record = self._live(task_id)
            if record is not None:
                found.append(record)
                if len(found) >= limit:
                    break
        return found

    async def find_by_key(self, key: str, owner: Principal) -> Optional[TaskRecord]:
        return self._live(self._keys.get((owner.key, key))) if key else None

    async def wait(self, task_id: str, timeout: float) -> Optional[TaskRecord]:
        record = self._live(task_id)
        ended = self._ended.get(task_id)
        if record is None or record.is_terminal or ended is None:
            return record
        try:
            await asyncio.wait_for(ended.wait(), timeout)
        except asyncio.TimeoutError:
            pass
        return self._live(task_id)


# --- What a tool handler holds ----------------------------------------------


class Task:
    """The task a tool handler is running as (:func:`current_task`).

    A handler returns to complete and raises to fail, as any tool does. This
    is for the rest: say how far it is, ask for input, notice a cancellation.
    """

    def __init__(self, record: TaskRecord, store: TaskStore) -> None:
        self.task_id = record.task_id
        self.owner = record.owner
        self._store = store
        self._cancelled = asyncio.Event()
        self._stops: list[Callable[[], Any]] = []
        self._answers: Optional[asyncio.Future[dict[str, Any]]] = None
        self._outstanding: dict[str, Any] = {}
        self._given: dict[str, Any] = {}
        #: Set by :meth:`complete` and :meth:`fail`: the ending, said early.
        self._ending: Optional[dict[str, Any]] = None
        self._work: Optional[asyncio.Future[Any]] = None
        self._cooperates = False
        #: The record of the server's own this task was bound to.
        self.external_id = record.external_id
        # Specification 2025-11-25: the connection that created the task,
        # what it is still to be told, and the one task that tells it.
        self._session: Any = None
        self._untold: deque[dict[str, Any]] = deque(maxlen=8)
        self._teller: Optional[asyncio.Future[Any]] = None
        self._send_timeout = 30.0

    # -- an external record ---------------------------------------------------

    async def bind(self, external_id: str) -> None:
        """Say which record of the server's own this task stands for — the
        message it delivers, the job it runs — so the two are found from one
        another. Kept on the record (``external_id``), where the server's
        :class:`TaskStore` reads it."""
        self.external_id = external_id
        await self._store.update(self.task_id, external_id=external_id)

    # -- telling the connection that created it (2025-11-25) ------------------

    def _tell(self, task: dict[str, Any]) -> None:
        """Queue one ``notifications/tasks/status``. Never waits: whoever
        changed the status goes on, and one task of its own sends in order."""
        if self._session is None:
            return
        self._untold.append(task)
        if self._teller is None or self._teller.done():
            self._teller = asyncio.ensure_future(self._telling())

    async def _telling(self) -> None:
        while self._untold and self._session is not None:
            task = self._untold.popleft()
            try:
                async with asyncio.timeout(self._send_timeout):
                    await self._session.send_notification(
                        TaskStatusNotification.model_validate(
                            {"method": "notifications/tasks/status", "params": task}
                        )
                    )
            except Exception:  # noqa: BLE001 - a client that is gone is told no more
                logger.debug("Task %s: its creator is told no more", self.task_id, exc_info=True)
                self._session = None
                self._untold.clear()

    # -- cancellation ---------------------------------------------------------

    @property
    def cancelled(self) -> bool:
        """Whether the client asked for the work to stop. A handler that reads
        this is given a moment to end by itself before it is cancelled."""
        self._cooperates = True
        return self._cancelled.is_set()

    async def wait_cancelled(self) -> None:
        """Return when the client asks for the work to stop."""
        self._cooperates = True
        await self._cancelled.wait()

    def on_cancel(self, stop: Callable[[], Any]) -> None:
        """Say how to stop the work itself — interrupt a kernel, abort a job.

        Cancelling the handler only stops the *wait* for the work. `stop`
        (sync or async) is called first when the client cancels, and the
        handler is then given a moment to hand back what the work produced.
        Answering ``False`` says the work could not be stopped.
        """
        self._cooperates = True
        self._stops.append(stop)

    # -- progress -------------------------------------------------------------

    async def status(self, message: str) -> None:
        """Say where the work is (``statusMessage``). Who follows the task is
        told, once for each new message."""
        await self._store.update(self.task_id, status_message=message)

    async def partial(self, result: Any) -> None:
        """Keep what the work produced so far. It becomes the result of a
        task cancelled before its handler returned; a handler that returns
        replaces it with the whole."""
        await self._store.update(self.task_id, partial=_wire(result))

    # -- input ----------------------------------------------------------------

    async def require_input(
        self,
        requests: Mapping[str, Any],
        *,
        who: Optional[Principal] = None,
        message: Optional[str] = None,
    ) -> dict[str, Any]:
        """Ask for input and wait for it: the task is ``input_required``
        until every request is answered (``tasks/update``).

        `requests` are the protocol's input requests by key (an elicitation,
        a sampling request). `who` is the principal that must answer when it
        is not the task's owner — an approval asked of somebody else; it may
        read the task and answer it for as long as the input is required.
        Answers the responses by key.
        """
        if not requests:
            return {}
        self._outstanding = dict(requests)
        self._given = {}
        self._answers = asyncio.get_running_loop().create_future()
        await self._store.update(
            self.task_id,
            status="input_required",
            status_message=message,
            input_requests=dict(requests),
            answerer=who,
        )
        try:
            return await self._answers
        finally:
            self._answers = None
            self._outstanding = {}
            await self._store.update(
                self.task_id, status="working", input_requests={}, answerer=None
            )

    def _answer(self, responses: Mapping[str, Any]) -> None:
        """Take the responses to outstanding requests; unknown keys are
        ignored. The handler goes on once nothing is outstanding."""
        for key, value in responses.items():
            if key in self._outstanding and key not in self._given:
                self._given[key] = value
        if (
            self._answers is not None
            and not self._answers.done()
            and len(self._given) == len(self._outstanding)
        ):
            self._answers.set_result(dict(self._given))

    # -- the ending, said early ----------------------------------------------

    async def complete(self, result: Any) -> None:
        """End the task now with `result`; what the handler does or returns
        after this changes nothing a client reads."""
        self._ending = {"status": "completed", "result": _wire(result)}
        await self._store.update(self.task_id, **self._ending)

    async def fail(self, message: str, *, code: int = INTERNAL_ERROR, data: Any = None) -> None:
        """End the task now as failed, with a JSON-RPC error."""
        error = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        self._ending = {"status": "failed", "error": error, "status_message": message[:200]}
        await self._store.update(self.task_id, **self._ending)


_CURRENT: contextvars.ContextVar[Optional[Task]] = contextvars.ContextVar(
    "reactor_mcp_current_task", default=None
)


def current_task() -> Optional[Task]:
    """The task this tool call is running as, or ``None`` for a plain call."""
    return _CURRENT.get()


def _wire(result: Any) -> Optional[dict[str, Any]]:
    """A handler's result as the wire carries it."""
    if result is None:
        return None
    if isinstance(result, BaseModel):
        return result.model_dump(by_alias=True, mode="json", exclude_none=True)
    if isinstance(result, Mapping):
        return dict(result)
    return {"content": [{"type": "text", "text": str(result)}]}


# --- The protocol ------------------------------------------------------------


class UpdateTaskRequestParams(RequestParams):
    """``tasks/update``: the responses to a task's input requests."""

    task_id: str
    input_responses: dict[str, Any] = {}


def _no_such_task(task_id: str) -> MCPError:
    """The one answer for a task that never existed, one that expired and one
    that is somebody else's."""
    return MCPError(code=INVALID_PARAMS, message=f"No such task: {task_id}")


def _request_hash(name: str, arguments: Any) -> str:
    body = json.dumps(
        {"name": name, "arguments": arguments or {}},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(body.encode()).hexdigest()


@dataclass(frozen=True)
class TaskSettings:
    """How a host's tasks behave."""

    #: Kept this long after the work ended, when the client asks nothing.
    default_ttl_ms: int = 15 * 60 * 1000
    #: The most a client may ask for.
    max_ttl_ms: int = 24 * 60 * 60 * 1000
    #: What a client is told to wait between two ``tasks/get``.
    poll_interval_ms: int = 1000
    #: The longest ``tasks/result`` holds a request; the client asks again.
    result_wait_seconds: float = 120.0
    #: The moment a cancelled handler that cooperates is given to end.
    cancel_grace_seconds: float = 2.0
    #: How many tasks one page of ``tasks/list`` carries.
    list_page: int = 50
    #: Whether a change of status is told (``notifications/tasks`` on a
    #: listen stream, ``notifications/tasks/status`` to a 2025-11-25 creator).
    notifications: bool = True
    #: The tasks one ``subscriptions/listen`` stream follows at most.
    max_listened_tasks: int = 64
    #: The listen streams following tasks one principal holds open at most.
    max_listens_per_principal: int = 16
    #: The longest one write to a client may take; past it the stream ends.
    send_timeout_seconds: float = 30.0
    #: How long a call of an ``optional`` tool may take and still answer
    #: inline, as the plain call, to a client that declared the extension;
    #: still running then, it answers a task. ``0``: a task at once.
    inline_seconds: float = 5.0

    def __post_init__(self) -> None:
        if self.inline_seconds < 0:
            raise ValueError(f"inline_seconds is {self.inline_seconds}: 0 or more")

    def ttl(self, asked: Any) -> int:
        try:
            value = int(asked)
        except (TypeError, ValueError):
            return self.default_ttl_ms
        return min(value, self.max_ttl_ms) if value > 0 else self.default_ttl_ms


class TasksProtocol(ProtocolExtension):
    """The tasks extension on a host: one store, the work in flight, and an
    SDK extension per built server."""

    identifier = TASKS_EXTENSION
    tool_fields = frozenset({"task"})

    def __init__(self, settings: Optional[TaskSettings] = None, bus: Optional[Bus] = None) -> None:
        self.settings = settings or TaskSettings()
        self._memory: Optional[MemoryTaskStore] = None
        #: The handles of the tasks whose work runs in this process.
        self.running: dict[str, Task] = {}
        self._bus: Optional[Bus] = None
        self._leave: Optional[Callable[[], None]] = None
        #: The listen streams of this process, by the task they follow.
        self._followers: dict[str, dict[int, _Following]] = {}
        self._listens: dict[str, int] = {}
        # What was last told of each task still going, its status and its
        # status message, and the tasks whose end was told (the last of
        # them: an end is told once).
        self._last: dict[str, tuple[str, Optional[str]]] = {}
        self._ended: deque[str] = deque()
        self._ended_ids: set[str] = set()
        if bus is not None:
            self._listen_to(bus)

    # -- telling a change of status -------------------------------------------

    @property
    def bus(self) -> Bus:
        """What carries a change of status to the streams: the bus
        contributed, the one given, or this process's own."""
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
        """Leave the bus."""
        if self._leave is not None:
            self._leave()
            self._leave = None

    def told(self, record: TaskRecord) -> None:
        """A task changed status, or the message of its status: tell who
        follows it. Never waits.

        Called by the extension for every change it makes; a server whose
        tasks change elsewhere (a store that reads their state from records
        of its own) calls it with the record as it now is. What is compared
        is the pair, status and status message: a task that stays ``working``
        and says something new is told, the same pair twice is told once,
        and an end is told once whatever it says after.
        """
        if not self.settings.notifications:
            return
        task_id = record.task_id
        if record.is_terminal:
            if task_id in self._ended_ids:
                return
            self._last.pop(task_id, None)
            self._ended.append(task_id)
            self._ended_ids.add(task_id)
            if len(self._ended) > 4096:
                self._ended_ids.discard(self._ended.popleft())
        else:
            state = (record.status, record.status_message)
            if self._last.get(task_id) == state:
                return
            self._last[task_id] = state
        told = replace(record)
        running = self.running.get(task_id)
        if running is not None:
            running._tell(_task_2025(told, self.settings))  # noqa: SLF001
        self.bus.publish(told)

    def _heard(self, message: Any) -> None:
        """What the bus calls: O(streams following that task), nothing waited."""
        if isinstance(message, TaskRecord):
            followers = self._followers.get(message.task_id)
            if followers:
                for following in followers.values():
                    following.offer(message)

    def _follow(self, principal: Principal, task_ids: Sequence[str]) -> "_Following":
        held = self._listens.get(principal.key, 0)
        if held >= self.settings.max_listens_per_principal:
            raise MCPError(
                code=RESOURCE_EXHAUSTED,
                message=f"{held} streams follow tasks for this caller: close one, or ask with tasks/get",
                data={"limit": "subscriptions", "max": self.settings.max_listens_per_principal},
            )
        # The bus is listened to before the first stream is.
        _ = self.bus
        following = _Following(principal, task_ids)
        for task_id in following.ids:
            self._followers.setdefault(task_id, {})[id(following)] = following
        self._listens[principal.key] = held + 1
        return following

    def _unfollow(self, following: "_Following") -> None:
        for task_id in following.registered:
            followers = self._followers.get(task_id)
            if followers is not None:
                followers.pop(id(following), None)
                if not followers:
                    del self._followers[task_id]
        held = self._listens.get(following.principal.key, 0) - 1
        if held > 0:
            self._listens[following.principal.key] = held
        else:
            self._listens.pop(following.principal.key, None)

    # -- what a built server is given -----------------------------------------

    def guards(self, build: ProtocolBuild) -> tuple[Callable[[TaskRecord], bool], ...]:
        """Who else decides whether a caller holds a task (:data:`TASK_GUARDS`)."""
        return tuple(build.values(TASK_GUARDS))

    def store(self, build: ProtocolBuild) -> TaskStore:
        """The store a server's plugin contributed, or this process's own."""
        stores = build.values(TASK_STORES)
        if len(stores) > 1:
            raise ValueError(f"{len(stores)} task stores were contributed: a host keeps one")
        if stores:
            return stores[0]
        if self._memory is None:
            self._memory = MemoryTaskStore()
        return self._memory

    def extension(self, build: ProtocolBuild) -> Extension:
        modes = {spec.name: spec.task for spec in build.tools if spec.task}
        scopes = build.host._scopes(build.tools, build.tenant_id) if modes else {}  # noqa: SLF001
        buses = build.values(TASK_BUSES)
        if len(buses) > 1:
            raise ValueError(f"{len(buses)} task buses were contributed: a host keeps one")
        if buses:
            self._listen_to(buses[0])
        # Refused here, when the server is built, as two stores always were.
        self.store(build)
        return TasksExtension(self, None, modes, scopes, build.tenant_id, build=build)

    def on_server(
        self, server: MCPServer, build: ProtocolBuild, extension: Optional[Extension]
    ) -> None:
        if isinstance(extension, TasksExtension):
            server.middleware.append(extension.middleware)

    def capabilities(self, build: ProtocolBuild) -> Mapping[str, Any]:
        return {"tasks": _TASKS_2025}


#: The capability specification 2025-11-25 names tasks with.
_TASKS_2025: dict[str, Any] = {"list": {}, "cancel": {}, "requests": {"tools": {"call": {}}}}


def _task_2025(record: TaskRecord, settings: TaskSettings) -> dict[str, Any]:
    """A task as specification 2025-11-25 writes it."""
    task: dict[str, Any] = {
        "taskId": record.task_id,
        "status": record.status,
        "createdAt": record.created_at,
        "lastUpdatedAt": record.last_updated_at,
        "ttl": record.ttl_ms,
    }
    if record.status_message:
        task["statusMessage"] = record.status_message
    if not record.is_terminal:
        task["pollInterval"] = settings.poll_interval_ms
    return task


class _Following:
    """One ``subscriptions/listen`` stream that follows tasks. It holds the
    latest state of each task not sent yet, and nothing more."""

    def __init__(self, principal: Principal, task_ids: Sequence[str]) -> None:
        self.principal = principal
        #: What the index of the protocol holds this stream under.
        self.registered = tuple(task_ids)
        #: The tasks its caller may follow: narrowed once they were read.
        self.ids = set(task_ids)
        self.pending: dict[str, TaskRecord] = {}
        self.wake = asyncio.Event()

    def offer(self, record: TaskRecord) -> None:
        if record.task_id in self.ids:
            self.pending[record.task_id] = record
            self.wake.set()


class _Told:
    """The store of an extension, with every change of status, and of the
    message of a status, told."""

    def __init__(self, extension: "TasksExtension") -> None:
        self._extension = extension

    def __getattr__(self, name: str) -> Any:
        return getattr(self._extension.store, name)

    async def update(self, task_id: str, **changes: Any) -> Optional[TaskRecord]:
        record = await self._extension.store.update(task_id, **changes)
        if record is None:
            return None
        # Told when what was asked is what is kept: the first ending is the
        # ending, and a later one changes nothing a client reads. A message
        # asked alone is a change of the status it is said under.
        if "status" in changes:
            kept = changes["status"] == record.status
        else:
            kept = (
                "status_message" in changes
                and changes["status_message"] == record.status_message
            )
        if kept:
            self._extension._protocol.told(record)  # noqa: SLF001
        return record


class _Window:
    """What the handle of a call that may still answer inline has for a
    store: nothing is kept until :meth:`keep`.

    What a handler says of a task not kept yet — a message, a partial
    result, the record it stands for — is held on the record the task would
    be created from. A change of status is what only a task can say (input
    is required, the ending said early): the task is kept first.
    """

    def __init__(self, record: TaskRecord, keep: Callable[[], Awaitable[Any]]) -> None:
        self.record = record
        self._keep = keep
        self._keeping = asyncio.Lock()
        #: Where the task is kept, once it is.
        self._tasks: Optional[_Told] = None
        #: Done when a handler had the task kept: the call answers it.
        self.asked: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    @property
    def kept(self) -> bool:
        return self._tasks is not None

    async def keep(self) -> None:
        """Create the task, once, whoever asks first."""
        async with self._keeping:
            if self._tasks is None:
                self._tasks = await self._keep()

    async def update(self, task_id: str, **changes: Any) -> Optional[TaskRecord]:
        if self._tasks is None:
            if "status" not in changes:
                for name, value in changes.items():
                    setattr(self.record, name, value)
                return self.record
            await self.keep()
            if not self.asked.done():
                self.asked.set_result(None)
        assert self._tasks is not None
        return await self._tasks.update(task_id, **changes)


class TasksExtension(Extension):
    """The SDK extension of one built server: ``tasks/*`` and the interception
    of ``tools/call``. Which tools are tasks and which scopes they require
    were decided when the server was built.

    Its :attr:`store` is the one the host has **now**: a store an extension
    contributes at :data:`TASK_STORES` after this was made is the one tasks
    are kept in, with no step to take. :meth:`bind_store` puts another in its
    place.
    """

    identifier = TASKS_EXTENSION

    def __init__(
        self,
        protocol: TasksProtocol,
        store: Optional[TaskStore],
        modes: Mapping[str, Optional[str]],
        scopes: Mapping[str, tuple[str, ...]],
        tenant_id: Optional[str],
        *,
        build: Optional[ProtocolBuild] = None,
    ) -> None:
        self._protocol = protocol
        self._bound: Optional[TaskStore] = store
        self._build = build
        self._resolved: Optional[TaskStore] = None
        self._guards: tuple[Callable[[TaskRecord], bool], ...] = ()
        self._revision: Any = object()
        self._tasks = _Told(self)
        self._modes = dict(modes)
        self._scopes = dict(scopes)
        self._tenant = tenant_id
        self._settings = protocol.settings
        #: The calls being stopped whose request was over before a task was.
        self._halting: set[asyncio.Future[None]] = set()

    # -- where its tasks are kept ---------------------------------------------

    def _read_host(self) -> None:
        """Read the store and the guards again when the host's registrations
        changed since they were read; nothing is looked up otherwise."""
        if self._build is None:
            return
        revision = self._build.host.revision
        if revision != self._revision:
            self._resolved = self._protocol.store(self._build)
            self._guards = self._protocol.guards(self._build)
            self._revision = revision

    @property
    def store(self) -> TaskStore:
        """Where this server's tasks are kept."""
        if self._bound is not None:
            return self._bound
        self._read_host()
        if self._resolved is None:
            self._resolved = MemoryTaskStore()
        return self._resolved

    def bind_store(self, store: Optional[TaskStore]) -> None:
        """Keep this server's tasks in `store` from now on; ``None`` goes back
        to the host's."""
        self._bound = store

    # What a consumer written against the private name reads and assigns.
    _store = property(lambda self: self.store, lambda self, store: self.bind_store(store))

    def methods(self) -> Sequence[MethodBinding]:
        return (
            MethodBinding("tasks/get", GetTaskRequestParams, self._get),
            MethodBinding("tasks/cancel", CancelTaskRequestParams, self._cancel),
            MethodBinding("tasks/update", UpdateTaskRequestParams, self._update),
            # The two specification 2025-11-25 has and the extension dropped.
            MethodBinding("tasks/result", GetTaskPayloadRequestParams, self._result, _HANDSHAKE),
            MethodBinding("tasks/list", PaginatedRequestParams, self._list, _HANDSHAKE),
        )

    # -- who may see a task ---------------------------------------------------

    def _holds(self, record: TaskRecord) -> bool:
        """Whether the caller of this request holds the task: the scopes its
        tool required, and what each guard of the host says."""
        if record.scopes:
            token = current_access_token()
            if token is None or not set(record.scopes) <= set(token.scopes):
                return False
        self._read_host()
        return all(guard(record) for guard in self._guards)

    async def _visible(self, task_id: str, *, to_answer: bool = False) -> TaskRecord:
        """The task, for its owner — or, while it asks for input, for the
        principal it asks. "No such task" for anybody else."""
        record = await self._tasks.get(task_id)
        if record is not None:
            caller = current_principal(self._tenant)
            if caller == record.owner and self._holds(record):
                return record
            if to_answer and record.status == "input_required" and caller == record.answerer:
                return record
        raise _no_such_task(task_id)

    # -- the shapes -----------------------------------------------------------

    def _task_2025(self, record: TaskRecord) -> dict[str, Any]:
        return _task_2025(record, self._settings)

    def _task(self, record: TaskRecord) -> dict[str, Any]:
        task: dict[str, Any] = {
            "taskId": record.task_id,
            "status": record.status,
            "createdAt": record.created_at,
            "lastUpdatedAt": record.last_updated_at,
            "ttlMs": record.ttl_ms,
        }
        if record.status_message:
            task["statusMessage"] = record.status_message
        if not record.is_terminal:
            task["pollIntervalMs"] = self._settings.poll_interval_ms
        return task

    def _detailed(self, record: TaskRecord) -> dict[str, Any]:
        task = self._task(record)
        if record.status == "input_required":
            task["inputRequests"] = record.input_requests
        elif record.status == "failed":
            task["error"] = record.error or {"code": INTERNAL_ERROR, "message": "the task failed"}
        elif record.result is not None:
            # Completed — or cancelled after it produced something.
            task["result"] = record.result
        elif record.status == "completed":
            task["result"] = {}
        return task

    # -- tasks/* --------------------------------------------------------------

    async def _get(self, ctx: Any, params: Any) -> dict[str, Any]:
        record = await self._visible(params.task_id, to_answer=True)
        if ctx.protocol_version in _MODERN:
            return {"resultType": "complete", **self._detailed(record)}
        return self._task_2025(record)

    async def _update(self, ctx: Any, params: Any) -> dict[str, Any]:
        record = await self._visible(params.task_id, to_answer=True)
        running = self._protocol.running.get(record.task_id)
        if running is not None and record.status == "input_required":
            running._answer(params.input_responses)  # noqa: SLF001
        # Acknowledged whatever it carried: responses to requests no longer
        # outstanding are ignored, as the extension says.
        return {}

    async def _cancel(self, ctx: Any, params: Any) -> dict[str, Any]:
        record = await self._visible(params.task_id)
        if not record.is_terminal:
            record = await self._stop(record)
        if ctx.protocol_version in _MODERN:
            return {}
        return self._task_2025(record)

    async def _stop(self, record: TaskRecord) -> TaskRecord:
        """Stop the work, then the wait for it; the task ends as the work
        ended — ``cancelled``, or what it had time to become."""
        running = self._protocol.running.get(record.task_id)
        if running is None or running._work is None:  # noqa: SLF001
            # Its work is not in this process: the record is all there is.
            return await self._tasks.update(
                record.task_id, status="cancelled", status_message="cancelled by the client"
            ) or record
        await self._halt(running, running._work)  # noqa: SLF001
        return await self._tasks.get(record.task_id) or record

    async def _halt(self, running: Task, work: "asyncio.Future[Any]") -> None:
        """Stop what `running` does, as its handler said how, then `work`,
        the wait for it."""
        running._cancelled.set()  # noqa: SLF001
        stopped = True
        for stop in running._stops:  # noqa: SLF001
            try:
                outcome = stop()
                if hasattr(outcome, "__await__"):
                    outcome = await outcome
                stopped = stopped and outcome is not False
            except Exception:  # noqa: BLE001 - the cancellation goes on
                stopped = False
                logger.exception("Task %s could not be stopped", running.task_id)
        if running._cooperates and stopped:  # noqa: SLF001
            # The moment a handler needs to hand back what the work produced.
            await asyncio.wait([work], timeout=self._settings.cancel_grace_seconds)
        if not work.done():
            work.cancel()
            await asyncio.wait([work], timeout=self._settings.cancel_grace_seconds)

    async def _result(self, ctx: Any, params: Any) -> dict[str, Any]:
        record = await self._visible(params.task_id)
        if not record.is_terminal:
            waited = await self._tasks.wait(record.task_id, self._settings.result_wait_seconds)
            if waited is None:
                raise _no_such_task(params.task_id)
            record = waited
        if not record.is_terminal:
            raise MCPError(
                code=INVALID_PARAMS,
                message=f"Task {record.task_id} is {record.status}: ask again",
            )
        related = {RELATED_TASK_META: {"taskId": record.task_id}}
        if record.result is not None:
            return {**record.result, "_meta": {**(record.result.get("_meta") or {}), **related}}
        if record.status == "failed":
            error = record.error or {"code": INTERNAL_ERROR, "message": "the task failed"}
            raise MCPError(
                code=error.get("code", INTERNAL_ERROR),
                message=error.get("message", "the task failed"),
                data=error.get("data"),
            )
        if record.status == "cancelled":
            raise MCPError(code=INVALID_PARAMS, message=f"Task {record.task_id} was cancelled")
        return {"content": [], "_meta": related}

    async def _list(self, ctx: Any, params: Any) -> dict[str, Any]:
        page = self._settings.list_page
        cursor = getattr(params, "cursor", None)
        try:
            start = int(cursor) if cursor else 0
        except ValueError:
            start = -1
        if start < 0:
            raise MCPError(code=INVALID_PARAMS, message=f"Not a cursor of this server: {cursor!r}")
        records = await self._tasks.list(current_principal(self._tenant), limit=start + page + 1)
        answer: dict[str, Any] = {
            "tasks": [
                self._task_2025(record)
                for record in records[start : start + page]
                if self._holds(record)
            ]
        }
        if len(records) > start + page:
            answer["nextCursor"] = str(start + page)
        return answer

    # -- creating one ---------------------------------------------------------

    async def intercept_tool_call(self, params: Any, ctx: Any, call_next: Any) -> Any:
        """The extension's shape: the client declared it, the server decides.

        A connection of an earlier revision is never answered here — its
        ``task`` object was read above the handler, by :meth:`handshake_era`.
        """
        mode = self._modes.get(params.name)
        if mode is None or ctx.protocol_version not in _MODERN or _CURRENT.get() is not None:
            return await call_next(ctx)
        if not client_supports(ctx, TASKS_EXTENSION):
            if mode == "required":
                require_client_extension(ctx, TASKS_EXTENSION)
            return await call_next(ctx)

        async def work() -> Any:
            return _wire(await call_next(ctx))

        meta = params.meta
        bound = self._settings.inline_seconds
        keyed = isinstance(meta, Mapping) and bool(meta.get(IDEMPOTENCY_KEY_META))
        if mode == "required" or bound <= 0 or keyed:
            # A task at once: the tool is only ever one, the server has no
            # window, or the record is what makes a retry the same call.
            record = await self._create(params.name, params.arguments, meta, None, work)
            return {"resultType": "task", **self._task(record)}
        return await self._windowed(params, ctx, call_next)

    async def _windowed(self, params: Any, ctx: Any, call_next: Any) -> Any:
        """Start the call and answer what it returns when it ends within the
        bound; a task otherwise, whose work is the call already running."""
        record = self._record(params.name, _request_hash(params.name, params.arguments), "", None)
        handle: Optional[Task] = None

        async def call() -> Any:
            _CURRENT.set(handle)
            return await call_next(ctx)

        async def adopted() -> Any:
            # Cancelling the task cancels the call it waits for.
            return await job

        async def keep() -> _Told:
            assert handle is not None
            await self._keep(record, adopted, handle=handle)
            return self._tasks

        window = _Window(record, keep)
        handle = Task(record, window)
        job = asyncio.ensure_future(call())
        try:
            await asyncio.wait(
                {job, window.asked},
                timeout=self._settings.inline_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if job.done() and not window.kept:
                # The plain call: its result, or what it raised.
                return job.result()
            await window.keep()
        except BaseException:
            # The request was cancelled, or the task could not be kept:
            # nobody would ever read what the call answers. Stopped as a
            # task is, and not waited for: this request is over.
            if not window.kept and not job.done():
                halting = asyncio.ensure_future(self._halt(handle, job))
                self._halting.add(halting)
                halting.add_done_callback(self._halting.discard)
            raise
        finally:
            window.asked.cancel()
        kept = await self._tasks.get(record.task_id)
        return {"resultType": "task", **self._task(kept or record)}

    async def middleware(self, ctx: Any, call_next: Any) -> Any:
        """What the extension does above the handlers, where the SDK's
        interception cannot answer.

        Specification 2025-11-25: the ``task`` object of a ``tools/call`` and
        ``execution`` in ``tools/list``. (The ``tasks`` capability of
        ``initialize`` is the host's to add, from
        :meth:`TasksProtocol.capabilities`.) Revision 2026-07-28: a
        ``subscriptions/listen`` that names tasks to follow.

        The host appends it to every server it builds; a server made by hand
        appends it itself (``server.middleware.append(extension.middleware)``).
        """
        method = ctx.method
        if method == "subscriptions/listen":
            asked = (ctx.params or {}).get("notifications")
            task_ids = asked.get("taskIds") if isinstance(asked, Mapping) else None
            if (
                task_ids is None
                or not self._settings.notifications
                or ctx.protocol_version not in _MODERN
            ):
                return await call_next(ctx)
            return await self._listen(ctx, task_ids)
        if method == "tools/call" and ctx.protocol_version in _HANDSHAKE and ctx.request_id is not None:
            params = ctx.params or {}
            name = params.get("name")
            mode = self._modes.get(name)
            asked = params.get("task")
            if asked is None:
                if mode == "required":
                    raise MCPError(
                        code=METHOD_NOT_FOUND, message=f"Tool {name} is called as a task"
                    )
                return await call_next(ctx)
            if mode is None:
                raise MCPError(code=METHOD_NOT_FOUND, message=f"Tool {name} takes no task")

            async def work() -> Any:
                return await call_next(ctx)

            ttl = asked.get("ttl") if isinstance(asked, Mapping) else None
            record = await self._create(
                name, params.get("arguments"), params.get("_meta"), ttl, work, session=ctx.session
            )
            return {"task": self._task_2025(record)}
        result = await call_next(ctx)
        if not isinstance(result, dict):
            return result
        if method == "tools/list" and ctx.protocol_version in _HANDSHAKE and self._modes:
            for listed in result.get("tools") or ():
                mode = self._modes.get(listed.get("name"))
                if mode:
                    listed["execution"] = {"taskSupport": mode}
        return result

    #: The name this had when 2025-11-25 was all it served.
    handshake_era = middleware

    async def _listen(self, ctx: Any, asked: Any) -> dict[str, Any]:
        """A ``subscriptions/listen`` stream that follows tasks: acknowledged
        with the tasks the caller holds, then ``notifications/tasks`` — the
        whole task, as ``tasks/get`` answers it — for the state each is in
        and for every change of status, until all of them ended.

        The other notifications a filter may name are not honoured on this
        stream, and the acknowledgement says so by leaving them out: a client
        follows them on a stream of their own.
        """
        require_client_extension(ctx, TASKS_EXTENSION)
        subscription_id = ctx.request_id
        if subscription_id is None:
            raise MCPError(code=INVALID_REQUEST, message="subscriptions/listen requires a request id")
        if not isinstance(asked, list) or not all(isinstance(item, str) for item in asked):
            raise MCPError(code=INVALID_PARAMS, message="taskIds is a list of task ids")
        settings = self._settings
        protocol = self._protocol
        caller = current_principal(self._tenant)
        token = current_access_token()
        expires_at = getattr(token, "expires_at", None)
        deadline = (
            time.monotonic() + (expires_at - time.time()) if expires_at is not None else None
        )
        meta = {SUBSCRIPTION_ID_META_KEY: subscription_id}
        send = ctx.session.notify

        async def tell(method: Method[Any, None], body: dict[str, Any]) -> None:
            async with asyncio.timeout(settings.send_timeout_seconds):
                await send(method, {**body, "_meta": meta})

        task_ids = list(dict.fromkeys(asked))[: settings.max_listened_tasks]
        # Followed before the tasks are read: a change meanwhile is held.
        following = protocol._follow(caller, task_ids)  # noqa: SLF001
        try:
            records = await asyncio.gather(*(self._tasks.get(task_id) for task_id in task_ids))
            held = [
                record
                for record in records
                if record is not None and caller == record.owner and self._holds(record)
            ]
            # A task that is not the caller's is left out, as one that never was.
            following.ids = {record.task_id for record in held}
            await tell(_ACKNOWLEDGED, {"notifications": {"taskIds": [r.task_id for r in held]}})
            sent: dict[str, tuple[str, Optional[str], str]] = {}
            going = set(following.ids)

            async def say(record: TaskRecord) -> None:
                # The record a change left meanwhile may be the one read:
                # the same state is sent once, a new message of it is sent.
                state = (record.status, record.status_message, record.last_updated_at)
                if sent.get(record.task_id) != state and self._holds(record):
                    sent[record.task_id] = state
                    await tell(_TASK_NOTIFICATION, self._detailed(record))
                if record.is_terminal:
                    going.discard(record.task_id)

            for record in held:
                await say(record)
            while going:
                if following.pending:
                    _, record = following.pending.popitem()
                    await say(record)
                    continue
                wait = None
                if deadline is not None:
                    wait = deadline - time.monotonic()
                    if wait <= 0:
                        break
                following.wake.clear()
                try:
                    async with asyncio.timeout(wait):
                        await following.wake.wait()
                except TimeoutError:
                    break
        except TimeoutError:
            logger.info("A stream following tasks was ended: its client reads too slowly")
        finally:
            protocol._unfollow(following)  # noqa: SLF001
        return {"resultType": "complete", "_meta": meta}

    async def _create(
        self,
        name: str,
        arguments: Any,
        meta: Any,
        ttl: Any,
        work: Callable[[], Awaitable[Any]],
        *,
        session: Any = None,
    ) -> TaskRecord:
        owner = current_principal(self._tenant)
        key = str((meta or {}).get(IDEMPOTENCY_KEY_META) or "") if isinstance(meta, Mapping) else ""
        digest = _request_hash(name, arguments)
        if key:
            existing = await self._tasks.find_by_key(key, owner)
            if existing is not None:
                if existing.request_hash != digest:
                    raise MCPError(
                        code=INVALID_PARAMS,
                        message=(
                            f"The idempotency key {key!r} was used for another call "
                            f"({existing.tool}): use a new key, or repeat that call"
                        ),
                    )
                return existing
        return await self._keep(self._record(name, digest, key, ttl), work, session=session)

    def _record(self, name: str, digest: str, key: str, ttl: Any) -> TaskRecord:
        """The record of a new task of the caller of this request."""
        return TaskRecord(
            task_id=f"tsk_{uuid.uuid4().hex}",
            owner=current_principal(self._tenant),
            tool=name,
            ttl_ms=self._settings.ttl(ttl),
            scopes=self._scopes.get(name, ()),
            idempotency_key=key,
            request_hash=digest,
        )

    async def _keep(
        self,
        record: TaskRecord,
        work: Callable[[], Awaitable[Any]],
        *,
        session: Any = None,
        handle: Optional[Task] = None,
    ) -> TaskRecord:
        """Keep `record` and run `work` as its task. `handle` is the one a
        call already running holds (:meth:`_windowed`)."""
        try:
            # Kept before it is answered: a task a client holds exists.
            await self._tasks.create(record)
        except TaskLimitReached as error:
            raise MCPError(code=INVALID_PARAMS, message=str(error)) from None
        if handle is None:
            handle = Task(record, self._tasks)
        if self._settings.notifications:
            # Specification 2025-11-25: the connection that asked is told.
            handle._session = session  # noqa: SLF001
            handle._send_timeout = self._settings.send_timeout_seconds  # noqa: SLF001
        self._protocol.running[record.task_id] = handle
        handle._work = asyncio.ensure_future(self._run(handle, work))  # noqa: SLF001
        return replace(record)

    async def _run(self, handle: Task, work: Callable[[], Awaitable[Any]]) -> None:
        """The work, and every way it can end recorded. Nothing but a
        cancellation leaves here: this runs detached."""
        task_id = handle.task_id
        _CURRENT.set(handle)
        try:
            result = await work()
        except asyncio.CancelledError:
            record = await self._tasks.get(task_id)
            changes: dict[str, Any] = {"status": "cancelled"}
            if record is not None and record.partial is not None:
                changes["result"] = record.partial
            await self._tasks.update(
                task_id, status_message="cancelled by the client", **changes
            )
            raise
        except MCPError as error:
            failure: dict[str, Any] = {"code": error.error.code, "message": error.error.message}
            if error.error.data is not None:
                failure["data"] = error.error.data
            await self._tasks.update(
                task_id, status="failed", error=failure, status_message=error.error.message[:200]
            )
        except Exception as error:  # noqa: BLE001 - every failure is a failed task
            logger.exception("Task %s failed", task_id)
            await self._tasks.update(
                task_id,
                status="failed",
                error={"code": INTERNAL_ERROR, "message": f"{type(error).__name__}: {error}"},
                status_message=str(error)[:200],
            )
        else:
            if handle._ending is None:  # noqa: SLF001
                await self._tasks.update(task_id, status="completed", result=_wire(result) or {})
        finally:
            self._protocol.running.pop(task_id, None)


# --- The reactor extension ---------------------------------------------------


#: The name the extension had before it was public.
_Tasks = TasksExtension

#: The tasks protocol of this process's host, for :func:`told`.
_ACTIVE: Optional[TasksProtocol] = None


def told(record: TaskRecord) -> None:
    """Tell who follows a task that it changed status, on this process's
    host (:meth:`TasksProtocol.told`): for a server whose tasks change
    outside the extension — a store that reads their state from records of
    its own. Never waits.

    :raises RuntimeError: when the host did not load the tasks extension.
    """
    if _ACTIVE is None:
        raise RuntimeError(
            "No host of this process loaded the tasks extension "
            "(reactor_mcp_server.extensions.tasks)"
        )
    _ACTIVE.told(record)


class TasksPlugin(McpExtension):
    """The plugin that makes a host speak tasks."""

    def __init__(self, settings: Optional[TaskSettings] = None, bus: Optional[Bus] = None) -> None:
        self.protocol = TasksProtocol(settings, bus)
        global _ACTIVE
        _ACTIVE = self.protocol

    def on_stop(self) -> None:
        global _ACTIVE
        self.protocol.close()
        if _ACTIVE is self.protocol:
            _ACTIVE = None

    def manifest(self) -> PluginManifest:
        from reactor_mcp_server import __version__  # noqa: PLC0415

        return PluginManifest(
            name="mcp-tasks",
            version=__version__,
            display_name="MCP Tasks",
            description="Tool calls that outlive their request (io.modelcontextprotocol/tasks)",
            activation_events=[on_protocol()],
            contribution_points=[TASK_STORES.id, TASK_BUSES.id, TASK_GUARDS.id],
        )

    def toolsets(self) -> Sequence[Any]:
        return ()

    def protocol_extensions(self) -> Sequence[Any]:
        return (self.protocol,)


def extension(
    settings: Optional[TaskSettings] = None, bus: Optional[Bus] = None
) -> ReactorExtension:
    """The Tasks extension, for ``McpHost.add`` and the entry point
    ``reactor.mcp.extensions``. `bus` is what carries a change of status to
    the streams when no plugin contributes one."""
    plugin = TasksPlugin(settings, bus)
    return ReactorExtension(
        manifest=ExtensionManifest(
            name="mcp-tasks",
            display_name="MCP Tasks",
            description="Tool calls that outlive their request",
        ),
        plugins=[(plugin.manifest(), plugin)],
    )
