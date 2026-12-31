# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""Tasks: a call whose answer outlives its request, in both shapes.

The extension (revision 2026-07-28: the client declares it, the server
decides) and specification 2025-11-25 (the client asks with a ``task``
object). A client that declared nothing gets the plain call; a task belongs
to whoever created it, and nobody else is told it exists.

Launch the tests:
```
$ pytest tests/test_tasks_extension.py -v
```
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS, METHOD_NOT_FOUND, MISSING_REQUIRED_CLIENT_CAPABILITY
from mcp_protocol_helpers import (
    LEGACY,
    MODERN,
    Caller,
    connected,
    envelope,
    text_of,
    verifier,
)
from reactor import PluginManifest
from starlette.testclient import TestClient

from reactor_mcp_server import (
    McpExtension,
    OAuthExtension,
    Principal,
    ProtectedResource,
    Toolset,
    build_host,
    create_mcp_app,
    tool,
)
from reactor_mcp_server.extensions import tasks
from reactor_mcp_server.extensions.tasks import (
    IDEMPOTENCY_KEY_META,
    TASK_STORES,
    TASKS_EXTENSION,
    MemoryTaskStore,
    TaskLimitReached,
    TaskRecord,
    TaskSettings,
    current_task,
)

DECLARES = [TASKS_EXTENSION]
#: No inline window: every call of an optional tool is a task at once.
AT_ONCE = TaskSettings(inline_seconds=0)
RESOURCE = ProtectedResource(
    resource="https://mcp.example.com/mcp",
    authorization_servers=("https://auth.example.com",),
    scopes_supported=("work:run",),
)


class Work(McpExtension):
    """Tools that take their time, and a gate to let them end."""

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.stopped: list[str] = []
        self.calls = 0

    def manifest(self) -> PluginManifest:
        return PluginManifest(name="work", version="1.0.0")

    def toolsets(self):
        return (Toolset(name="work", scopes=("work:run",)),)

    @tool()
    async def quick(self) -> str:
        """An ordinary tool."""
        return "quick"

    @tool(task="optional")
    async def crunch(self, n: int = 1) -> str:
        """Crunch, as a task for a client that speaks tasks."""
        self.calls += 1
        await self.gate.wait()
        return f"crunched {n}"

    @tool(task="required")
    async def train(self) -> str:
        """Only ever a task."""
        return "trained"

    @tool(task="optional")
    async def breaks(self) -> str:
        """Fails."""
        raise RuntimeError("out of memory")

    @tool(task="optional")
    async def approve(self) -> str:
        """Asks its sponsor before it goes on."""
        task = current_task()
        if task is None:
            return "approved without asking"
        answers = await task.require_input(
            {"ok": {"method": "elicitation/create", "params": {"message": "Go on?"}}},
            who=Principal(subject="grace", client_id="tests"),
            message="waiting for the sponsor",
        )
        return f"answered {answers['ok']['action']}"

    @tool(task="optional")
    async def cell(self) -> str:
        """Prints, and can be interrupted."""
        task = current_task()
        assert task is not None
        await task.status("printing")
        await task.partial({"content": [{"type": "text", "text": "line 1"}]})
        task.on_cancel(lambda: self.stopped.append(task.task_id))
        await self.gate.wait()
        return "all lines"

    @tool(task="optional")
    async def wait(self) -> str:
        """Waits, and says when it was cancelled."""
        task = current_task()
        if task is not None:
            task.on_cancel(lambda: self.stopped.append("wait"))
        self.started.set()
        try:
            await self.gate.wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        return "waited"

    @tool(task="optional")
    async def early(self) -> str:
        """Says its ending before it returns."""
        task = current_task()
        assert task is not None
        await task.complete({"content": [{"type": "text", "text": "said early"}]})
        return "ignored"


@pytest.fixture
def caller(monkeypatch: pytest.MonkeyPatch) -> Caller:
    who = Caller(monkeypatch)
    who.is_("ada", "work:run")
    return who


@pytest.fixture
def work() -> Work:
    return Work()


@pytest.fixture
def server(work: Work) -> Any:
    # No inline window: every call of an optional tool is a task at once.
    settings = TaskSettings(
        result_wait_seconds=0.2, cancel_grace_seconds=0.2, list_page=2, inline_seconds=0
    )
    return build_host([work, tasks.extension(settings)]).build().server


