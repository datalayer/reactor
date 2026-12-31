# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""Tasks told: a change of status sent to who follows the task, in both
shapes, and what the first servers built on the extension asked of it.

The extension (revision 2026-07-28): the creator follows its tasks on a
``subscriptions/listen`` stream and is sent ``notifications/tasks``.
Specification 2025-11-25: the connection that created a task is sent
``notifications/tasks/status``. ``tasks/get`` and ``tasks/result`` answer as
they did.

Launch the tests:
```
$ pytest tests/test_tasks_notifications.py -v
```
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, MISSING_REQUIRED_CLIENT_CAPABILITY
from mcp_protocol_helpers import LEGACY, MODERN, Caller, Hearing, connected, settle, text_of
from reactor import PluginManifest

import reactor_mcp_server
from reactor_mcp_server import (
    McpExtension,
    MemoryBus,
    OnInitialize,
    Principal,
    build_host,
    current_access_token,
    tool,
)
from reactor_mcp_server.extensions import tasks
from reactor_mcp_server.extensions.tasks import (
    RESOURCE_EXHAUSTED,
    TASK_BUSES,
    TASK_GUARDS,
    TASK_STORES,
    TASKS_EXTENSION,
    MemoryTaskStore,
    TaskRecord,
    TasksExtension,
    TaskSettings,
    TasksProtocol,
    current_task,
)

ACKNOWLEDGED = "notifications/subscriptions/acknowledged"
TOLD = "notifications/tasks"
STATUS = "notifications/tasks/status"
SUBSCRIPTION = "io.modelcontextprotocol/subscriptionId"


class Work(McpExtension):
    """Tools that take their time, and a gate to let them end."""

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.bound: list[str] = []
        #: What ``waits`` says next; an empty message lets it end.
        self.says: asyncio.Queue[str] = asyncio.Queue()

    def manifest(self) -> PluginManifest:
        return PluginManifest(name="work", version="1.0.0")

    @tool(task="optional")
    async def crunch(self, n: int = 1) -> str:
        """Crunch, as a task for a client that speaks tasks."""
        await self.gate.wait()
        return f"crunched {n}"

    @tool(task="optional")
    async def breaks(self) -> str:
        """Fails, once let go."""
        task = current_task()
        await self.gate.wait()
        if task is not None:
            await task.fail("out of memory")
        return "failed"

    @tool(task="optional")
    async def approve(self) -> str:
        """Asks before it goes on."""
        task = current_task()
        assert task is not None
        answers = await task.require_input(
            {"ok": {"method": "elicitation/create", "params": {"message": "Go on?"}}},
            message="waiting for an answer",
        )
        await self.gate.wait()
        return f"answered {answers['ok']['action']}"

    @tool(task="optional")
    async def waits(self) -> str:
        """Stays working, and says what it waits for."""
        task = current_task()
        assert task is not None
        while message := await self.says.get():
            await task.status(message)
        return "went on"

    @tool(task="optional")
    async def deliver(self, message: str) -> str:
        """A task that stands for a record of the server's own."""
        task = current_task()
        assert task is not None
        await task.bind(f"msg_{message}")
        self.bound.append(task.external_id)
        return "delivered"


class Hears(Hearing):
    """What a client that follows tasks is sent, whichever way it comes: the
    acknowledgement is the core protocol's, the rest is the extension's."""

    def __init__(self) -> None:
        super().__init__(TASKS_EXTENSION, [TOLD, STATUS])

    async def message_handler(self, message: Any) -> None:
        if getattr(message, "method", "") == ACKNOWLEDGED:
            self.heard.put_nowait(
                (message.method, message.params.model_dump(by_alias=True, exclude_none=True))
            )


def made(
    settings: TaskSettings | None = None, *more: Any, **options: Any
) -> tuple[Any, Work, TasksProtocol]:
    work = Work()
    # No inline window: a call of an optional tool is a task at once, to follow.
    settings = replace(settings or TaskSettings(cancel_grace_seconds=0.2), inline_seconds=0)
    extension = tasks.extension(settings, **options)
    protocol = extension.plugins[0][1].protocol
    return build_host([work, *more, extension]).build().server, work, protocol


