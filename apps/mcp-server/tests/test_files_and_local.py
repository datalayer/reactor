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