def windowed(work: Work, seconds: float, **more: Any) -> tuple[Any, MemoryTaskStore]:
    """A server whose optional tools answer inline within `seconds`, and
    where its tasks are kept."""
    store = MemoryTaskStore(**more)

    class Kept(McpExtension):
        def manifest(self) -> PluginManifest:
            return PluginManifest(name="kept", version="1.0.0")

        def toolsets(self):
            return ()

        def contributions(self):
            return [(TASK_STORES, store)]

    settings = TaskSettings(cancel_grace_seconds=0.2, inline_seconds=seconds)
    return build_host([work, Kept(), tasks.extension(settings)]).build().server, store


async def ended(session: Any, task_id: str) -> dict[str, Any]:
    """`tasks/get` once the task is no longer running."""
    for _ in range(200):
        got = await session.request("tasks/get", {"taskId": task_id})
        if got["status"] not in ("working", "input_required"):
            return got
        await asyncio.sleep(0.005)
    raise AssertionError(f"{task_id} never ended: {got}")


async def refused(session: Any, method: str, params: dict[str, Any]) -> MCPError:
    with pytest.raises(MCPError) as error:
        await session.request(method, params)
    return error.value


class TestTheExtension:
    """Revision 2026-07-28: declared by the client, decided by the server."""

    async def test_a_call_answers_a_task_and_get_carries_the_result(
        self, server: Any, work: Work, caller: Caller
    ) -> None:
        async with connected(server, MODERN, DECLARES) as session:
            created = await session.call("crunch", {"n": 3})
            assert created["resultType"] == "task"
            assert created["status"] == "working"
            assert created["taskId"].startswith("tsk_")
            assert created["ttlMs"] == 15 * 60 * 1000
            assert created["pollIntervalMs"] == 1000
            assert "task" not in created and "content" not in created

            working = await session.request("tasks/get", {"taskId": created["taskId"]})
            assert working["status"] == "working" and "result" not in working

            work.gate.set()
            done = await ended(session, created["taskId"])
            assert done["resultType"] == "complete"
            assert done["status"] == "completed"
            assert text_of(done["result"]) == "crunched 3"
            assert "pollIntervalMs" not in done

    async def test_a_failure_is_a_failed_task_with_its_error(
        self, server: Any, caller: Caller
    ) -> None:
        async with connected(server, MODERN, DECLARES) as session:
            created = await session.call("breaks")
            done = await ended(session, created["taskId"])
        # A tool that raises answers `isError`: what the call would have
        # answered is what the task carries.
        assert done["status"] == "completed"
        assert done["result"]["isError"] is True
        assert "breaks" in text_of(done["result"])

    async def test_input_is_asked_of_who_must_answer_and_answered(
        self, server: Any, caller: Caller
    ) -> None:
        async with connected(server, MODERN, DECLARES) as session:
            created = await session.call("approve")
            task_id = created["taskId"]
            for _ in range(200):
                asking = await session.request("tasks/get", {"taskId": task_id})
                if asking["status"] == "input_required":
                    break
                await asyncio.sleep(0.005)
            assert asking["statusMessage"] == "waiting for the sponsor"
            assert asking["inputRequests"]["ok"]["method"] == "elicitation/create"

            # Somebody the task asks nothing of is told it does not exist.
            caller.is_("mallory", "work:run")
            assert (await refused(session, "tasks/get", {"taskId": task_id})).code == INVALID_PARAMS
            assert (
                await refused(
                    session, "tasks/update", {"taskId": task_id, "inputResponses": {"ok": {}}}
                )
            ).code == INVALID_PARAMS

            # The sponsor reads what is asked and answers it; a key nobody
            # asked is ignored.
            caller.is_("grace")
            assert (await session.request("tasks/get", {"taskId": task_id}))["inputRequests"]
            acknowledged = await session.request(
                "tasks/update",
                {
                    "taskId": task_id,
                    "inputResponses": {"ok": {"action": "accept"}, "other": {"action": "decline"}},
                },
            )
            assert set(acknowledged) <= {"resultType", "_meta"}

            caller.is_("ada", "work:run")
            done = await ended(session, task_id)
            assert text_of(done["result"]) == "answered accept"
            # Once answered, the sponsor is told nothing more.
            caller.is_("grace")
            assert (await refused(session, "tasks/get", {"taskId": task_id})).code == INVALID_PARAMS

    async def test_cancel_is_acknowledged_and_stops_the_work(
        self, server: Any, work: Work, caller: Caller
    ) -> None:
        async with connected(server, MODERN, DECLARES) as session:
            created = await session.call("cell")
            task_id = created["taskId"]
            for _ in range(200):
                if (await session.request("tasks/get", {"taskId": task_id})).get("statusMessage"):
                    break
                await asyncio.sleep(0.005)
            acknowledged = await session.request("tasks/cancel", {"taskId": task_id})
            assert set(acknowledged) <= {"resultType", "_meta"}
            done = await session.request("tasks/get", {"taskId": task_id})
        assert work.stopped == [task_id]
        assert done["status"] == "cancelled"
        # What it printed before it was stopped is what the task carries.
        assert text_of(done["result"]) == "line 1"

    async def test_an_ending_said_early_stands(self, server: Any, caller: Caller) -> None:
        async with connected(server, MODERN, DECLARES) as session:
            created = await session.call("early")
            done = await ended(session, created["taskId"])
        assert text_of(done["result"]) == "said early"

    async def test_the_2025_methods_are_not_served_to_it(self, server: Any, caller: Caller) -> None:
        async with connected(server, MODERN, DECLARES) as session:
            assert (await refused(session, "tasks/list", {})).code == METHOD_NOT_FOUND
            assert (await refused(session, "tasks/result", {"taskId": "x"})).code == METHOD_NOT_FOUND