@pytest.fixture
def caller(monkeypatch: pytest.MonkeyPatch) -> Caller:
    who = Caller(monkeypatch)
    who.is_("ada")
    return who


async def refused(session: Any, method: str, params: dict[str, Any]) -> MCPError:
    with pytest.raises(MCPError) as error:
        await session.request(method, params)
    return error.value


async def acknowledged(hearing: Hears) -> list[str]:
    method, params = await hearing.next()
    assert method == ACKNOWLEDGED, (method, params)
    return params["notifications"].get("taskIds")


async def told(hearing: Hears, method: str = TOLD) -> dict[str, Any]:
    heard, params = await hearing.next()
    assert heard == method, (heard, params)
    return params


class TestTheExtension:
    """Revision 2026-07-28: a ``subscriptions/listen`` stream that names tasks."""

    async def test_the_creator_is_told_of_each_change_of_status(self, caller: Caller) -> None:
        server, work, protocol = made()
        hearing = Hears()
        async with connected(
            server, MODERN, hearing=[hearing], message_handler=hearing.message_handler
        ) as session:
            task = await session.call("approve")
            stream = session.open(
                "subscriptions/listen", {"notifications": {"taskIds": [task["taskId"]]}}
            )
            # Acknowledged first, with the tasks it follows.
            assert await acknowledged(hearing) == [task["taskId"]]
            # Then the state it is in now: nothing between the call's answer
            # and the listen is missed.
            now = await told(hearing)
            assert now["status"] == "input_required"
            assert now["inputRequests"]["ok"]["method"] == "elicitation/create"
            assert now["statusMessage"] == "waiting for an answer"
            subscription = now["_meta"][SUBSCRIPTION]

            await session.request(
                "tasks/update",
                {"taskId": task["taskId"], "inputResponses": {"ok": {"action": "accept"}}},
            )
            working = await told(hearing)
            assert working["status"] == "working" and "inputRequests" not in working
            assert working["pollIntervalMs"] > 0

            work.gate.set()
            done = await told(hearing)
            got = await session.request("tasks/get", {"taskId": task["taskId"]})
            # The whole task, as tasks/get answers it, and the stream's id.
            assert done == {
                key: value for key, value in got.items() if key != "resultType"
            } | {"_meta": {SUBSCRIPTION: subscription}}
            assert done["status"] == "completed"
            assert text_of(done["result"]) == "answered accept"

            # Every task it followed ended: the stream is closed, gracefully.
            result = await asyncio.wait_for(stream, 5)
            assert result["resultType"] == "complete"
            assert result["_meta"][SUBSCRIPTION] == subscription
        assert protocol._followers == {} and protocol._listens == {}  # noqa: SLF001
        assert hearing.nothing()

    async def test_a_failure_and_a_cancellation_are_told(self, caller: Caller) -> None:
        server, work, _ = made()
        hearing = Hears()
        async with connected(
            server, MODERN, hearing=[hearing], message_handler=hearing.message_handler
        ) as session:
            failing = await session.call("breaks")
            stopped = await session.call("crunch")
            stream = session.open(
                "subscriptions/listen",
                {"notifications": {"taskIds": [failing["taskId"], stopped["taskId"]]}},
            )
            assert await acknowledged(hearing) == [failing["taskId"], stopped["taskId"]]
            assert {(await told(hearing))["status"], (await told(hearing))["status"]} == {"working"}

            await session.request("tasks/cancel", {"taskId": stopped["taskId"]})
            cancelled = await told(hearing)
            assert (cancelled["taskId"], cancelled["status"]) == (stopped["taskId"], "cancelled")

            work.gate.set()
            failed = await told(hearing)
            assert (failed["taskId"], failed["status"]) == (failing["taskId"], "failed")
            assert failed["error"]["message"] == "out of memory"
            await asyncio.wait_for(stream, 5)
        assert hearing.nothing()

    async def test_a_task_already_ended_is_told_once_and_the_stream_closes(
        self, caller: Caller
    ) -> None:
        server, work, _ = made()
        work.gate.set()
        hearing = Hears()
        async with connected(
            server, MODERN, hearing=[hearing], message_handler=hearing.message_handler
        ) as session:
            task = await session.call("crunch", {"n": 3})
            await settle()
            result = await asyncio.wait_for(
                session.request("subscriptions/listen", {"notifications": {"taskIds": [task["taskId"]]}}),
                5,
            )
            assert await acknowledged(hearing) == [task["taskId"]]
            assert text_of((await told(hearing))["result"]) == "crunched 3"
        assert result["resultType"] == "complete" and hearing.nothing()

    async def test_nobody_else_follows_a_task(self, caller: Caller) -> None:
        server, work, protocol = made()
        hearing = Hears()
        async with connected(
            server, MODERN, hearing=[hearing], message_handler=hearing.message_handler
        ) as session:
            task = await session.call("crunch")
            caller.is_("grace")
            result = await asyncio.wait_for(
                session.request(
                    "subscriptions/listen",
                    {"notifications": {"taskIds": [task["taskId"], "tsk_never_was"]}},
                ),
                5,
            )
            # Left out, as a task that never was: and with nothing to follow
            # the stream is closed at once.
            assert await acknowledged(hearing) == []
            assert result["resultType"] == "complete"
            work.gate.set()
            await settle()
        assert hearing.nothing() and protocol._followers == {}  # noqa: SLF001

    async def test_a_client_that_did_not_declare_tasks_is_refused(self, caller: Caller) -> None:
        server, _, _ = made()
        async with connected(server, MODERN) as session:
            error = await refused(
                session, "subscriptions/listen", {"notifications": {"taskIds": ["tsk_1"]}}
            )
        async with connected(server, MODERN, [TASKS_EXTENSION]) as session:
            malformed = await refused(
                session, "subscriptions/listen", {"notifications": {"taskIds": "tsk_1"}}
            )
        assert error.error.code == MISSING_REQUIRED_CLIENT_CAPABILITY
        assert malformed.error.code == INVALID_PARAMS

    async def test_a_listen_that_names_no_task_is_the_core_protocols(self, caller: Caller) -> None:
        server, _, protocol = made()
        hearing = Hears()
        async with connected(
            server, MODERN, hearing=[hearing], message_handler=hearing.message_handler
        ) as session:
            stream = session.open("subscriptions/listen", {"notifications": {"toolsListChanged": True}})
            method, params = await hearing.next()
            stream.cancel()
        assert method == ACKNOWLEDGED
        assert params["notifications"] == {"toolsListChanged": True}
        assert protocol._listens == {}  # noqa: SLF001

    async def test_a_principal_holds_a_bounded_number_of_streams(self, caller: Caller) -> None:
        server, _, protocol = made(TaskSettings(max_listens_per_principal=1, max_listened_tasks=2))
        hearing = Hears()
        async with connected(
            server, MODERN, hearing=[hearing], message_handler=hearing.message_handler
        ) as session:
            made_tasks = [(await session.call("crunch"))["taskId"] for _ in range(3)]
            stream = session.open("subscriptions/listen", {"notifications": {"taskIds": made_tasks}})
            # The first two: a stream follows a bounded number of tasks.
            assert await acknowledged(hearing) == made_tasks[:2]
            error = await refused(
                session, "subscriptions/listen", {"notifications": {"taskIds": made_tasks[2:]}}
            )
            assert error.error.code == RESOURCE_EXHAUSTED
            assert error.error.data == {"limit": "subscriptions", "max": 1}
            stream.cancel()
            await settle()
            assert protocol._followers == {} and protocol._listens == {}  # noqa: SLF001

    async def test_a_host_may_tell_nothing(self, caller: Caller) -> None:
        server, work, _ = made(TaskSettings(notifications=False))
        hearing = Hears()
        async with connected(
            server, MODERN, hearing=[hearing], message_handler=hearing.message_handler
        ) as session:
            task = await session.call("crunch")
            stream = session.open(
                "subscriptions/listen", {"notifications": {"taskIds": [task["taskId"]]}}
            )
            # The core protocol's answer: the tasks are not in what it honours.
            assert await acknowledged(hearing) is None
            work.gate.set()
            await settle()
            stream.cancel()
        assert hearing.nothing()


    async def test_each_message_of_a_status_that_stays_is_told_once(self, caller: Caller) -> None:
        server, work, protocol = made()
        hearing = Hears()
        async with connected(
            server, MODERN, hearing=[hearing], message_handler=hearing.message_handler
        ) as session:
            task = await session.call("waits")
            task_id = task["taskId"]
            stream = session.open("subscriptions/listen", {"notifications": {"taskIds": [task_id]}})
            assert await acknowledged(hearing) == [task_id]
            now = await told(hearing)
            assert now["status"] == "working" and "statusMessage" not in now
            for message in ("waits for Ann", "it goes on", "waits for Bob"):
                work.says.put_nowait(message)
                said = await told(hearing)
                assert (said["status"], said["statusMessage"]) == ("working", message)
                # As tasks/get answers it, at every step.
                got = await session.request("tasks/get", {"taskId": task_id})
                assert said == {
                    key: value for key, value in got.items() if key != "resultType"
                } | {"_meta": said["_meta"]}
                # The same message again is nothing new.
                work.says.put_nowait(message)
                await settle()
                assert hearing.nothing()
            work.says.put_nowait("")
            done = await told(hearing)
            assert (done["status"], text_of(done["result"])) == ("completed", "went on")
            await asyncio.wait_for(stream, 5)
        assert hearing.nothing()
        assert protocol._last == {}  # noqa: SLF001

    async def test_a_late_listener_is_sent_the_message_as_it_is_once(self, caller: Caller) -> None:
        server, work, _ = made()
        first, late = Hears(), Hears()
        async with (
            connected(
                server, MODERN, hearing=[first], message_handler=first.message_handler
            ) as session,
            connected(
                server, MODERN, hearing=[late], message_handler=late.message_handler
            ) as again,
        ):
            task = await session.call("waits")
            listen = {"notifications": {"taskIds": [task["taskId"]]}}
            stream = session.open("subscriptions/listen", listen)
            assert await acknowledged(first) == [task["taskId"]]
            assert "statusMessage" not in await told(first)
            work.says.put_nowait("waits for Ann")
            assert (await told(first))["statusMessage"] == "waits for Ann"
            work.says.put_nowait("waits for Bob")
            assert (await told(first))["statusMessage"] == "waits for Bob"

            # A stream opened after, as one opened again after a reconnection:
            # the state as it is, once, and not what was said before.
            later = again.open("subscriptions/listen", listen)
            assert await acknowledged(late) == [task["taskId"]]
            now = await told(late)
            assert (now["status"], now["statusMessage"]) == ("working", "waits for Bob")
            await settle()
            assert late.nothing() and first.nothing()

            work.says.put_nowait("it goes on")
            assert (await told(first))["statusMessage"] == "it goes on"
            assert (await told(late))["statusMessage"] == "it goes on"
            work.says.put_nowait("")
            assert (await told(first))["status"] == "completed"
            assert (await told(late))["status"] == "completed"
            await asyncio.wait_for(asyncio.gather(stream, later), 5)
        assert first.nothing() and late.nothing()


