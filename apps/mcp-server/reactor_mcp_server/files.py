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

    from reactor_mcp_server import FilesExtension, build_host

    host = build_host([FilesExtension("/home/me/project")])

The tools are in the ``files`` toolset, on by default.

@module reactor_mcp_server.files
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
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


class FilesToolError(ToolError):
    """A file tool refused: the message, which the model reads, says why."""


class PathOutsideRoot(FilesToolError):
    """A path that leads outside the folder the tools work in."""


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
    """

    def __init__(self, root: str | os.PathLike[str]) -> None:
        resolved = Path(root).expanduser().resolve(strict=False)
        if not resolved.is_dir():
            raise ValueError(f"The files tools work in a folder, and {root} is not one.")
        self.root = resolved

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
                    "and never replace a file the person did not ask you to change."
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

    @tool(title="Write File", annotations=_WRITES)
    def write_file(self, path: str, content: str) -> dict[str, Any]:
        """Write a text file (UTF-8): created, with its folders, or replaced whole. Answers its path and size in bytes."""
        target = resolve_in_root(self.root, path)
        if target == self.root or target.is_dir():
            raise FilesToolError(f"{path!r} is a folder, not a file.")
        data = content.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            raise FilesToolError(f"The content is {len(data)} bytes, more than the {MAX_FILE_BYTES} a write takes.")
        created = not target.exists()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return {"path": self._relative(target), "size": len(data), "created": created}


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
