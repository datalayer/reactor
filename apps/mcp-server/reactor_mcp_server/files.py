# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""The files of one folder, as tools: list, read and write, never outside it.

:class:`FilesExtension` is the extension a host puts on its MCP server when
the agent beside its page should work on the person's files: the folder the
host serves is the **root**, and every path a tool is given is read against
it. A path that leads outside — ``..``, an absolute path elsewhere, a symbolic
link pointing away — is refused with the reason, never followed. There is no
delete: a file is listed, read, created or replaced.

A new file is written at once. Replacing a file that exists takes the
person's approval, and the server, not the caller, decides that the file
exists: ``write_file`` on it answers an error naming the file, its size and
when it last changed, with a one-time approval in the result's ``_meta``
(:data:`APPROVAL_META`). A client that asks a person — the page agent's chat —
shows that, and on their yes repeats the call with the approval in the
``approval`` argument. The approval holds for that path, the file as it was
and the content offered, once, for :data:`APPROVAL_SECONDS`; any other use is
refused. The model never sees it: the tool says in its own ``_meta`` which
argument carries it, and the client keeps that argument from the model.

    from reactor_mcp_server import FilesExtension, build_host

    host = build_host([FilesExtension("/home/me/project")])

The tools are in the ``files`` toolset, on by default.

@module reactor_mcp_server.files
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent, ToolAnnotations
from reactor import PluginManifest

from reactor_mcp_server.extension import McpExtension
from reactor_mcp_server.tools import ToolExtension, tool, tool_spec_of
from reactor_mcp_server.toolsets import Toolset

#: The toolset the file tools are in.
FILES_TOOLSET = "files"

#: The tools, by name.
FILES_TOOLS = ("list_files", "read_file", "write_file")

#: The largest file ``read_file`` answers with, and ``write_file`` writes, in bytes.
MAX_FILE_BYTES = 1_000_000

_READS = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
)
_WRITES = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False
)

#: The most entries ``list_files`` answers with for one folder.
MAX_LISTED = 1_000

#: Where a tool says it may ask a person (its ``_meta``: the argument that
#: carries the approval) and where its refusal holds the approval to ask for
#: (the result's ``_meta``).
APPROVAL_META = "datalayer.ai/approval"

#: The argument of ``write_file`` that carries a person's approval.
APPROVAL_ARGUMENT = "approval"

#: How long an approval holds, in seconds, from the refusal that issued it.
APPROVAL_SECONDS = 300

#: The most approvals waiting at once: past it the oldest goes, and the person is asked again.
MAX_PENDING_APPROVALS = 256

# The file itself, never what a link put in its place since the path was resolved.
_NO_FOLLOW = getattr(os, "O_NOFOLLOW", 0)
_BINARY = getattr(os, "O_BINARY", 0)
# A pipe or a device at the path is found out, not waited on.
_NO_WAIT = getattr(os, "O_NONBLOCK", 0)


class FilesToolError(ToolError):
    """A file tool refused: the message, which the model reads, says why."""


class PathOutsideRoot(FilesToolError):
    """A path that leads outside the folder the tools work in."""


class ApprovalRefused(FilesToolError):
    """An approval that does not hold for this write: unknown, used, expired, or for another file or state."""


@dataclass(frozen=True)
class _Approval:
    """What one approval holds for: a file as it was, replaced by one content, before a time."""

    path: Path
    current: str
    replacement: str
    expires: float


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _digest_of(file: BinaryIO) -> str:
    """The digest of an open file, read in pieces: a file of any size, never held whole."""
    digest = hashlib.sha256()
    for piece in iter(lambda: file.read(1 << 20), b""):
        digest.update(piece)
    return digest.hexdigest()


def _answer(content: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(content))],
        structured_content=content,
    )


def resolve_in_root(root: Path, path: str) -> Path:
    """``path`` read against ``root``, its links and ``..`` resolved; inside ``root`` or refused.

    ``root`` is resolved already (:class:`FilesExtension` does it once). A
    relative path is read from the root; an absolute one is taken as it is,
    and has to be inside the root too.

    :raises PathOutsideRoot: with the path as given and the root.
    """
    if "\x00" in path:
        raise PathOutsideRoot("A path cannot hold a NUL character.")
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    # Strict off: a file about to be written does not exist yet, and the
    # links of the folders above it are resolved all the same.
    resolved = candidate.resolve(strict=False)
    if resolved != root and root not in resolved.parents:
        raise PathOutsideRoot(
            f"{path!r} is outside the folder these tools work in ({root}): "
            "give a path inside it, relative to it."
        )
    return resolved