class TestSpecification2025:
    """The connection that created a task is sent ``notifications/tasks/status``."""

    async def test_each_message_of_a_status_that_stays_is_told_once(self, caller: Caller) -> None:
        server, work, _ = made()
        hearing = Hears()
        async with connected(server, LEGACY, hearing=[hearing]) as session:
            created = await session.call("waits", task={})
            task_id = created["task"]["taskId"]
            for message in ("waits for Ann", "it goes on", "waits for Bob"):
                work.says.put_nowait(message)
                said = await told(hearing, STATUS)
                assert (said["taskId"], said["status"]) == (task_id, "working")
                assert said["statusMessage"] == message
                got = await session.request("tasks/get", {"taskId": task_id})
                assert got["statusMessage"] == message
                work.says.put_nowait(message)
                await settle()
                assert hearing.nothing()
            work.says.put_nowait("")
            assert (await told(hearing, STATUS))["status"] == "completed"
            await settle()
        assert hearing.nothing()

    async def test_the_creator_is_told_and_polling_answers_the_same(self, caller: Caller) -> None:
        server, work, _ = made()
        hearing, other = Hears(), Hears()
        async with (
            connected(server, LEGACY, hearing=[hearing]) as session,
            connected(server, LEGACY, hearing=[other]) as elsewhere,
        ):
            created = await session.call("approve", task={"ttl": 60_000})
            task_id = created["task"]["taskId"]
            asking = await told(hearing, STATUS)
            assert asking["taskId"] == task_id and asking["status"] == "input_required"
            assert asking["ttl"] == 60_000 and asking["pollInterval"] > 0
            # The task's id is in the params: no related-task metadata.
            assert "_meta" not in asking or not asking["_meta"]

            await session.request(
                "tasks/update",
                {"taskId": task_id, "inputResponses": {"ok": {"action": "accept"}}},
            )
            assert (await told(hearing, STATUS))["status"] == "working"
            work.gate.set()
            done = await told(hearing, STATUS)
            got = await session.request("tasks/get", {"taskId": task_id})
            result = await session.request("tasks/result", {"taskId": task_id})
            # Another connection of the same caller reads it, and was told nothing.
            assert (await elsewhere.request("tasks/get", {"taskId": task_id}))["status"] == "completed"
        assert done["status"] == "completed" and "pollInterval" not in done
        assert {key: done[key] for key in got} == got
        assert text_of(result) == "answered accept"
        assert hearing.nothing() and other.nothing()

    async def test_a_cancellation_is_told(self, caller: Caller) -> None:
        server, _, _ = made()
        hearing = Hears()
        async with connected(server, LEGACY, hearing=[hearing]) as session:
            created = await session.call("crunch", task={})
            await session.request("tasks/cancel", {"taskId": created["task"]["taskId"]})
            assert (await told(hearing, STATUS))["status"] == "cancelled"
            await settle()
        assert hearing.nothing()

    async def test_a_plain_call_tells_nothing(self, caller: Caller) -> None:
        server, work, _ = made()
        work.gate.set()
        hearing = Hears()
        async with connected(server, LEGACY, hearing=[hearing]) as session:
            assert text_of(await session.call("crunch")) == "crunched 1"
            await settle()
        assert hearing.nothing()


