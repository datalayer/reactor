# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""The files tools, and the MCP server a page's host serves its agent.

`FilesExtension` lists, reads and writes under one folder and refuses any
path that leads out of it. `include_local_mcp_server` puts an MCP server on a
host's own origin, at `/mcp`, answering this machine's own page only; a real
MCP client connects to it over HTTP here.

Launch the tests:
```
$ pytest tests/test_files_and_local.py -v
```
"""

from __future__ import annotations

import os
import socket
import threading
from contextlib import asynccontextmanager, closing
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from reactor_mcp_server import (
    APPROVAL_META,
    APPROVAL_SECONDS,
    FILES_TOOLS,
    ApprovalRefused,
    FilesExtension,
    FilesToolError,
    LocalMcpUnavailable,
    PathOutsideRoot,
    build_host,
    describe_local_mcp_server,
    include_local_mcp_server,
    require_loopback,
    resolve_in_root,
)
from reactor_mcp_server.files import MAX_PENDING_APPROVALS


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "served"
    (folder / "notes").mkdir(parents=True)
    (folder / "notes" / "tea.md").write_text("# Tea\n", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("not yours", encoding="utf-8")
    return folder


class TestResolvingAPath:
    def test_a_relative_path_is_read_from_the_root(self, root: Path) -> None:
        assert resolve_in_root(root.resolve(), "notes/tea.md") == (root / "notes" / "tea.md").resolve()

    def test_dot_dot_out_of_the_root_is_refused(self, root: Path) -> None:
        with pytest.raises(PathOutsideRoot, match="outside the folder"):
            resolve_in_root(root.resolve(), "../secret.txt")

    def test_an_absolute_path_elsewhere_is_refused(self, root: Path) -> None:
        with pytest.raises(PathOutsideRoot):
            resolve_in_root(root.resolve(), str(root.parent / "secret.txt"))

    def test_a_link_pointing_away_is_refused(self, root: Path) -> None:
        os.symlink(root.parent / "secret.txt", root / "away.txt")
        with pytest.raises(PathOutsideRoot):
            resolve_in_root(root.resolve(), "away.txt")

    def test_a_folder_linking_away_is_refused_for_a_new_file(self, root: Path) -> None:
        os.symlink(root.parent, root / "up")
        with pytest.raises(PathOutsideRoot):
            resolve_in_root(root.resolve(), "up/new.txt")

    def test_dot_dot_that_stays_inside_is_fine(self, root: Path) -> None:
        assert resolve_in_root(root.resolve(), "notes/../notes/tea.md").name == "tea.md"


class TestTheFilesTools:
    def test_the_extension_offers_list_read_and_write_and_no_delete(self, root: Path) -> None:
        names = {spec.name for spec in FilesExtension(root).tools()}
        assert names == set(FILES_TOOLS) == {"list_files", "read_file", "write_file"}

    def test_a_root_that_is_not_a_folder_is_refused(self, root: Path) -> None:
        with pytest.raises(ValueError, match="not one"):
            FilesExtension(root / "notes" / "tea.md")

    def test_write_then_read_round_trips(self, root: Path) -> None:
        files = FilesExtension(root)
        written = files.write_file("drafts/plan.md", "Step one\n")
        assert not written.is_error
        assert written.structured_content == {
            "path": "drafts/plan.md",
            "size": 9,
            "created": True,
        }
        assert files.read_file("drafts/plan.md")["content"] == "Step one\n"

    def test_list_names_folders_first_with_paths_from_the_root(self, root: Path) -> None:
        (root / "a.txt").write_text("a", encoding="utf-8")
        listed = FilesExtension(root).list_files()
        assert [entry["path"] for entry in listed["entries"]] == ["notes", "a.txt"]
        assert listed["entries"][1]["size"] == 1
        assert FilesExtension(root).list_files("notes")["entries"][0]["path"] == "notes/tea.md"

    def test_a_link_leading_away_is_not_listed(self, root: Path) -> None:
        os.symlink(root.parent / "secret.txt", root / "away.txt")
        assert "away.txt" not in {entry["name"] for entry in FilesExtension(root).list_files()["entries"]}

    def test_reading_or_writing_outside_is_refused(self, root: Path) -> None:
        files = FilesExtension(root)
        with pytest.raises(PathOutsideRoot):
            files.read_file("../secret.txt")
        with pytest.raises(PathOutsideRoot):
            files.write_file("../secret.txt", "mine now")
        assert (root.parent / "secret.txt").read_text(encoding="utf-8") == "not yours"

    def test_a_binary_file_is_not_read_as_text(self, root: Path) -> None:
        (root / "blob.bin").write_bytes(b"\xff\xfe\x00")
        with pytest.raises(FilesToolError, match="not UTF-8"):
            FilesExtension(root).read_file("blob.bin")

    def test_a_folder_is_not_written_over(self, root: Path) -> None:
        with pytest.raises(FilesToolError, match="is a folder"):
            FilesExtension(root).write_file("notes", "x")


class _Clock:
    """Seconds a test moves by hand."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def _asked(answer) -> dict:
    """The approval a refused write asks for, from the result's ``_meta``."""
    assert answer.is_error
    assert answer.meta is not None
    return answer.meta[APPROVAL_META]


