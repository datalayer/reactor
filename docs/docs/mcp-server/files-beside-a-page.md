---
sidebar_position: 10
title: Files, Beside a Page
---

# Files, beside a page

A host that serves one page on a person's machine — `datalayer docs server`,
`datalayer decks server`, `datalayer cells server`, `jupyter-react server` —
has an agent beside that page whose loop runs in the browser. Two pieces of
`reactor_mcp_server` give that agent the person's files, through MCP: the
**file tools**, and the **local server** that puts them on the host.

## The file tools

`FilesExtension(root)` offers three tools, in the `files` toolset (on by
default):

| Tool | What it does |
| --- | --- |
| `list_files(path=".")` | A folder's files and folders: each one's name, its path from the root, its type, a file's size. Folders first. |
| `read_file(path)` | A UTF-8 text file, up to 1 MB: its path, its content, its size. |
| `write_file(path, content)` | Creates a text file, with its folders, or replaces it whole — once the person approves. Answers its path, its size and whether it was created. |

There is no delete.

### Replacing a file asks the person first

A new file is written at once. A file that **already exists** is replaced only
once the person says yes:

1. The agent calls `write_file` on a path that exists. The server checks the
   folder itself — it never takes the caller's word for whether the file is
   there — writes nothing, and answers an error the model reads (*'notes.md'
   already exists (1203 bytes): replacing it needs the person's approval, and
   nothing was written*). The result's `_meta`, under `datalayer.ai/approval`,
   says what to ask: the path, the file's size and when it last changed, the
   size of what would replace it, and a one-time approval.
2. The page's chat shows the ask with its tool approvals: *Replace notes.md, a
   file that already exists (1203 bytes now, 1450 bytes after)*, with
   **Approve** and **Deny**. The agent's call waits for the answer.
3. On **Approve**, the page repeats the same call with the approval in the
   `approval` argument, and the file is replaced. On **Deny**, nothing is
   written and the agent is told the person declined.

The approval holds for **that path, the file as it was when asked, and the
content offered**, once, for five minutes (`APPROVAL_SECONDS`). The server
refuses it (`ApprovalRefused`, said to the model) when it is used for another
path or other content, used a second time, expired, or when the file changed
in the meantime — someone edited it by hand, say: the agent then writes again,
and the person is asked again about the file as it is now.

The check and the write are on one open file: a file that appears while a new
one is being created is asked about, never written over, and a symbolic link
put at the path after it was read is not followed. Only a regular file is
replaced — a pipe or a device at the path is refused. At most 256 approvals
wait at once (`MAX_PENDING_APPROVALS`); past that the oldest is dropped, and
the person is asked again.

The model never sees the approval. `write_file` says in its own `_meta`
(`{"datalayer.ai/approval": {"argument": "approval"}}`) which argument carries
it, and the page agent leaves that argument out of the tool it offers the
model, and drops it from any call the model makes. A client that cannot ask a
person reads the refusal and leaves the file as it is.

Every path is read against the root: a relative path from it, an absolute one
as it is. Links and `..` are resolved first, and a path that then leads
outside the root — `../secret`, `/etc/passwd`, a symbolic link pointing away,
a new file under a linked folder that points away — is refused with
`PathOutsideRoot`, whose message says which path and which root. A link that
leads away is not listed either. A refusal reaches the client as a tool error
(`isError`) carrying that message, so a model reads why and can try a path
inside.

```python
from reactor_mcp_server import FilesExtension, build_host

host = build_host([FilesExtension("/home/me/project")], name="my-host")
```

### A product's word on them

A product says what the files are **to it** without offering tools of its
own, by [extending](./extending-a-tool) the file tools: `files_tool_note`
answers the pair `tool_extensions` takes, the tool's own description followed
by the note.

```python
from reactor import PluginManifest
from reactor_mcp_server import McpExtension, files_tool_note

class DocsFilesNote(McpExtension):
    def manifest(self) -> PluginManifest:
        return PluginManifest(name="docs-files", version="1.0.0")

    def toolsets(self):
        return ()

    def tool_extensions(self):
        return (
            files_tool_note(
                "write_file",
                "Documents are not files here: create and change them with the docs_ tools.",
            ),
        )
```

## The local server

`include_local_mcp_server(app, extensions, name=...)` serves a reactor MCP
server on a host's own FastAPI (or Starlette) application, before it serves:

- at `/mcp` of the host's origin, with `/mcp/toolsets` beside it (the
  [toolsets](./toolsets) answer), ahead of the host's routes — a UI
  catch-all included;
- its sessions opened and closed with the host's lifespan, in one task;
- answering **this machine's own page only**: a request whose `Host` is not a
  loopback name (a rebound DNS name) is refused with `403`, and so is one
  whose `Origin` is another site's. There is no other authentication, so the
  host itself must listen on a loopback interface: `require_loopback(interface)`
  raises `LocalMcpUnavailable` for one that is not.

`describe_local_mcp_server(host)` is what the host's `/config` says of it, so
the page's agent connects to it:

```json
{"url": "/mcp", "name": "datalayer-docs", "toolsets": ["files"], "tools": ["list_files", "read_file", "write_file"]}
```

and `local_mcp_line(host, origin)` is the line a `server` command prints of
it:

```text
The agent's MCP server: http://127.0.0.1:8796/mcp (tools: list_files, read_file, write_file)
```

```python
from fastapi import FastAPI
from reactor_mcp_server import (
    FilesExtension,
    describe_local_mcp_server,
    include_local_mcp_server,
)

app = FastAPI()
host = include_local_mcp_server(app, [FilesExtension(root), DocsFilesNote()], name="datalayer-docs")
config = {"mcp_server": describe_local_mcp_server(host)}
```

## The page's agent

On the page, agent-runtimes' page agent (`PageAgentPlugin`) takes the
description as `mcpServer`, read from `/config` with `readPageAgentMcpServer`.
It connects to the server with its MCP client, refuses a server that lists
other tools than its host said, and gives the agent every tool the server
lists, called on the server; the server's instructions follow the agent's
prompt. A server that cannot be reached is said in the chat's place.
What a tool asks the person — replacing a file, [above](#replacing-a-file-asks-the-person-first) —
stands with the chat's tool approvals, and the call waits for their answer.