class TestAShortCallAnswersInline:
    """The server decides call by call: a call of an optional tool that ends
    within the bound is the plain call, and no task was ever made."""

    async def test_a_quick_call_is_the_plain_result_and_no_task_is_kept(
        self, work: Work, caller: Caller
    ) -> None:
        server, store = windowed(work, 5)
        work.gate.set()
        async with connected(server, MODERN, DECLARES) as session:
            answered = await session.call("crunch", {"n": 2})
        assert answered["resultType"] == "complete"
        assert text_of(answered) == "crunched 2"
        assert "taskId" not in answered
        assert work.calls == 1
        assert store._tasks == {}  # noqa: SLF001
        assert await store.list(Principal(subject="ada", client_id="tests"), limit=10) == []

    async def test_a_quick_call_that_fails_is_the_plain_failure(
        self, work: Work, caller: Caller
    ) -> None:
        server, store = windowed(work, 5)
        async with connected(server, MODERN, DECLARES) as session:
            answered = await session.call("breaks")
        assert answered["resultType"] == "complete"
        assert answered["isError"] is True and "taskId" not in answered
        assert store._tasks == {}  # noqa: SLF001

    async def test_what_a_quick_handler_says_of_its_task_makes_none(
        self, work: Work, caller: Caller
    ) -> None:
        # `cell` says a message and a partial result, and how to stop it.
        server, store = windowed(work, 5)
        work.gate.set()
        async with connected(server, MODERN, DECLARES) as session:
            answered = await session.call("cell")
        assert text_of(answered) == "all lines"
        assert store._tasks == {} and work.stopped == []  # noqa: SLF001

    async def test_a_slow_call_becomes_a_task_of_the_one_execution(
        self, work: Work, caller: Caller
    ) -> None:
        server, store = windowed(work, 0.05)
        async with connected(server, MODERN, DECLARES) as session:
            created = await session.call("crunch", {"n": 3})
            assert created["resultType"] == "task"
            assert created["status"] == "working" and "content" not in created
            assert list(store._tasks) == [created["taskId"]]  # noqa: SLF001
            work.gate.set()
            done = await ended(session, created["taskId"])
        assert done["status"] == "completed"
        assert text_of(done["result"]) == "crunched 3"
        # The call that was waited for is the task's: it ran once.
        assert work.calls == 1

    async def test_what_was_said_in_the_window_is_the_tasks(
        self, work: Work, caller: Caller
    ) -> None:
        server, _ = windowed(work, 0.05)
        async with connected(server, MODERN, DECLARES) as session:
            created = await session.call("cell")
            task_id = created["taskId"]
            assert created["statusMessage"] == "printing"
            await session.request("tasks/cancel", {"taskId": task_id})
            done = await session.request("tasks/get", {"taskId": task_id})
        # Stopped as a task is, and what it printed in the window is kept.
        assert work.stopped == [task_id]
        assert done["status"] == "cancelled"
        assert text_of(done["result"]) == "line 1"

    async def test_a_tool_that_is_only_a_task_is_one_at_once(
        self, work: Work, caller: Caller
    ) -> None:
        server, store = windowed(work, 5)
        async with connected(server, MODERN, DECLARES) as session:
            created = await session.call("train")
            assert created["resultType"] == "task"
            assert list(store._tasks) == [created["taskId"]]  # noqa: SLF001
            done = await ended(session, created["taskId"])
        assert text_of(done["result"]) == "trained"

    async def test_a_handler_that_asks_for_input_is_a_task_at_once(
        self, work: Work, caller: Caller
    ) -> None:
        server, _ = windowed(work, 5)
        async with connected(server, MODERN, DECLARES) as session:
            created = await asyncio.wait_for(session.call("approve"), 2)
            assert created["resultType"] == "task"
            assert created["status"] == "input_required"
            caller.is_("grace")
            await session.request(
                "tasks/update",
                {"taskId": created["taskId"], "inputResponses": {"ok": {"action": "accept"}}},
            )
            caller.is_("ada", "work:run")
            done = await ended(session, created["taskId"])
        assert text_of(done["result"]) == "answered accept"

    async def test_an_ending_said_early_is_a_task(self, work: Work, caller: Caller) -> None:
        server, _ = windowed(work, 5)
        async with connected(server, MODERN, DECLARES) as session:
            created = await session.call("early")
            assert created["resultType"] == "task"
            done = await ended(session, created["taskId"])
        assert text_of(done["result"]) == "said early"

    async def test_a_call_with_an_idempotency_key_is_a_task_at_once(
        self, work: Work, caller: Caller
    ) -> None:
        server, _ = windowed(work, 5)
        meta = {"_meta": {IDEMPOTENCY_KEY_META: "k1"}}
        async with connected(server, MODERN, DECLARES) as session:
            first = await asyncio.wait_for(session.call("crunch", {"n": 1}, **meta), 2)
            again = await session.call("crunch", {"n": 1}, **meta)
        assert first["resultType"] == "task" and again["taskId"] == first["taskId"]
        assert work.calls == 1

    async def test_a_call_cancelled_in_the_window_stops_and_leaves_no_task(
        self, work: Work, caller: Caller
    ) -> None:
        server, store = windowed(work, 5)
        async with connected(server, MODERN, DECLARES) as session:
            asking = session.open("tools/call", {"name": "wait", "arguments": {}})
            await asyncio.wait_for(work.started.wait(), 2)
            asking.cancel()
            await asyncio.wait_for(work.cancelled.wait(), 2)
        # Stopped as its handler said how, and no task was ever made.
        assert work.stopped == ["wait"]
        assert store._tasks == {}  # noqa: SLF001

    async def test_a_task_that_cannot_be_kept_stops_the_call(
        self, work: Work, caller: Caller
    ) -> None:
        server, store = windowed(work, 0.05, max_per_owner=1)
        async with connected(server, MODERN, DECLARES) as session:
            first = await session.call("crunch")
            assert first["resultType"] == "task"
            error = await refused(session, "tools/call", {"name": "wait", "arguments": {}})
            assert error.code == INVALID_PARAMS and "tasks are running" in error.message
            await asyncio.wait_for(work.cancelled.wait(), 2)
        assert work.stopped == ["wait"]
        assert list(store._tasks) == [first["taskId"]]  # noqa: SLF001

    def test_the_bound_is_never_negative(self) -> None:
        with pytest.raises(ValueError, match="inline_seconds"):
            TaskSettings(inline_seconds=-1)