class TestReplacingAFileAsksThePerson:
    def test_a_new_file_is_written_at_once(self, root: Path) -> None:
        answer = FilesExtension(root).write_file("drafts/new.md", "Fresh\n")
        assert not answer.is_error and answer.meta is None
        assert answer.structured_content["created"] is True
        assert (root / "drafts" / "new.md").read_text(encoding="utf-8") == "Fresh\n"

    def test_an_existing_file_is_refused_with_what_it_would_replace(self, root: Path) -> None:
        answer = FilesExtension(root).write_file("notes/tea.md", "# Coffee\n")
        asked = _asked(answer)
        assert asked["path"] == "notes/tea.md"
        assert asked["size"] == len("# Tea\n")
        assert asked["replacement_size"] == len("# Coffee\n")
        assert asked["expires_in"] == APPROVAL_SECONDS
        assert asked["modified"].endswith("+00:00")
        assert isinstance(asked["token"], str) and len(asked["token"]) >= 24
        # What the model reads: the file exists, nothing was written; never the token.
        said = answer.content[0].text
        assert "already exists" in said and "nothing was written" in said
        assert asked["token"] not in said
        assert answer.structured_content is None
        assert (root / "notes" / "tea.md").read_text(encoding="utf-8") == "# Tea\n"

    def test_with_the_approval_the_file_is_replaced(self, root: Path) -> None:
        files = FilesExtension(root)
        token = _asked(files.write_file("notes/tea.md", "# Coffee\n"))["token"]
        answer = files.write_file("notes/tea.md", "# Coffee\n", approval=token)
        assert not answer.is_error
        assert answer.structured_content == {
            "path": "notes/tea.md",
            "size": 9,
            "created": False,
        }
        assert (root / "notes" / "tea.md").read_text(encoding="utf-8") == "# Coffee\n"

    def test_an_approval_for_another_path_is_refused(self, root: Path) -> None:
        (root / "notes" / "milk.md").write_text("# Milk\n", encoding="utf-8")
        files = FilesExtension(root)
        token = _asked(files.write_file("notes/tea.md", "# Coffee\n"))["token"]
        with pytest.raises(ApprovalRefused, match="is for 'notes/tea.md', not 'notes/milk.md'"):
            files.write_file("notes/milk.md", "# Coffee\n", approval=token)
        assert (root / "notes" / "milk.md").read_text(encoding="utf-8") == "# Milk\n"

    def test_an_approval_is_used_once(self, root: Path) -> None:
        files = FilesExtension(root)
        token = _asked(files.write_file("notes/tea.md", "# Coffee\n"))["token"]
        files.write_file("notes/tea.md", "# Coffee\n", approval=token)
        with pytest.raises(ApprovalRefused, match="unknown or already used"):
            files.write_file("notes/tea.md", "# Coffee\n", approval=token)

    def test_a_refused_approval_is_spent_too(self, root: Path) -> None:
        files = FilesExtension(root)
        token = _asked(files.write_file("notes/tea.md", "# Coffee\n"))["token"]
        with pytest.raises(ApprovalRefused, match="other content"):
            files.write_file("notes/tea.md", "# Something else\n", approval=token)
        with pytest.raises(ApprovalRefused, match="unknown or already used"):
            files.write_file("notes/tea.md", "# Coffee\n", approval=token)
        assert (root / "notes" / "tea.md").read_text(encoding="utf-8") == "# Tea\n"

    def test_an_expired_approval_is_refused(self, root: Path) -> None:
        clock = _Clock()
        files = FilesExtension(root, clock=clock)
        token = _asked(files.write_file("notes/tea.md", "# Coffee\n"))["token"]
        clock.now += APPROVAL_SECONDS
        with pytest.raises(ApprovalRefused, match="expired"):
            files.write_file("notes/tea.md", "# Coffee\n", approval=token)
        assert (root / "notes" / "tea.md").read_text(encoding="utf-8") == "# Tea\n"

    def test_an_approval_issued_before_the_file_changed_is_refused(self, root: Path) -> None:
        files = FilesExtension(root)
        token = _asked(files.write_file("notes/tea.md", "# Coffee\n"))["token"]
        (root / "notes" / "tea.md").write_text("# Tea, edited by hand\n", encoding="utf-8")
        with pytest.raises(ApprovalRefused, match="changed since the person approved"):
            files.write_file("notes/tea.md", "# Coffee\n", approval=token)
        assert (root / "notes" / "tea.md").read_text(encoding="utf-8") == "# Tea, edited by hand\n"

    def test_a_made_up_approval_is_refused(self, root: Path) -> None:
        with pytest.raises(ApprovalRefused, match="unknown"):
            FilesExtension(root).write_file("notes/tea.md", "# Coffee\n", approval="yes")
        assert (root / "notes" / "tea.md").read_text(encoding="utf-8") == "# Tea\n"