class TestTelling:
    async def test_the_same_status_is_told_once(self) -> None:
        heard: list[Any] = []
        bus = MemoryBus()
        bus.subscribe(heard.append)
        protocol = TasksProtocol(bus=bus)
        record = TaskRecord(task_id="tsk_1")
        protocol.told(record)
        protocol.told(record)
        record.status = "input_required"
        protocol.told(record)
        record.status = "completed"
        protocol.told(record)
        protocol.told(record)
        assert [item.status for item in heard] == ["working", "input_required", "completed"]
        # What is told is the record as it was: a later change is not in it.
        assert heard[0] is not record
        assert protocol._last == {}  # noqa: SLF001

    async def test_a_new_message_of_the_same_status_is_told(self) -> None:
        heard: list[Any] = []
        bus = MemoryBus()
        bus.subscribe(heard.append)
        protocol = TasksProtocol(bus=bus)
        record = TaskRecord(task_id="tsk_1")
        for message in (None, "waits for Ann", "waits for Ann", "it goes on", "waits for Bob"):
            record.status_message = message
            protocol.told(record)
        # The same pair twice is told once.
        protocol.told(record)
        assert [(item.status, item.status_message) for item in heard] == [
            ("working", None),
            ("working", "waits for Ann"),
            ("working", "it goes on"),
            ("working", "waits for Bob"),
        ]
        # A message said before is new again after another.
        record.status_message = "waits for Ann"
        protocol.told(record)
        assert heard[-1].status_message == "waits for Ann" and len(heard) == 5
        assert protocol._last == {"tsk_1": ("working", "waits for Ann")}  # noqa: SLF001

    async def test_an_end_is_told_once_whatever_it_says_after(self) -> None:
        heard: list[Any] = []
        bus = MemoryBus()
        bus.subscribe(heard.append)
        protocol = TasksProtocol(bus=bus)
        record = TaskRecord(task_id="tsk_1", status_message="waits for Ann")
        protocol.told(record)
        record.status, record.status_message = "failed", "out of memory"
        protocol.told(record)
        protocol.told(record)
        record.status_message = "said again, otherwise"
        protocol.told(record)
        assert [(item.status, item.status_message) for item in heard] == [
            ("working", "waits for Ann"),
            ("failed", "out of memory"),
        ]
        assert protocol._last == {}  # noqa: SLF001

    async def test_nothing_is_told_when_notifications_are_off(self) -> None:
        heard: list[Any] = []
        bus = MemoryBus()
        bus.subscribe(heard.append)
        protocol = TasksProtocol(TaskSettings(notifications=False), bus=bus)
        record = TaskRecord(task_id="tsk_1", status_message="waits for Ann")
        protocol.told(record)
        record.status_message = "waits for Bob"
        protocol.told(record)
        assert heard == [] and protocol._last == {}  # noqa: SLF001

    async def test_a_server_tells_of_a_change_made_elsewhere(self) -> None:
        heard: list[Any] = []
        bus = MemoryBus()
        bus.subscribe(heard.append)
        extension = tasks.extension(bus=bus)
        plugin = extension.plugins[0][1]
        tasks.told(TaskRecord(task_id="tsk_1", status="completed"))
        assert [(item.task_id, item.status) for item in heard] == [("tsk_1", "completed")]
        plugin.on_stop()
        with pytest.raises(RuntimeError, match="tasks extension"):
            tasks.told(TaskRecord(task_id="tsk_2"))

    async def test_a_change_on_one_replica_reaches_a_stream_on_the_other(
        self, caller: Caller
    ) -> None:
        store, bus = MemoryTaskStore(), MemoryBus()

        class Shared(McpExtension):
            def manifest(self) -> PluginManifest:
                return PluginManifest(name="shared", version="1.0.0")

            def contributions(self):
                return ((TASK_STORES, store), (TASK_BUSES, bus))

        _, _, working = made(None, Shared())
        other, _, listening = made(None, Shared())
        assert working.bus is bus and listening.bus is bus
        # A task whose work runs on the first replica, kept where both read.
        record = await store.create(TaskRecord(task_id="tsk_shared", owner=Principal("ada", "tests")))
        hearing = Hears()
        async with connected(
            other, MODERN, hearing=[hearing], message_handler=hearing.message_handler
        ) as session:
            stream = session.open("subscriptions/listen", {"notifications": {"taskIds": ["tsk_shared"]}})
            assert await acknowledged(hearing) == ["tsk_shared"]
            assert (await told(hearing))["status"] == "working"
            done = await store.update("tsk_shared", status="completed", result={"content": []})
            working.told(done)
            assert (await told(hearing))["status"] == "completed"
            await asyncio.wait_for(stream, 5)
        assert record.task_id == "tsk_shared"


