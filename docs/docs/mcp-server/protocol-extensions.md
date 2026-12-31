---
sidebar_position: 7
title: MCP Extensions
---

# MCP Extensions

The base server speaks plain MCP. What goes beyond it — tasks, events,
skills, pages, the server card — is an **MCP extension**, and each one ships
as a **reactor Extension**: a group of Plugins with their manifests, that a
host loads or does not. An extension opens **Contribution Points**; a
server's own plugins declare **Contributions** to them, and write none of the
protocol.

| MCP extension | Reactor Extension (entry point) | Its Plugin | Its Contribution Points | A server contributes |
| --- | --- | --- | --- | --- |
| Tasks `io.modelcontextprotocol/tasks` | `mcp-tasks` (`extensions.tasks`) | `TasksPlugin` | `mcp.tasks.stores` (`TASK_STORES`) | `@tool(task=…)`, a `TaskStore` |
| Events `io.modelcontextprotocol/events` | `mcp-events` (`extensions.events`) | `EventsPlugin` | `mcp.events.types` (`EVENT_TYPES`), `mcp.events.logs` (`EVENT_LOGS`) | `EventType`, an `EventLog` |
| Skills `io.modelcontextprotocol/skills` | `mcp-skills` (`extensions.skills`) | `SkillsPlugin` | `mcp.skills.sources` (`SKILLS`) | a directory, a `SkillDefinition` |
| MCP Apps `io.modelcontextprotocol/ui` | `mcp-apps` (`extensions.apps`) | `AppsPlugin` | `mcp.ui.resources` (`UI_RESOURCES`) | `@tool(ui=…)`, `UiResource` |
| Authorization metadata | `mcp-authorization` (`extensions.authorization`) | `AuthorizationPlugin` | `mcp.authorization.grants` (`GRANTS`) | `Grant` |
| Discovery (server card) | `mcp-discovery` (`extensions.discovery`) | `DiscoveryPlugin` | — (reads the others) | `ServerCard` |

Each protocol plugin contributes to the core point `mcp.protocol.extensions`
and is held back by the Activation Event `onContributionPoint:mcp.protocol.extensions`
(`on_protocol()`): it wakes when a host first reads what it speaks. The
discovery plugin is eager and contributes a route at `mcp.http.routes`.

**Turning one on.** By name, like any extension — `--extension mcp-tasks`,
`REACTOR_MCP_EXTENSIONS=notes,mcp-tasks,mcp-events`,
`load_extensions(["notes", "mcp-tasks"])` — or in code, with its settings:

```python
from reactor_mcp_server import build_host
from reactor_mcp_server.extensions import apps, authorization, discovery, events, skills, tasks

host = build_host([
    Platform(),                       # your plugin: tools and contributions
    tasks.extension(),
    events.extension(),
    skills.extension(),
    apps.extension(),
    authorization.extension(),
    discovery.extension(discovery.ServerCard(name="com.example/platform", version="1.0.0")),
])
```

`load_extensions()` with no names loads every installed extension, these six
included. A host that loads none of them serves plain MCP. What was declared
is served or refused: a `@tool(task=…)` or `@tool(ui=…)` on a host without the
extension that honours it, or a contribution at a point no loaded plugin
opened, stops `create_mcp_app` (and `McpHost.build`) with the reason.

A client that did not declare an extension gets plain behaviour: the same
tools, called and answered as ever. A handler asks with
`client_supports(ctx, identifier)`, which reads both the `initialize`
capabilities of an earlier revision and the per-request declaration of
revision 2026-07-28. Nothing is bound to a connection: a task and an event
belong to a `Principal` — the subject, client and tenant of the verified
token — so they are found again from any request, on a server without
sessions.

## Tasks

A call whose answer outlives its request. `task="optional"` gives a task to a
client that speaks tasks and the plain call to any other; `task="required"`
is only ever a task.

```python
from reactor_mcp_server import McpExtension, tool
from reactor_mcp_server.extensions.tasks import current_task


class Training(McpExtension):
    @tool(task="optional")
    async def train(self, dataset: str) -> str:
        """Train a model."""
        task = current_task()              # None for a plain call
        if task is not None:
            await task.status("loading the dataset")
            task.on_cancel(self.stop_training)
            answer = await task.require_input(
                {"go": {"method": "elicitation/create", "params": {"message": "Use the GPU?"}}}
            )
        return "trained"
```

Returning completes the task and raising fails it; `task.partial(result)`
keeps what a cancelled task still answers, `task.complete(...)` and
`task.fail(...)` end it early, `task.cancelled` and `task.wait_cancelled()`
observe a cancellation. Both shapes are served: the extension (the client
declares it, the result is `resultType: "task"`, then `tasks/get`,
`tasks/update`, `tasks/cancel`) and specification 2025-11-25 (the client
sends a `task` object, then `tasks/get`, `tasks/result`, `tasks/list`,
`tasks/cancel`; `execution.taskSupport` is listed on the tool). A task is
its creator's: the same subject, client and tenant, still holding the tool's
scopes. Anybody else is answered as for a task that does not exist.
`require_input(..., who=Principal(...))` lets one more principal read and
answer while the task waits. Tasks are kept in the process
(`MemoryTaskStore`, bounded per owner); a deployment with several processes
contributes its own `TaskStore` at `TASK_STORES`. A retried call carrying the
same `_meta["io.datalayer/idempotency-key"]` is answered with the task it
already made. Status is read by polling: no task notification is sent.