class TestAnApprovalCannotBeTurned:
    """What a caller that wants to write without the person tries."""

    def test_another_spelling_of_the_path_asks_too_and_its_approval_holds_for_the_file(self, root: Path) -> None:
        files = FilesExtension(root)
        for spelling in ("./notes/tea.md", "notes/../notes/tea.md", "notes//tea.md", str(root / "notes" / "tea.md")):
            assert _asked(files.write_file(spelling, "# Coffee\n"))["path"] == "notes/tea.md"
        assert (root / "notes" / "tea.md").read_text(encoding="utf-8") == "# Tea\n"
        token = _asked(files.write_file("./notes/tea.md", "# Coffee\n"))["token"]
        assert not files.write_file("notes/../notes/tea.md", "# Coffee\n", approval=token).is_error
        assert (root / "notes" / "tea.md").read_text(encoding="utf-8") == "# Coffee\n"

    def test_a_link_to_a_file_asks_about_the_file_it_leads_to(self, root: Path) -> None:
        os.symlink(root / "notes" / "tea.md", root / "alias.md")
        asked = _asked(FilesExtension(root).write_file("alias.md", "# Coffee\n"))
        assert asked["path"] == "notes/tea.md"
        assert (root / "notes" / "tea.md").read_text(encoding="utf-8") == "# Tea\n"

    def test_an_approval_does_not_open_a_path_outside(self, root: Path) -> None:
        files = FilesExtension(root)
        token = _asked(files.write_file("notes/tea.md", "mine"))["token"]
        for outside in ("../secret.txt", str(root.parent / "secret.txt")):
            with pytest.raises(PathOutsideRoot):
                files.write_file(outside, "mine", approval=token)
        os.symlink(root.parent / "secret.txt", root / "away.txt")
        with pytest.raises(PathOutsideRoot):
            files.write_file("away.txt", "mine", approval=token)
        assert (root.parent / "secret.txt").read_text(encoding="utf-8") == "not yours"

    def test_a_dangling_link_pointing_away_creates_nothing_outside(self, root: Path) -> None:
        os.symlink(root.parent / "not-there.txt", root / "dangling.txt")
        with pytest.raises(PathOutsideRoot):
            FilesExtension(root).write_file("dangling.txt", "mine")
        assert not (root.parent / "not-there.txt").exists()

    def test_a_link_swapped_in_after_the_approval_is_not_followed(self, root: Path) -> None:
        files = FilesExtension(root)
        (root.parent / "secret.txt").write_text("# Tea\n", encoding="utf-8")  # the same content as the file
        token = _asked(files.write_file("notes/tea.md", "mine"))["token"]
        (root / "notes" / "tea.md").unlink()
        os.symlink(root.parent / "secret.txt", root / "notes" / "tea.md")
        with pytest.raises(PathOutsideRoot):
            files.write_file("notes/tea.md", "mine", approval=token)
        assert (root.parent / "secret.txt").read_text(encoding="utf-8") == "# Tea\n"

    def test_a_link_put_at_the_path_once_it_is_resolved_is_not_followed(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The race itself: the path was read as a plain file, and a link stands there when it is opened."""
        files = FilesExtension(root)
        target = (root / "notes" / "tea.md").resolve()
        token = _asked(files.write_file("notes/tea.md", "mine"))["token"]
        target.unlink()
        os.symlink(root.parent / "secret.txt", target)
        monkeypatch.setattr("reactor_mcp_server.files.resolve_in_root", lambda _root, _path: target)
        with pytest.raises(FilesToolError, match="cannot be replaced"):
            files.write_file("notes/tea.md", "mine", approval=token)
        with pytest.raises(FilesToolError, match="cannot be replaced"):
            files.write_file("notes/tea.md", "mine")
        assert (root.parent / "secret.txt").read_text(encoding="utf-8") == "not yours"

    def test_a_file_that_appears_while_a_new_one_is_written_is_asked_about_not_replaced(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The race of a creation: nothing was there when looked at, a file is when it is opened."""
        files = FilesExtension(root)
        appeared = root / "appeared.md"
        real = resolve_in_root

        def check_then_appear(base: Path, path: str) -> Path:
            checked = real(base, path)
            appeared.write_text("By hand\n", encoding="utf-8")
            return checked

        monkeypatch.setattr("reactor_mcp_server.files.resolve_in_root", check_then_appear)
        asked = _asked(files.write_file("appeared.md", "By the agent\n"))
        assert asked["path"] == "appeared.md" and asked["size"] == len("By hand\n")
        assert appeared.read_text(encoding="utf-8") == "By hand\n"

    def test_an_approval_for_a_file_since_deleted_is_refused_and_creates_nothing(self, root: Path) -> None:
        files = FilesExtension(root)
        token = _asked(files.write_file("notes/tea.md", "# Coffee\n"))["token"]
        (root / "notes" / "tea.md").unlink()
        with pytest.raises(ApprovalRefused, match="changed since the person approved"):
            files.write_file("notes/tea.md", "# Coffee\n", approval=token)
        assert not (root / "notes" / "tea.md").exists()
        with pytest.raises(ApprovalRefused, match="unknown or already used"):
            files.write_file("notes/tea.md", "# Coffee\n", approval=token)

    def test_a_made_up_approval_does_not_create_a_file_either(self, root: Path) -> None:
        with pytest.raises(ApprovalRefused):
            FilesExtension(root).write_file("brand-new.md", "x", approval="yes")
        assert not (root / "brand-new.md").exists()

    def test_an_empty_approval_is_an_approval_and_is_refused(self, root: Path) -> None:
        with pytest.raises(ApprovalRefused, match="unknown"):
            FilesExtension(root).write_file("notes/tea.md", "# Coffee\n", approval="")
        assert (root / "notes" / "tea.md").read_text(encoding="utf-8") == "# Tea\n"

    def test_two_approvals_for_one_file_only_the_first_used_writes(self, root: Path) -> None:
        files = FilesExtension(root)
        first = _asked(files.write_file("notes/tea.md", "# Coffee\n"))["token"]
        second = _asked(files.write_file("notes/tea.md", "# Milk\n"))["token"]
        assert first != second
        assert not files.write_file("notes/tea.md", "# Milk\n", approval=second).is_error
        # The first was for the file as it was: the person is asked again about it as it is now.
        with pytest.raises(ApprovalRefused, match="changed since the person approved"):
            files.write_file("notes/tea.md", "# Coffee\n", approval=first)
        assert (root / "notes" / "tea.md").read_text(encoding="utf-8") == "# Milk\n"

    def test_the_same_content_as_the_file_is_asked_about_too(self, root: Path) -> None:
        assert _asked(FilesExtension(root).write_file("notes/tea.md", "# Tea\n"))["replacement_size"] == 6

    def test_an_approval_of_one_server_is_unknown_to_another(self, root: Path) -> None:
        token = _asked(FilesExtension(root).write_file("notes/tea.md", "# Coffee\n"))["token"]
        with pytest.raises(ApprovalRefused, match="unknown"):
            FilesExtension(root).write_file("notes/tea.md", "# Coffee\n", approval=token)

    def test_the_approvals_waiting_are_bounded_and_the_oldest_goes(self, root: Path) -> None:
        files = FilesExtension(root)
        first = _asked(files.write_file("notes/tea.md", "# 0\n"))["token"]
        for turn in range(MAX_PENDING_APPROVALS):
            latest = _asked(files.write_file("notes/tea.md", f"# {turn + 1}\n"))["token"]
        assert len(files._approvals) == MAX_PENDING_APPROVALS
        with pytest.raises(ApprovalRefused, match="unknown or already used"):
            files.write_file("notes/tea.md", "# 0\n", approval=first)
        assert not files.write_file("notes/tea.md", f"# {MAX_PENDING_APPROVALS}\n", approval=latest).is_error

    def test_the_approvals_nobody_answered_in_time_are_forgotten(self, root: Path) -> None:
        clock = _Clock()
        files = FilesExtension(root, clock=clock)
        for turn in range(5):
            files.write_file("notes/tea.md", f"# {turn}\n")
        clock.now += APPROVAL_SECONDS
        files.write_file("notes/tea.md", "# Later\n")
        assert len(files._approvals) == 1

    def test_no_refusal_says_an_approval_that_holds(self, root: Path) -> None:
        """Whatever the model reads of a refusal, no approval still waiting is in it."""
        (root / "notes" / "milk.md").write_text("# Milk\n", encoding="utf-8")
        files = FilesExtension(root)
        said: list[str] = []
        answer = files.write_file("notes/tea.md", "# Coffee\n")
        said.append(answer.model_dump_json(exclude={"meta"}, by_alias=True))
        for path, content, approval in (
            ("notes/milk.md", "# Coffee\n", _asked(files.write_file("notes/tea.md", "# Coffee\n"))["token"]),
            ("notes/tea.md", "# Other\n", _asked(files.write_file("notes/tea.md", "# Coffee\n"))["token"]),
            ("notes/tea.md", "# Coffee\n", "made-up"),
        ):
            with pytest.raises(ApprovalRefused) as refused:
                files.write_file(path, content, approval=approval)
            said.append(str(refused.value))
        waiting = list(files._approvals)
        assert waiting and not any(token in text for token in waiting for text in said)

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes here")
    def test_a_pipe_at_the_path_is_refused_and_not_waited_on(self, root: Path) -> None:
        os.mkfifo(root / "pipe")
        with pytest.raises(FilesToolError, match="not a regular file"):
            FilesExtension(root).write_file("pipe", "x")

    def test_a_folder_that_is_a_file_is_said_not_raised_raw(self, root: Path) -> None:
        with pytest.raises(FilesToolError, match="cannot be"):
            FilesExtension(root).write_file("notes/tea.md/inside.md", "x")
        assert (root / "notes" / "tea.md").read_text(encoding="utf-8") == "# Tea\n"


def _host_app(root: Path) -> FastAPI:
    app = FastAPI()

    @app.get("/{rest:path}")
    def catch_all(rest: str) -> dict[str, str]:
        """A UI's catch-all: it must not answer what is the MCP server's."""
        return {"ui": rest}

    host = include_local_mcp_server(app, [FilesExtension(root)], name="tests-host")
    app.state.described = describe_local_mcp_server(host)
    return app


class TestServedOnTheHost:
    def test_the_description_names_the_server_and_its_tools(self, root: Path) -> None:
        described = _host_app(root).state.described
        assert described == {
            "url": "/mcp",
            "name": "tests-host",
            "toolsets": ["files"],
            "tools": ["list_files", "read_file", "write_file"],
        }

    def test_toolsets_are_answered_under_the_path_before_the_catch_all(self, root: Path) -> None:
        with TestClient(_host_app(root), base_url="http://127.0.0.1:8797") as client:
            answer = client.get("/mcp/toolsets")
        assert answer.status_code == 200
        assert answer.json()["tools"] == ["list_files", "read_file", "write_file"]

    def test_a_page_of_another_origin_is_refused(self, root: Path) -> None:
        with TestClient(_host_app(root), base_url="http://127.0.0.1:8797") as client:
            answer = client.post("/mcp", headers={"Origin": "https://elsewhere.example"}, json={})
        assert answer.status_code == 403
        assert "own page" in answer.json()["detail"]

    def test_a_host_name_that_is_not_loopback_is_refused(self, root: Path) -> None:
        with TestClient(_host_app(root), base_url="http://rebound.example:8797") as client:
            answer = client.get("/mcp/toolsets")
        assert answer.status_code == 403

    def test_the_rest_of_the_host_is_untouched(self, root: Path) -> None:
        with TestClient(_host_app(root), base_url="http://rebound.example:8797") as client:
            assert client.get("/documents").json() == {"ui": "documents"}

    def test_a_non_loopback_interface_is_refused(self) -> None:
        require_loopback("127.0.0.1")
        require_loopback("localhost")
        with pytest.raises(LocalMcpUnavailable, match="loopback"):
            require_loopback("0.0.0.0")


def a_free_port() -> int:
    with closing(socket.socket()) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@pytest.fixture
def served(root: Path):
    port = a_free_port()
    server = uvicorn.Server(uvicorn.Config(_host_app(root), host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        threading.Event().wait(0.05)
    assert server.started, "the test server did not start"
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@asynccontextmanager
async def connected(url: str):
    async with streamable_http_client(url) as (read, write, *_):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


class TestAnMcpClientOnTheHost:
    async def test_it_lists_the_file_tools_and_round_trips_a_file(self, served: str, root: Path) -> None:
        async with connected(f"{served}/mcp") as session:
            names = {item.name for item in (await session.list_tools()).tools}
            wrote = await session.call_tool("write_file", {"path": "hello.txt", "content": "hi"})
            read = await session.call_tool("read_file", {"path": "hello.txt"})
        assert names == {"list_files", "read_file", "write_file"}
        assert not wrote.is_error
        assert '"content": "hi"' in str(read.content) or "'content': 'hi'" in str(read.structured_content)
        assert (root / "hello.txt").read_text(encoding="utf-8") == "hi"

    async def test_replacing_a_file_over_mcp_asks_then_takes_the_approval(self, served: str, root: Path) -> None:
        async with connected(f"{served}/mcp") as session:
            [write] = [item for item in (await session.list_tools()).tools if item.name == "write_file"]
            refused = await session.call_tool("write_file", {"path": "notes/tea.md", "content": "# Coffee\n"})
            unchanged = (root / "notes" / "tea.md").read_text(encoding="utf-8")
            token = refused.meta[APPROVAL_META]["token"]
            replaced = await session.call_tool(
                "write_file",
                {"path": "notes/tea.md", "content": "# Coffee\n", "approval": token},
            )
        # The tool says which argument carries the approval, for the client to keep from the model.
        assert write.meta == {APPROVAL_META: {"argument": "approval"}}
        assert refused.is_error and "already exists" in str(refused.content)
        assert unchanged == "# Tea\n"
        assert not replaced.is_error
        assert replaced.structured_content == {
            "path": "notes/tea.md",
            "size": 9,
            "created": False,
        }
        assert (root / "notes" / "tea.md").read_text(encoding="utf-8") == "# Coffee\n"

    async def test_a_path_outside_is_answered_as_an_error(self, served: str) -> None:
        async with connected(f"{served}/mcp") as session:
            answer = await session.call_tool("read_file", {"path": "../secret.txt"})
        assert answer.is_error
        assert "outside the folder" in str(answer.content)


class TestAProductsWordOnTheFileTools:
    def test_the_note_follows_the_tools_own_description(self, root: Path) -> None:
        from reactor import PluginManifest

        from reactor_mcp_server import McpExtension, files_tool_note

        class Notes(McpExtension):
            def manifest(self) -> PluginManifest:
                return PluginManifest(name="notes-files", version="1.0.0")

            def toolsets(self):
                return ()

            def tool_extensions(self):
                return (files_tool_note("write_file", "Notes are not files here."),)

        host = build_host([FilesExtension(root), Notes()])
        [write] = [spec for spec in host.build().tools if spec.name == "write_file"]
        assert write.documentation.startswith("Write a text file (UTF-8)")
        assert write.documentation.endswith("Notes are not files here.")

    def test_a_note_on_a_tool_that_is_not_a_file_tool_is_refused(self) -> None:
        from reactor_mcp_server import files_tool_note

        with pytest.raises(ValueError, match="not a file tool"):
            files_tool_note("delete_file", "no")


def test_the_line_a_server_command_prints(root: Path) -> None:
    from reactor_mcp_server import local_mcp_line

    host = build_host([FilesExtension(root)], name="tests-host")
    assert local_mcp_line(host, "http://127.0.0.1:8797/") == (
        "The agent's MCP server: http://127.0.0.1:8797/mcp (tools: list_files, read_file, write_file)"
    )


class TestAPathSwappedAfterItWasChecked:
    """The check and the access are not one step: what is swapped for a link between them is not followed."""

    @pytest.fixture
    def swapped(self, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FilesExtension:
        """``notes`` was a folder when the path was checked, and is a link out of the root when it is opened."""
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "tea.md").write_text("theirs", encoding="utf-8")
        files = FilesExtension(root)
        real = resolve_in_root

        def check_then_swap(base: Path, path: str) -> Path:
            checked = real(base, path)
            notes = root / "notes"
            if not notes.is_symlink():
                (notes / "tea.md").unlink()
                notes.rmdir()
                os.symlink(outside, notes)
            return checked

        monkeypatch.setattr("reactor_mcp_server.files.resolve_in_root", check_then_swap)
        return files

    def test_a_new_file_is_not_created_outside(self, swapped: FilesExtension, tmp_path: Path) -> None:
        with pytest.raises(FilesToolError, match="cannot be written"):
            swapped.write_file("notes/new.md", "mine")
        assert not (tmp_path / "outside" / "new.md").exists()

    def test_a_file_outside_is_not_replaced_or_asked_about(self, swapped: FilesExtension, tmp_path: Path) -> None:
        with pytest.raises(FilesToolError, match="cannot be written"):
            swapped.write_file("notes/tea.md", "mine")
        assert (tmp_path / "outside" / "tea.md").read_text(encoding="utf-8") == "theirs"

    def test_a_file_outside_is_not_read(self, swapped: FilesExtension) -> None:
        with pytest.raises(FilesToolError, match="is not a file"):
            swapped.read_file("notes/tea.md")

    def test_a_folder_outside_is_not_listed(self, swapped: FilesExtension) -> None:
        with pytest.raises(FilesToolError, match="is not a folder"):
            swapped.list_files("notes")

    def test_a_link_put_at_a_file_once_checked_is_not_read(
        self, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        files = FilesExtension(root)
        target = (root / "notes" / "tea.md").resolve()
        target.unlink()
        os.symlink(root.parent / "secret.txt", target)
        monkeypatch.setattr("reactor_mcp_server.files.resolve_in_root", lambda _root, _path: target)
        with pytest.raises(FilesToolError, match="is not a file"):
            files.read_file("notes/tea.md")


class TestLinksInAListing:
    def test_a_link_to_nothing_inside_leaves_the_rest_listed(self, root: Path) -> None:
        os.symlink(root / "gone.md", root / "dangling.md")
        (root / "a.txt").write_text("a", encoding="utf-8")
        listed = FilesExtension(root).list_files()
        assert [entry["name"] for entry in listed["entries"]] == ["notes", "a.txt"]

    def test_a_link_in_a_circle_leaves_the_rest_listed(self, root: Path) -> None:
        os.symlink(root / "loop", root / "loop")
        assert [entry["name"] for entry in FilesExtension(root).list_files()["entries"]] == ["notes"]

    def test_a_link_to_a_file_inside_is_listed_as_that_file(self, root: Path) -> None:
        os.symlink(root / "notes" / "tea.md", root / "alias.md")
        os.symlink(root / "notes", root / "more")
        entries = {entry["name"]: entry for entry in FilesExtension(root).list_files()["entries"]}
        assert entries["alias.md"] == {"name": "alias.md", "path": "alias.md", "type": "file", "size": 6}
        assert entries["more"]["type"] == "directory"
        assert FilesExtension(root).read_file("alias.md")["content"] == "# Tea\n"
        assert FilesExtension(root).read_file("more/tea.md")["path"] == "notes/tea.md"


class TestTheOriginIsSchemeHostAndPort:
    def test_another_scheme_on_the_same_host_and_port_is_refused(self) -> None:
        from reactor_mcp_server.local import local_refusal

        assert local_refusal("127.0.0.1:8797", "http://127.0.0.1:8797", "http") is None
        assert local_refusal("127.0.0.1:8797", "https://127.0.0.1:8797", "http") is not None
        assert local_refusal("127.0.0.1:8797", "http://127.0.0.1:8797", "https") is not None
        assert local_refusal("127.0.0.1:8797", "null", "http") is not None
        assert local_refusal("localhost:8797", "HTTP://LOCALHOST:8797", "http") is None

    def test_a_request_with_another_scheme_in_its_origin_gets_403(self, root: Path) -> None:
        with TestClient(_host_app(root), base_url="http://127.0.0.1:8797") as client:
            refused = client.get("/mcp/toolsets", headers={"Origin": "https://127.0.0.1:8797"})
            assert refused.status_code == 403
            assert client.get("/mcp/toolsets", headers={"Origin": "http://127.0.0.1:8797"}).status_code == 200


class _Stops(FilesExtension):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.events: list[str] = []

    def on_stop(self) -> None:
        self.events.append("stop")


class TestTheHostStopsWithItsApplication:
    def test_on_stop_runs_when_the_application_shuts_down(self, root: Path) -> None:
        extension = _Stops(root)
        app = FastAPI()
        include_local_mcp_server(app, [extension], name="tests-host")
        with TestClient(app, base_url="http://127.0.0.1:8797"):
            assert extension.events == []
        assert extension.events == ["stop"]

    def test_on_stop_runs_when_the_application_fails_to_start(self, root: Path) -> None:
        @asynccontextmanager
        async def fails(_app):
            raise RuntimeError("no start")
            yield

        extension = _Stops(root)
        app = FastAPI(lifespan=fails)
        include_local_mcp_server(app, [extension], name="tests-host")
        with pytest.raises(RuntimeError, match="no start"):
            with TestClient(app, base_url="http://127.0.0.1:8797"):
                pass
        assert extension.events == ["stop"]


class TestWhereFilesAreOpenedByName:
    """A system that cannot open a file from an open folder (Windows): the same tools, on the checked path."""

    def test_list_read_and_write_work(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("reactor_mcp_server.files._ANCHORED", False)
        files = FilesExtension(root)
        assert not files.write_file("drafts/deep/plan.md", "Step one\n").is_error
        assert files.read_file("drafts/deep/plan.md")["content"] == "Step one\n"
        assert [entry["name"] for entry in files.list_files()["entries"]] == ["drafts", "notes"]
        token = _asked(files.write_file("notes/tea.md", "# Coffee\n"))["token"]
        assert not files.write_file("notes/tea.md", "# Coffee\n", approval=token).is_error
        assert (root / "notes" / "tea.md").read_text(encoding="utf-8") == "# Coffee\n"