class TestWhatAServerAsked:
    async def test_the_store_is_read_from_the_extension_and_bound_late(self) -> None:
        extension = tasks.extension()
        protocol = extension.plugins[0][1].protocol
        host = build_host([Work(), extension])
        built = host.build()
        [served] = [item for item in built.extensions if isinstance(item, TasksExtension)]
        first = served.store
        assert isinstance(first, MemoryTaskStore) and served.store is first

        # A store contributed after the server was built is the one in use.
        late = MemoryTaskStore()

        class Late(McpExtension):
            def manifest(self) -> PluginManifest:
                return PluginManifest(name="late", version="1.0.0")

            def contributions(self):
                return ((TASK_STORES, late),)

        host.add(Late())
        assert served.store is late and protocol.store(served._build) is late  # noqa: SLF001

        # Bound by hand, and given back to the host.
        mine = MemoryTaskStore()
        served.bind_store(mine)
        assert served.store is mine
        served.bind_store(None)
        assert served.store is late
        # The private name, as the first server written against it uses it.
        served._store = mine  # noqa: SLF001
        assert served._store is mine and served.store is mine  # noqa: SLF001

    async def test_a_guard_decides_whether_a_caller_holds_a_task(self, caller: Caller) -> None:
        def narrowed(record: TaskRecord) -> bool:
            """A token narrowed to reading holds no task of a tool that writes."""
            token = current_access_token()
            return token is None or "read-only" not in token.scopes or record.tool != "crunch"

        class Guarded(McpExtension):
            def manifest(self) -> PluginManifest:
                return PluginManifest(name="guarded", version="1.0.0")

            def contributions(self):
                return ((TASK_GUARDS, narrowed),)

        server, work, _ = made(TaskSettings(list_page=2, cancel_grace_seconds=0.2), Guarded())
        hearing = Hears()
        async with connected(server, LEGACY) as session:
            kept = [(await session.call("crunch", task={}))["task"]["taskId"] for _ in range(2)]
            other = (await session.call("breaks", task={}))["task"]["taskId"]
            caller.is_("ada", "read-only")
            for method in ("tasks/get", "tasks/result", "tasks/cancel"):
                error = await refused(session, method, {"taskId": kept[0]})
                assert error.error.code == INVALID_PARAMS and "No such task" in error.error.message
            assert (await session.request("tasks/get", {"taskId": other}))["status"] == "working"
            # The pages are the ones of the whole list: what the guard refuses
            # is left out of its page, and the cursor still leads to the rest.
            first = await session.request("tasks/list")
            second = await session.request("tasks/list", {"cursor": first["nextCursor"]})
            assert [item["taskId"] for item in first["tasks"]] == [other]
            assert second["tasks"] == [] and "nextCursor" not in second
            caller.is_("ada")
            assert len((await session.request("tasks/list"))["tasks"]) == 2
        async with connected(
            server, MODERN, hearing=[hearing], message_handler=hearing.message_handler
        ) as session:
            caller.is_("ada", "read-only")
            await asyncio.wait_for(
                session.request("subscriptions/listen", {"notifications": {"taskIds": kept}}), 5
            )
            assert await acknowledged(hearing) == []
        work.gate.set()
        await settle()

    async def test_a_task_is_bound_to_a_record_of_the_servers_own(self, caller: Caller) -> None:
        server, work, _ = made()
        async with connected(server, MODERN, [TASKS_EXTENSION]) as session:
            task = await session.call("deliver", {"message": "42"})
            await settle()
            got = await session.request("tasks/get", {"taskId": task["taskId"]})
        assert got["status"] == "completed"
        assert work.bound == ["msg_42"]

    async def test_the_binding_is_on_the_record_its_store_keeps(self, caller: Caller) -> None:
        store = MemoryTaskStore()

        class Kept(McpExtension):
            def manifest(self) -> PluginManifest:
                return PluginManifest(name="kept", version="1.0.0")

            def contributions(self):
                return ((TASK_STORES, store),)

        server, _, _ = made(None, Kept())
        async with connected(server, MODERN, [TASKS_EXTENSION]) as session:
            task = await session.call("deliver", {"message": "7"})
            await settle()
        assert (await store.get(task["taskId"])).external_id == "msg_7"

    def test_what_initialize_adds_has_a_public_name(self) -> None:
        assert reactor_mcp_server.OnInitialize is OnInitialize
        assert reactor_mcp_server.server._OnInitialize is OnInitialize  # noqa: SLF001
        assert tasks._Tasks is TasksExtension  # noqa: SLF001

    def test_it_is_an_extension_of_one_plugin_with_its_points(self) -> None:
        [(manifest, _plugin)] = tasks.extension().plugins
        assert manifest.contribution_points == [TASK_STORES.id, TASK_BUSES.id, TASK_GUARDS.id]