class TestAClientThatDeclaredNothing:
    async def test_gets_the_plain_call(self, server: Any, work: Work, caller: Caller) -> None:
        work.gate.set()
        async with connected(server, MODERN) as session:
            answered = await session.call("crunch", {"n": 2})
            assert answered["resultType"] == "complete"
            assert text_of(answered) == "crunched 2"
            assert text_of(await session.call("approve")) == "approved without asking"
            assert text_of(await session.call("quick")) == "quick"

    async def test_is_refused_a_tool_that_is_only_a_task(self, server: Any, caller: Caller) -> None:
        async with connected(server, MODERN) as session:
            error = await refused(session, "tools/call", {"name": "train"})
        assert error.code == MISSING_REQUIRED_CLIENT_CAPABILITY
        assert TASKS_EXTENSION in error.data["requiredCapabilities"]["extensions"]

    async def test_a_2025_client_that_sends_no_task_gets_the_plain_call(
        self, server: Any, work: Work, caller: Caller
    ) -> None:
        work.gate.set()
        async with connected(server, LEGACY) as session:
            answered = await session.call("crunch")
            assert text_of(answered) == "crunched 1"
            assert "task" not in answered
            assert (await refused(session, "tools/call", {"name": "train"})).code == METHOD_NOT_FOUND

    async def test_an_ordinary_tool_is_never_a_task(self, server: Any, caller: Caller) -> None:
        async with connected(server, MODERN, DECLARES) as session:
            assert text_of(await session.call("quick")) == "quick"
        async with connected(server, LEGACY) as session:
            error = await refused(
                session, "tools/call", {"name": "quick", "task": {"ttl": 1000}}
            )
            assert error.code == METHOD_NOT_FOUND


