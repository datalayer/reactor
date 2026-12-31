<!--
  Copyright (c) 2026-Present Datalayer, Inc.

  BSD 3-Clause License
-->

[![Datalayer](https://images.datalayer.io/legacy/datalayer-25.svg)](https://datalayer.ai)

# Reactor MCP Server

An extensible [MCP](https://modelcontextprotocol.io) server built on
[Reactor](https://github.com/datalayer/reactor). Three ideas, and the rest
follows from them.

## A tool is a contribution

An extension does not reach into a server and register a function on it. It
*offers* a tool at a contribution point, and the host builds a server from what
has been offered:

```python
from reactor import PluginManifest
from reactor_mcp_server import McpExtension, tool

class Sandboxes(McpExtension):
    def manifest(self) -> PluginManifest:
        return PluginManifest(name="sandboxes", version="1.0.0")

    @tool(title="Launch Sandbox")
    async def launch_sandbox(self, sandbox_name: str, variant: str = "eval") -> dict:
        """Launch a sandbox for this session to run code in."""
        return await launch(sandbox_name, variant)
```

Offering rather than registering is what makes the next part possible — and it
means what a server is made of can be read, listed and drawn before one is
built.

## A contribution can be extended

An extension may narrow, wrap or re-describe a tool **another** extension
offered:

```python
class DatalayerSandboxes(McpExtension):
    def manifest(self) -> PluginManifest:
        return PluginManifest(name="sandboxes-datalayer", version="1.0.0")

    def tool_extensions(self):
        def on_datalayer(handler):
            async def narrowed(sandbox_name: str, environment: str = "ai-env") -> dict:
                return await handler(sandbox_name, variant="datalayer")
            return narrowed

        return (("launch_sandbox", ToolExtension(
            wrap=on_datalayer,
            description="Launch a sandbox on Datalayer.",
        )),)
```

Without this, an extension that wants to narrow somebody else's tool has one
lever: register a tool of the same name and hope to load second, because the
SDK keeps the first registration. That makes the outcome depend on the order
two distributions happened to be installed in — it works where the entry point
names sort the right way and silently does nothing where they do not.
Extensions are applied by name, in a declared order, on every machine.

## The URL decides what is served

Tools belong to named toolsets, and a client says which ones it wants in the
URL it connects to:

| URL | What the client gets |
| --- | --- |
| `https://mcp.example.com/mcp` | every toolset that is on by default |
| `https://mcp.example.com/mcp?benchmarks` | the defaults, and `benchmarks` |
| `https://mcp.example.com/mcp?contents,library` | the defaults, and both named sets |
| `https://mcp.example.com/mcp?toolsets=spaces,library` | the defaults, and those two |
| `https://mcp.example.com/mcp?only=spaces` | `spaces` alone, plus the always-on toolsets |
| `https://mcp.example.com/mcp?without=sandboxes` | the defaults, less that one |

A toolset that is `default=False` costs a client that did not ask for it
nothing: the extension offering it declares
`activation_events=[on_toolset("benchmarks")]` and is not registered at all
until a URL names it.

`GET /toolsets` answers what a deployment offers and what a given URL would
activate, so a client can be told which name to put in its URL.

## Running it

Python 3.11 or later, as the MCP SDK it is built on (`mcp>=2.4.1`) requires.

```bash
pip install reactor_mcp_server
reactor-mcp-server --port 4040
```

Every extension installed on the `reactor.mcp.extensions` entry-point group is
discovered, started as a reactor plugin, and served. A deployment adds a
toolset by installing a distribution:

```toml
[project.entry-points."reactor.mcp.extensions"]
sandboxes = "my_package:SandboxesExtension"
```

`REACTOR_MCP_EXTENSIONS=a,b` narrows discovery to the names it lists, which is
what makes a tool list reproducible on a machine that happens to carry an extra
extension.

## In a server of your own

```python
from reactor_mcp_server import build_host, create_mcp_app, load_extensions

host = build_host(load_extensions())
app = create_mcp_app(host, path="/mcp")
```

`McpHost` owns the reactor platform, so activation events, enablement,
per-tenant scoping and disposal work as they do for any other reactor plugin,
and a server is built once per distinct set of toolsets and shared.

## Files, beside a page

`FilesExtension(root)` offers `list_files`, `read_file` and `write_file` on
the files under one folder (no delete); a path that leads outside it — `..`,
an absolute path elsewhere, a symbolic link pointing away — is refused with
the reason. `include_local_mcp_server(app, extensions, name=...)` serves a
server of them at `/mcp` of a host that serves a page on the person's
machine, answering that machine's own page only, and
`describe_local_mcp_server(host)` is what the host's `/config` says of it, so
the page's agent connects to it. `datalayer docs server`, `datalayer decks
server`, `datalayer cells server` and `jupyter-react server` serve their
agent this way.

## OAuth

A host is made an OAuth 2.1 protected resource — the MCP authorization
specification — by one more extension:

```python
from reactor_mcp_server import JWTVerifier, OAuthExtension, ProtectedResource

resource = ProtectedResource(
    resource="https://mcp.example.com/mcp",
    authorization_servers=("https://auth.example.com",),
    scopes_supported=("notes:read", "notes:write"),
)
host = build_host([
    *load_extensions(),
    OAuthExtension(
        resource,
        verifier=JWTVerifier.for_resource(resource, jwks_uri="https://auth.example.com/jwks"),
    ),
])
```

`create_mcp_app` then serves the RFC 9728 document at
`/.well-known/oauth-protected-resource/mcp`, verifies the bearer token of
every request, and answers one without a usable token with the challenge that
starts a sign-in (`401`, `WWW-Authenticate: Bearer resource_metadata="…"`).
A tool or a toolset names the scopes it requires (`@tool(scopes=...)`,
`Toolset(scopes=...)`) and a token without them is answered `403`
`insufficient_scope`; a handler reads who is calling with
`current_access_token()`.

What the resource is, what verifies a token and any other way in are
contributions, like tools: a deployment's own verifier — its keys, its token
exchange — is a class with `verify_token`, and nothing about it lives in the
host. `JWTVerifier` (issuer, audience, expiry, a JWKS) needs
`pip install "reactor_mcp_server[oauth]"`; the same from the command line is
`--oauth-resource`, `--oauth-issuer` and `--oauth-jwks-uri`.

## MCP extensions

The base server speaks plain MCP. What goes beyond it — tasks, events,
skills, pages, the server card — is an **MCP extension**, and each one ships
as a **reactor Extension**: a group of Plugins with their manifests, that a
host loads or does not. An extension opens **Contribution Points**; a
server's own plugins declare **Contributions** to them, and write none of the
protocol.

| MCP extension | Reactor Extension (entry point) | Its Plugin | Its Contribution Points | A server contributes |
| --- | --- | --- | --- | --- |
| Tasks `io.modelcontextprotocol/tasks` | `mcp-tasks` (`extensions.tasks`) | `TasksPlugin` | `mcp.tasks.stores` (`TASK_STORES`), `mcp.tasks.buses` (`TASK_BUSES`), `mcp.tasks.guards` (`TASK_GUARDS`) | `@tool(task=…)`, a `TaskStore`, a `Bus`, a guard |
| Events `io.modelcontextprotocol/events` | `mcp-events` (`extensions.events`) | `EventsPlugin` | `mcp.events.types` (`EVENT_TYPES`), `mcp.events.logs` (`EVENT_LOGS`), `mcp.events.buses` (`EVENT_BUSES`) | `EventType`, an `EventLog`, a `Bus` |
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

### Tasks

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
already made.

**A short call answers inline.** To a client that declared the extension, a
call of a `task="optional"` tool that ends within
`TaskSettings.inline_seconds` (5 seconds unless the server says otherwise)
answers the plain result: no task is created. A call still running at the
bound answers a task, and the work it started goes on as that task — nothing
runs twice. A `task="required"` tool, a call carrying an idempotency key, and
a handler that asks for input or ends its task early are tasks at once.
`tasks.extension(TaskSettings(inline_seconds=0))` makes every call of an
optional tool a task at once. Specification 2025-11-25 has no such window: a
call that carries a `task` object is answered a task.

**A change of status is told to who follows the task**, beside the polling
that answers the same. In the extension's shape the creator opens a
`subscriptions/listen` stream that names its tasks and is sent the whole
task, as `tasks/get` answers it:

```json
{"method": "subscriptions/listen", "params": {"notifications": {"taskIds": ["tsk_…"]}}}
{"method": "notifications/subscriptions/acknowledged",
 "params": {"notifications": {"taskIds": ["tsk_…"]}, "_meta": {"io.modelcontextprotocol/subscriptionId": 7}}}
{"method": "notifications/tasks",
 "params": {"taskId": "tsk_…", "status": "completed", "result": {…}, "ttlMs": 900000,
            "createdAt": "…", "lastUpdatedAt": "…", "_meta": {"io.modelcontextprotocol/subscriptionId": 7}}}
```

The acknowledgement lists the tasks the caller holds (another's is left out,
as one that never was); the state each is in is sent at once, so nothing
between the call's answer and the listen is missed; the stream is closed
with its result once every task it follows has ended. In specification
2025-11-25 the connection that created a task is sent
`notifications/tasks/status` with the task as `tasks/get` writes it there.
A new message of a status that stays is a change too (`task.status(…)`
on a task still `working`): each is told once, and an end is told once.
Nobody waits for a client: a change is handed to a `Bus` and each stream
sends it in its own time, the latest state of a task only. A stream follows
64 tasks at most and a principal holds 16 of them (`TaskSettings`);
`TaskSettings(notifications=False)` tells nothing.

What a server built on the extension reaches for:

| | |
| --- | --- |
| `TasksExtension.store` | The store of a built server, **as the host has it now**: one contributed at `TASK_STORES` after the server was made is the one in use. `bind_store(store)` puts another in its place. |
| `TASK_GUARDS` | Callables `(record) -> bool` asked, after the owner and the tool's scopes, whether the caller of this request holds a task: on `tasks/get`, `tasks/result`, `tasks/update`, `tasks/cancel`, on each entry of `tasks/list` (the pages stay those of the whole list) and for each notification. A token narrowed to fewer scopes is refused there. |
| `await task.bind(external_id)` | Says which record of the server's own the task stands for — a message, a job; kept on the record (`TaskRecord.external_id`) where the server's store reads it. |
| `tasks.told(record)` | Tells who follows a task of a change made outside the extension (a store that reads a task's state from records of its own). |
| `TASK_BUSES` | With several replicas: a `Bus` that carries a change to the streams of every replica. |
| `extension.middleware` | What the host appends to each server it builds; a server made by hand appends it itself. |
| `OnInitialize(capabilities)` | The middleware that adds to the answer of `initialize` what a revision named outside `capabilities.extensions`. |

`tasks/list` is one server's: its cursor is a position in that server's list.

### Events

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
`actor=` names who did it: in the audience or not, it is never told of its
own act, by poll or pushed.

**Pushed, to a client that asks for it.** Each type lists `poll` and `push`,
and a client picks. `events/stream` is the poll with a wait in place of the
interval — the same log, cursor, audience and `truncated` — on a request
that stays open:

```json
{"id": 7, "method": "events/stream",
 "params": {"name": "session.message", "arguments": {…}, "cursor": "…", "maxAgeMs": 300000, "heartbeatMs": 15000}}
{"method": "notifications/events/active",
 "params": {"cursor": "…", "truncated": false, "heartbeatMs": 15000, "_meta": {"io.modelcontextprotocol/subscriptionId": 7}}}
{"method": "notifications/events/event",
 "params": {"eventId": "evt_…", "name": "session.message", "timestamp": "…", "data": {…}, "cursor": "…", "_meta": {…}}}
{"method": "notifications/events/heartbeat", "params": {"cursor": "…", "_meta": {…}}}
{"method": "notifications/events/terminated",
 "params": {"error": {"code": -32024, "message": "Forbidden", "data": {"reason": "Access revoked"}}, "_meta": {…}}}
{"id": 7, "result": {"resultType": "complete", "_meta": {"io.modelcontextprotocol/subscriptionId": 7}}}
```

Without a cursor a stream starts from now; with one it is sent what came
since, then each occurrence as it is published. A gap is said on the stream
(`active` again, `truncated: true`, the position it resumed from) and
delivery goes on. The client ends a subscription by closing the request
(streamable HTTP) or cancelling it (stdio); a stream that ended, however it
did, is opened again from the last cursor, on any replica. Refusals:
`-32023` unknown type, `-32024` scopes not held, `-32025` too many streams
(`data.limit: "subscriptions"`), `-32026` an endpoint that answers JSON
alone (`json_response`), `-32021` a client that did not declare the
extension. `EventSettings(push=False)` serves poll alone.

Designed so that nothing a client does holds a publisher:

- `publish` waits for the log and for nothing else. The occurrence is handed
  to a `Bus`, which never waits, and walks the streams of that event type
  only; each stream sends in a task of its own.
- A stream holds `max_buffered_events` (256) at most. One that falls behind
  holds none and reads the log from its cursor, as a poll would. One whose
  client stopped reading (a write longer than `send_timeout_seconds`) is
  ended, and the client resumes from its cursor.
- A principal holds `max_subscriptions_per_principal` streams (16), a
  process `max_subscriptions`.
- No loop reads the log to feed a stream: a stream waits for a publish, and
  for its heartbeat (30 s, a suggestion kept within 1 s and 60 s).

**When a principal's standing changes**, the server ends its streams:

```python
from reactor_mcp_server.extensions.events import end_subscriptions

end_subscriptions(Principal(subject=member), arguments={"session": uid}, reason="Left the team")
```

Each is told `notifications/events/terminated` and closed; opened again, it
is authorized again as any request is. A stream also ends, with no error,
with the token that opened it. Access is checked when a stream is opened
(the type's scopes) and for every occurrence (its audience).

**Several replicas.** A publish on one replica reaches the streams of
another through the bus: a deployment contributes one `Bus` (`publish`,
`subscribe`) at `EVENT_BUSES`, over a pub/sub of its own, carrying `Event`
and `Revocation` as plain data; `MemoryBus`, the default, is this process.
Its `publish` must not wait. A log whose order settles after the append
sets `EventSettings(deliver_from_bus=False)`: the bus then only wakes a
stream, which reads every occurrence from the log. Webhooks
(`events/subscribe`, `events/unsubscribe`) are not served.

### Skills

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

### MCP Apps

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

### Authorization metadata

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

### Discovery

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

### An extension of your own

A protocol extension is a `ProtocolExtension` contributed by a plugin
(`McpExtension.protocol_extensions()`): `extension(build)` answers the SDK
`Extension` put on each built server, `tool(spec, build)` rewrites a tool it
honours, `cards(build)` is what discovery publishes. A bare SDK `Extension`
is accepted as is. A `server_factory` is given the extensions and passes them
on: `MCPServer(name=name, instructions=instructions, extensions=extensions)`.

## License

BSD 3-Clause License.