## Events

What happened while nobody was asking, read with a cursor the client keeps.

```python
from reactor_mcp_server import McpExtension, Principal
from reactor_mcp_server.extensions.events import EVENT_TYPES, EventType, publish


class Sessions(McpExtension):
    def contributions(self):
        return [(EVENT_TYPES, EventType(
            name="session.message",
            description="A message was written in a session",
            schema={"type": "object", "properties": {"session": {"type": "string"}}},
            scopes=("sessions:read",),
        ))]


await publish(
    "session.message",
    {"session": "s1", "from": "ada"},
    audience=[Principal(subject=member) for member in members],   # or EVERYONE
)
```

`events/list` describes the types a caller's scopes allow; `events/poll`
answers the occurrences since a cursor — `{eventId, name, timestamp, data,
cursor}` — that the caller is in the audience of, with `hasMore`,
`nextPollMs`, and `truncated: true` when the cursor could not be resumed. A
poll without a cursor starts from now. Occurrences are kept in the process
(`MemoryEventLog`: the last 10 000, a read examines a bounded stretch); a
deployment contributes its own `EventLog` (`append`, `read`) at `EVENT_LOGS`.
Delivery is poll: `events/stream` and `events/subscribe` (webhooks) are not
served, and each type lists `poll` as its one delivery mode.

## Skills

Instructions an agent loads when it needs them. Needs
`pip install "reactor_mcp_server[skills]"`.

```python
from pathlib import Path
from reactor_mcp_server.extensions.skills import SKILLS, SkillDefinition


class Team(McpExtension):
    def contributions(self):
        return [
            (SKILLS, Path(__file__).parent / "skills"),      # folders with a SKILL.md
            (SKILLS, SkillDefinition(
                name="handover",
                description="Hand a session over to another agent",
                instructions="Say what is done and what is left.",
            )),
        ]
```

The sources are read once, when a server is built, and served by the SDK's
own extension: `skills/list` and `skills/get` (each skill's `SKILL.md` URI,
its frontmatter, its files with their SHA-256 digest and size),
`resources/read` for a file (`skill://handover/SKILL.md`) and
`resources/directory/read`.

## MCP Apps

A page a host renders for a tool.

```python
from reactor_mcp_server.extensions.apps import UI_RESOURCES, UiResource, client_supports_ui


class Teams(McpExtension):
    def contributions(self):
        return [(UI_RESOURCES, UiResource("ui://teams/join.html", JOIN_HTML, prefers_border=True))]

    @tool(ui="ui://teams/join.html")
    async def join_team(self, team: str) -> str:
        """Join a team."""
        return f"Joined {team}"            # what a client without pages shows
```

The page is served as `text/html;profile=mcp-app` with its `_meta.ui` (`csp`,
`permissions`, `domain`, `prefersBorder`), and the tool is listed with
`_meta.ui.resourceUri`. A tool with a page still answers meaningful text;
`client_supports_ui(ctx)` says whether this client renders pages. A tool
naming a page nobody contributed is refused when the server is built.

## Authorization metadata

The ways a client may obtain a token, published by discovery. Metadata only:
the authorization server issues the tokens.

```python
from reactor_mcp_server.extensions.authorization import CLIENT_CREDENTIALS, ENTERPRISE_MANAGED, GRANTS


class Platform(McpExtension):
    def contributions(self):
        return [(GRANTS, CLIENT_CREDENTIALS), (GRANTS, ENTERPRISE_MANAGED)]
```

`CLIENT_CREDENTIALS` (`io.modelcontextprotocol/oauth-client-credentials`) is
a client signing in as itself; `ENTERPRISE_MANAGED` (grant profile
`urn:ietf:params:oauth:grant-profile:id-jag`) is access decided by an
organization's identity provider. A `Grant` of your own names its
`grant_type` or `profile`.

## Discovery

`McpHost.describe_protocol()` answers what a server speaks — `capabilities`
(what `server/discover` and `initialize` answer), `extensions`,
`extensionsInfo`, `protocolVersions` — from the contributions, and
`describe_extensions()` the same extensions without building a server. With
`mcp-discovery` loaded, `create_mcp_app` serves the server card from it:

```
GET /mcp/server-card        application/mcp-server-card+json
```

The card names the server (`ServerCard(name="namespace/name", version=…)`),
its URL, the revisions it speaks and each extension's settings
(`remotes[].extensionsInfo`). It is open, like the OAuth documents, and
answering it wakes nothing.

## An extension of your own

A protocol extension is a `ProtocolExtension` contributed by a plugin
(`McpExtension.protocol_extensions()`): `extension(build)` answers the SDK
`Extension` put on each built server, `tool(spec, build)` rewrites a tool it
honours, `cards(build)` is what discovery publishes. A bare SDK `Extension`
is accepted as is. A `server_factory` is given the extensions and passes them
on: `MCPServer(name=name, instructions=instructions, extensions=extensions)`.