class TestSpecification20251125:
    """The client asks, with a `task` object."""

    async def test_the_tools_say_which_take_a_task(self, server: Any, caller: Caller) -> None:
        async with connected(server, LEGACY) as session:
            listed = {item["name"]: item for item in (await session.request("tools/list"))["tools"]}
            capabilities = session.client.server_capabilities
        assert listed["crunch"]["execution"] == {"taskSupport": "optional"}
        assert listed["train"]["execution"] == {"taskSupport": "required"}
        assert "execution" not in listed["quick"]
        assert capabilities.tasks is not None and capabilities.tasks.requests.tools.call is not None
        assert capabilities.extensions == {TASKS_EXTENSION: {}}

    async def test_a_task_is_created_polled_and_its_result_waited_for(
        self, server: Any, work: Work, caller: Caller
    ) -> None:
        async with connected(server, LEGACY) as session:
            created = await session.call("crunch", {"n": 5}, task={"ttl": 60_000})
            task = created["task"]
            assert task["status"] == "working"
            assert task["ttl"] == 60_000 and task["pollInterval"] == 1000
            assert "resultType" not in created

            got = await session.request("tasks/get", {"taskId": task["taskId"]})
            assert got["status"] == "working" and "ttlMs" not in got

            # `tasks/result` waits for the end: nothing polls.
            waiting = asyncio.ensure_future(
                session.request("tasks/result", {"taskId": task["taskId"]})
            )
            await asyncio.sleep(0.02)
            assert not waiting.done()
            work.gate.set()
            result = await waiting
            assert text_of(result) == "crunched 5"
            assert result["_meta"]["io.modelcontextprotocol/related-task"] == {
                "taskId": task["taskId"]
            }
            assert (await session.request("tasks/get", {"taskId": task["taskId"]}))[
                "status"
            ] == "completed"

    async def test_a_wait_is_bounded(self, server: Any, caller: Caller) -> None:
        async with connected(server, LEGACY) as session:
            created = await session.call("crunch", task={})
            error = await refused(session, "tasks/result", {"taskId": created["task"]["taskId"]})
        assert error.code == INVALID_PARAMS and "ask again" in error.message

    async def test_the_tasks_of_a_caller_are_listed_in_pages(
        self, server: Any, work: Work, caller: Caller
    ) -> None:
        async with connected(server, LEGACY) as session:
            made = [(await session.call("crunch", task={}))["task"]["taskId"] for _ in range(3)]
            first = await session.request("tasks/list")
            assert [item["taskId"] for item in first["tasks"]] == made[:0:-1]
            second = await session.request("tasks/list", {"cursor": first["nextCursor"]})
            assert [item["taskId"] for item in second["tasks"]] == made[:1]
            assert "nextCursor" not in second
            assert (await refused(session, "tasks/list", {"cursor": "elsewhere"})).code == INVALID_PARAMS

    async def test_cancel_answers_the_task(self, server: Any, caller: Caller) -> None:
        async with connected(server, LEGACY) as session:
            created = await session.call("crunch", task={})
            cancelled = await session.request("tasks/cancel", {"taskId": created["task"]["taskId"]})
            assert cancelled["status"] == "cancelled"
            error = await refused(session, "tasks/result", {"taskId": created["task"]["taskId"]})
            assert "was cancelled" in error.message

    async def test_a_failed_call_is_what_the_result_answers(self, server: Any, caller: Caller) -> None:
        async with connected(server, LEGACY) as session:
            created = await session.call("breaks", task={})
            result = await session.request("tasks/result", {"taskId": created["task"]["taskId"]})
        assert result["isError"] is True and "breaks" in text_of(result)


