---
sidebar_position: 11
title: Artifact Toolsets
---

# Artifact toolsets

A document, a deck, a spreadsheet, a notebook and a board are artifacts:
items people open in an editor and edit together. Each package that owns a
kind of artifact ships the tools of that kind as one MCP extension, so any
host that installs the package serves them: the package's own local server,
and a hosted server in front of many spaces.

| Kind | Toolset | Extension (entry point) | Package |
| --- | --- | --- | --- |
| `document` | `documents` | `datalayer-docs` | `datalayer_docs` |
| `deck` | `decks` | `datalayer-decks` | `datalayer_decks` |
| `spreadsheet` | `spreadsheets` | `datalayer-cells` | `datalayer_cells` |
| `board` | `boards` | `datalayer-boards` | `datalayer_boards` |
| `notebook` | `notebooks` | `loro-sync-notebooks` | `loro-sync` |

## The contract

One extension per kind, the same for every kind.

- **Entry point.** `datalayer-<package>` in the `reactor.mcp.extensions`
  group, a factory `datalayer_<package>.toolset:extension` that takes no
  argument. The manifest's name is the entry point's name.
- **Toolset.** One, named by the plural of the kind, opt-in
  (`default=False`): a client asks for it (`/mcp?decks`,
  `/mcp?only=documents,boards`).
- **Tools.** `<kind>_<verb>`, the kind in the singular: `deck_read`,
  `document_insert_paragraph`, `board_move_card`. The first argument of a
  tool on one artifact is `room_id`, the artifact's id.
- **Common verbs.** Every kind has `<kind>_list` (the artifacts the caller
  may open, paged: `space`, `offset`, `limit`; names and spaces, no content),
  `<kind>_read` (the whole artifact in its smallest useful form, paged where
  it can be long) and `<kind>_get_presence` (who has it open and where they
  are). The edits are the kind's own, one tool per operation of the editor.
- **Results.** Structured: a dictionary, never a sentence to parse. A write
  answers what a read of the changed part would, so no read follows it.
- **Hints.** Every tool says a title, a description and the four hints
  (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`
  false). A host prices and gates a tool by them: a read tool is a read, any
  other a write.
- **Who did it.** An edit is made as the caller. A comment's author is the
  caller of the tool, never an argument.

## The room is the seam

A tool never reads or writes a file. It joins the artifact's room, the Loro
document its editors share, as one more peer, and an edit is one small
operation in that room: the people who have the artifact open see it at once,
and nothing is downloaded, rewritten and uploaded. Who writes the artifact's
file is the room's host, as for an edit made in the editor.

The frame is `loro-sync`'s (`loro_sync.mcp`): a `KindExtension` names its
kind, its toolset, its Loro model and its tools; a `Rooms` says where the
rooms are. One session per room and caller is kept between calls, so a second
call opens no connection.

```python
from loro_sync.kinds.deck import DeckModel
from loro_sync.mcp import KindExtension, discover_rooms
from loro_sync.protocol import KIND_DECK


class DecksExtension(KindExtension):
    kind = KIND_DECK
    toolset = "decks"
    plugin = "datalayer-decks"
    version = "1.0.0"
    model = DeckModel
    where = "the slide they are on"

    def tools(self):
        return (self.read_tool(), self.insert_slide_tool(), *self.shared())


def extension():
    return DecksExtension(discover_rooms())
```

`shared()` gives `<kind>_get_presence`, and `<kind>_list` when the rooms have
a catalogue.

The same tools then serve two places, which differ only in their `Rooms`:

| | Where the rooms are | Who may enter | `<kind>_list` |
| --- | --- | --- | --- |
| The package's local server (`decks server`) | its own room server, in the process | whoever reaches the local server | the files of its directory |
| A hosted server | behind a door that is asked with the caller's token | whom the door admits, with the access it says | what the service lists for the caller, in one request |

A host says its rooms once, with `use_rooms(rooms)` in its process or with
one function under the `loro_sync.mcp.rooms` entry point group. A hosted
server never opens a room with a key of its own: the door is asked as the
caller, so the service that keeps the artifacts decides who reads and who
writes.

## A page for a tool

A kind may show its artifact in the conversation, on a host of
[MCP Apps](/mcp-server/protocol-extensions) (the stable revision,
2026-01-26). Documents, decks, spreadsheets and boards do, each with one more
tool.

- **The tool.** `<kind>_show`, a read: `deck_show`, `document_show`,
  `spreadsheet_show`, `board_show`. It is not `<kind>_read`, whose result is
  written for a model: the result of `<kind>_show` is written for a page.
  `content` is one sentence (the model learns what was shown, not the
  artifact a second time) and `structuredContent` is what the page draws,
  with `query`, the arguments that ask for the same run again. A long
  artifact is shown by runs (`offset` and `limit`, or the kind's own: a
  sheet and a first row).
- **The page.** One resource, `ui://<entry point>/view.html`
  (`text/html;profile=mcp-app`), named by the tool (`ui=`, the
  `_meta.ui.resourceUri` of the listing). It is one HTML document with
  everything inline: the kind's script and stylesheet, built with the
  package and carried by its wheel (`datalayer_<package>/view/view.js`,
  `view.css`), and the lines that speak with the host. It declares no
  `csp` and no `permissions`, so a host gives it the most restrictive
  sandbox; the document carries the same policy itself
  (`default-src 'none'`, the two scripts named by their hashes, pictures
  from `data:` only).
- **What the page does.** It draws the result of the call that opened it.
  It may ask the host to call `<kind>_show` again (the next run, or a fresh
  read: Refresh) and to open a link (`ui/open-link`, `http`, `https` and
  `mailto` only). It calls no other tool, fetches nothing, holds no token
  and joins no room: what it shows is what the caller of the tool may read.
- **An artifact is data.** The page writes text as text and never as markup,
  follows no link by itself and runs nothing an artifact carries. What a
  kind cannot draw without running code is not sent to the page: a deck's
  own components are named, their source stays on the server.
- **The host.** The server must load the `mcp-apps` extension
  (`reactor_mcp_server.extensions.apps`), which serves the resource and
  lists the tool's page. A server that loads a kind with a page and not
  `mcp-apps` refuses to start. A client that has no MCP Apps still calls
  `<kind>_show` and reads its sentence.

The frame of the kinds that live in a room (`loro_sync.mcp`, from 2.5.1)
writes the document and the tool's declaration: a kind names the package
that ships its drawing (`view`), writes `<kind>_show` and its bundle, which
exposes `window.datalayerView = { render(root, data, host) }`.