class FilesExtension(McpExtension):
    """List, read and write the files under ``root``.

    A product that serves it says what the files are to it with
    :func:`files_tool_note`, in an extension of its own.

    :param root: the folder the tools work in, resolved once here; it has to
        exist and be a folder.
    :param clock: the seconds an approval's lifetime is counted in; a test
        moves it.
    """

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        resolved = Path(root).expanduser().resolve(strict=False)
        if not resolved.is_dir():
            raise ValueError(f"The files tools work in a folder, and {root} is not one.")
        self.root = resolved
        self._clock = clock
        self._approvals: dict[str, _Approval] = {}
        self._lock = threading.Lock()

    def manifest(self) -> PluginManifest:
        return PluginManifest(
            name="files",
            version="1.0.0",
            display_name="Files",
            description="List, read and write the files of one folder.",
        )

    def toolsets(self) -> tuple[Toolset, ...]:
        return (
            Toolset(
                name=FILES_TOOLSET,
                title="Files",
                description=f"List, read and write the files under {self.root}.",
                instructions=(
                    f"The file tools work in {self.root}; give paths relative to it. "
                    "A path outside it is refused. List a folder before you read in it, "
                    "and never replace a file the person did not ask you to change. "
                    "A new file is written at once; replacing one that exists asks the "
                    "person first, and when they decline, the file stays as it is."
                ),
            ),
        )

    def _relative(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix() or "."

    @tool(title="List Files", annotations=_READS)
    def list_files(self, path: str = ".") -> dict[str, Any]:
        """List a folder: its files and folders, each with its path (relative to the root) and size in bytes."""
        folder = resolve_in_root(self.root, path)
        if not folder.is_dir():
            raise FilesToolError(f"{path!r} is not a folder.")
        entries: list[dict[str, Any]] = []
        children = sorted(folder.iterdir(), key=lambda child: (not child.is_dir(), child.name.lower()))
        for child in children[:MAX_LISTED]:
            try:
                inside = resolve_in_root(self.root, str(child))
            except PathOutsideRoot:
                # A link that leads away is not offered: it could not be read.
                continue
            is_dir = inside.is_dir()
            entries.append(
                {
                    "name": child.name,
                    "path": self._relative(child),
                    "type": "directory" if is_dir else "file",
                    **({} if is_dir else {"size": inside.stat().st_size}),
                }
            )
        return {
            "path": self._relative(folder),
            "entries": entries,
            "truncated": len(children) > MAX_LISTED,
        }

    @tool(title="Read File", annotations=_READS)
    def read_file(self, path: str) -> dict[str, Any]:
        """Read a text file (UTF-8, at most 1 MB): its path (relative to the root), its content and its size in bytes."""
        target = resolve_in_root(self.root, path)
        if not target.is_file():
            raise FilesToolError(f"{path!r} is not a file under {self.root}.")
        size = target.stat().st_size
        if size > MAX_FILE_BYTES:
            raise FilesToolError(f"{path!r} is {size} bytes, more than the {MAX_FILE_BYTES} a read answers with.")
        try:
            content = target.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:
            raise FilesToolError(f"{path!r} is not UTF-8 text: read it in code instead.") from error
        return {"path": self._relative(target), "content": content, "size": size}

    @tool(
        title="Write File",
        annotations=_WRITES,
        meta={APPROVAL_META: {"argument": APPROVAL_ARGUMENT}},
    )
    def write_file(self, path: str, content: str, approval: str | None = None) -> CallToolResult:
        """Write a text file (UTF-8): created, with its folders, or replaced whole. Answers its path and size in bytes.

        Replacing a file that exists asks the person first: the page does, and leaves `approval` to them.
        """
        target = resolve_in_root(self.root, path)
        if target == self.root or target.is_dir():
            raise FilesToolError(f"{path!r} is a folder, not a file.")
        data = content.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            raise FilesToolError(f"The content is {len(data)} bytes, more than the {MAX_FILE_BYTES} a write takes.")
        if not os.path.lexists(target):
            if approval is not None:
                # Spent all the same: it was for a file that is no longer there.
                self._redeem(approval, target, data)
                raise ApprovalRefused(f"{self._relative(target)!r} changed since the person approved: write again to ask them.")
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                # Created, or refused: a file that appeared meanwhile is never written over.
                descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NO_FOLLOW | _BINARY, 0o666)
            except FileExistsError:
                descriptor = None
            except OSError as error:
                raise FilesToolError(f"{path!r} cannot be written: {error.strerror}.") from error
            if descriptor is not None:
                with os.fdopen(descriptor, "wb") as created:
                    created.write(data)
                return _answer({"path": self._relative(target), "size": len(data), "created": True})
        # It exists, whatever the caller says: one file, opened once, is what is read and what is written.
        try:
            descriptor = os.open(target, os.O_RDWR | _NO_WAIT | _NO_FOLLOW | _BINARY)
        except OSError as error:
            raise FilesToolError(f"{path!r} cannot be replaced: {error.strerror}.") from error
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode):
            os.close(descriptor)
            raise FilesToolError(f"{path!r} is not a regular file: it is left as it is.")
        with os.fdopen(descriptor, "r+b") as existing:
            current = _digest_of(existing)
            if approval is None:
                return self._ask(target, data, current, status)
            held = self._redeem(approval, target, data)
            if held.current != current:
                raise ApprovalRefused(f"{self._relative(target)!r} changed since the person approved: write again to ask them.")
            existing.seek(0)
            existing.truncate()
            existing.write(data)
        return _answer({"path": self._relative(target), "size": len(data), "created": False})

    def _ask(self, target: Path, data: bytes, current: str, status: os.stat_result) -> CallToolResult:
        """The refusal of a write over an existing file: what it would replace, and the approval to ask for."""
        token = secrets.token_urlsafe(24)
        now = self._clock()
        with self._lock:
            # The approvals nobody answered in time go as new ones are issued.
            for old in [key for key, held in self._approvals.items() if held.expires <= now]:
                del self._approvals[old]
            # And the oldest, past what may wait: a caller that keeps writing cannot fill the memory.
            while len(self._approvals) >= MAX_PENDING_APPROVALS:
                del self._approvals[next(iter(self._approvals))]
            self._approvals[token] = _Approval(
                path=target,
                current=current,
                replacement=_digest(data),
                expires=now + APPROVAL_SECONDS,
            )
        relative = self._relative(target)
        asked = {
            "token": token,
            "path": relative,
            "size": status.st_size,
            "modified": datetime.fromtimestamp(status.st_mtime, tz=timezone.utc).isoformat(timespec="seconds"),
            "replacement_size": len(data),
            "expires_in": APPROVAL_SECONDS,
        }
        return CallToolResult(
            content=[
                TextContent(
                    type="text",
                    text=(
                        f"{relative!r} already exists ({status.st_size} bytes): replacing it needs "
                        "the person's approval, and nothing was written. The page asks them; "
                        "a client that cannot ask leaves the file as it is."
                    ),
                )
            ],
            is_error=True,
            _meta={APPROVAL_META: asked},
        )

    def _redeem(self, token: str, target: Path, data: bytes) -> _Approval:
        """Use an approval, once: it holds for this path and this content, in time; the caller checks the file.

        :raises ApprovalRefused: with why; the approval is spent either way.
        """
        with self._lock:
            held = self._approvals.pop(token, None)
        if held is None:
            raise ApprovalRefused("This approval is unknown or already used: write again to ask the person.")
        if held.expires <= self._clock():
            raise ApprovalRefused("This approval has expired: write again to ask the person.")
        if held.path != target:
            raise ApprovalRefused(
                f"This approval is for {self._relative(held.path)!r}, not {self._relative(target)!r}."
            )
        if held.replacement != _digest(data):
            raise ApprovalRefused("This approval is for other content: write again to ask the person.")
        return held


def files_tool_note(name: str, note: str) -> tuple[str, ToolExtension]:
    """A product's word on one of the file tools, for its extension's ``tool_extensions``.

    The tool's own description, then ``note``: what the files are to that
    product (a document of Docs is not a file of the folder, say). The pair
    names the tool and the extension of it.
    """
    if name not in FILES_TOOLS:
        raise ValueError(f"{name} is not a file tool; the file tools are {', '.join(FILES_TOOLS)}.")
    spec = tool_spec_of(getattr(FilesExtension, name))
    assert spec is not None
    return name, ToolExtension(description=f"{spec.documentation} {note}")