class TestATaskBelongsToWhoeverCreatedIt:
    @pytest.mark.parametrize("mode", [MODERN, LEGACY])
    async def test_another_principal_is_told_there_is_no_such_task(
        self, server: Any, work: Work, caller: Caller, mode: str
    ) -> None:
        async with connected(server, mode, DECLARES) as session:
            created = await session.call("crunch", task={} if mode == LEGACY else None)
            task_id = (created.get("task") or created)["taskId"]
            unknown = await refused(session, "tasks/get", {"taskId": "tsk_nothing"})

            for subject, client, scopes in (
                ("mallory", "tests", ("work:run",)),  # another subject
                ("ada", "another-client", ("work:run",)),  # the same person, another client
                ("ada", "tests", ()),  # the owner, without the scope the tool required
            ):
                caller.is_(subject, *scopes, client=client)
                methods = ["tasks/get", "tasks/cancel", "tasks/update"]
                if mode == LEGACY:
                    methods.append("tasks/result")
                for method in methods:
                    error = await refused(session, method, {"taskId": task_id})
                    assert (error.code, error.message.replace(task_id, "")) == (
                        unknown.code,
                        unknown.message.replace("tsk_nothing", ""),
                    )
                if mode == LEGACY:
                    assert (await session.request("tasks/list"))["tasks"] == []
            caller.is_nobody()
            assert (await refused(session, "tasks/get", {"taskId": task_id})).code == INVALID_PARAMS

            # Its owner still reads it, and nobody cancelled it.
            caller.is_("ada", "work:run")
            assert (await session.request("tasks/get", {"taskId": task_id}))["status"] == "working"

    async def test_a_task_is_found_from_another_connection(
        self, server: Any, work: Work, caller: Caller
    ) -> None:
        async with connected(server, MODERN, DECLARES) as session:
            created = await session.call("crunch")
        work.gate.set()
        async with connected(server, MODERN, DECLARES) as later:
            done = await ended(later, created["taskId"])
        assert text_of(done["result"]) == "crunched 1"

    async def test_another_tenant_is_another_principal(self, work: Work, caller: Caller) -> None:
        host = build_host([work, tasks.extension(AT_ONCE)])
        async with connected(host.build(tenant_id="acme").server, MODERN, DECLARES) as session:
            created = await session.call("crunch")
        async with connected(host.build(tenant_id="globex").server, MODERN, DECLARES) as other:
            assert (
                await refused(other, "tasks/get", {"taskId": created["taskId"]})
            ).code == INVALID_PARAMS


class TestOverHttpWithoutASession:
    """Every request is its own connection; the token says who asks."""

    def test_a_task_is_its_callers_from_one_request_to_the_next(self, work: Work) -> None:
        host = build_host(
            [work, tasks.extension(AT_ONCE), OAuthExtension(RESOURCE, verifier=verifier)], name="tests"
        )
        ada, mallory = "ada|work:run", "mallory|work:run"
        with TestClient(create_mcp_app(host), base_url="http://127.0.0.1:8000") as client:
            created = client.post(
                "/mcp",
                **envelope("tools/call", {"name": "crunch"}, declares=DECLARES, bearer=ada),
            ).json()["result"]
            assert created["resultType"] == "task"
            get = {"taskId": created["taskId"]}

            theirs = client.post("/mcp", **envelope("tasks/get", get, bearer=mallory)).json()
            nothing = client.post(
                "/mcp", **envelope("tasks/get", {"taskId": "tsk_nothing"}, bearer=mallory)
            ).json()
            assert theirs["error"]["code"] == nothing["error"]["code"] == INVALID_PARAMS
            assert "result" not in theirs

            mine = client.post("/mcp", **envelope("tasks/get", get, bearer=ada)).json()["result"]
            assert mine["status"] == "working"

            # Without the extension declared, the same tool is the plain call.
            work.gate.set()
            plain = client.post(
                "/mcp", **envelope("tools/call", {"name": "crunch"}, bearer=ada)
            ).json()["result"]
            assert plain["resultType"] == "complete" and text_of(plain) == "crunched 1"


