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

A tool may show its artifact in the conversation ([MCP Apps](/mcp-server/protocol-extensions)):
the package then serves its viewer as one self-contained `ui://` resource and
names it on `<kind>_read` (`ui=`). The page joins nothing by itself: it draws
the result of the tool that opened it.