class TestARetryIsOneTask:
    async def test_the_same_key_answers_the_same_task(
        self, server: Any, work: Work, caller: Caller
    ) -> None:
        meta = {"_meta": {IDEMPOTENCY_KEY_META: "k1"}}
        async with connected(server, MODERN, DECLARES) as session:
            first = await session.call("crunch", {"n": 1}, **meta)
            again = await session.call("crunch", {"n": 1}, **meta)
            assert again["taskId"] == first["taskId"]
            await asyncio.sleep(0.01)
            assert work.calls == 1
            error = await refused(
                session, "tools/call", {"name": "crunch", "arguments": {"n": 2}, **meta}
            )
            assert "used for another call" in error.message
            # Another caller's key is another key.
            caller.is_("mallory", "work:run")
            assert (await session.call("crunch", {"n": 1}, **meta))["taskId"] != first["taskId"]


class TestWhereTasksAreKept:
    async def test_a_server_contributes_its_store(self, work: Work, caller: Caller) -> None:
        class Kept(MemoryTaskStore):
            created: list[str] = []

            async def create(self, record: TaskRecord) -> TaskRecord:
                self.created.append(record.tool)
                return await super().create(record)

        class Elsewhere(McpExtension):
            def manifest(self) -> PluginManifest:
                return PluginManifest(name="elsewhere", version="1.0.0")

            def toolsets(self):
                return ()

            def contributions(self):
                return [(TASK_STORES, Kept())]

        server = build_host([work, Elsewhere(), tasks.extension(AT_ONCE)]).build().server
        async with connected(server, MODERN, DECLARES) as session:
            await session.call("crunch")
        assert Kept.created == ["crunch"]

    async def test_an_expired_task_is_gone_not_empty(self) -> None:
        store = MemoryTaskStore()
        record = await store.create(TaskRecord(task_id="t1", ttl_ms=10))
        assert not record.expired()
        await store.update("t1", status="completed", result={"content": []})
        assert await store.get("t1") is not None
        record.finished_at -= 1
        assert await store.get("t1") is None
        assert await store.list(Principal(), limit=10) == []

    async def test_the_first_ending_is_the_ending(self) -> None:
        store = MemoryTaskStore()
        await store.create(TaskRecord(task_id="t1"))
        await store.update("t1", status="cancelled")
        after = await store.update("t1", status="completed", result={"content": []})
        assert after is not None and after.status == "cancelled" and after.result is None

    async def test_a_caller_holds_a_bounded_number(self) -> None:
        store = MemoryTaskStore(max_per_owner=2)
        ada = Principal(subject="ada")
        await store.create(TaskRecord(task_id="t1", owner=ada))
        await store.create(TaskRecord(task_id="t2", owner=ada))
        with pytest.raises(TaskLimitReached):
            await store.create(TaskRecord(task_id="t3", owner=ada))
        # An ended one makes room; another caller has its own.
        await store.update("t1", status="completed")
        await store.create(TaskRecord(task_id="t3", owner=ada))
        assert [item.task_id for item in await store.list(ada, limit=10)] == ["t3", "t2"]
        await store.create(TaskRecord(task_id="t4", owner=Principal(subject="grace")))

    async def test_a_wait_is_woken_by_the_ending(self) -> None:
        store = MemoryTaskStore()
        await store.create(TaskRecord(task_id="t1"))
        waiting = asyncio.ensure_future(store.wait("t1", 5))
        await asyncio.sleep(0)
        await store.update("t1", status="completed")
        assert (await asyncio.wait_for(waiting, 1)).status == "completed"
