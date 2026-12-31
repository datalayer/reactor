<!--
  Copyright (c) 2026-Present Datalayer, Inc.

  BSD 3-Clause License
-->

# Changelog

What changed in `reactor_mcp_server`, newest first.

## 1.5.17

### A short call of an optional tool answers inline

- To a client that declared the tasks extension (revision 2026-07-28), a
  call of a `task="optional"` tool is started and, when it ends within
  `TaskSettings.inline_seconds` (5 seconds by default), answers the plain
  result: no task is created and none is visible. Before, every such call
  answered a task, however short.
- A call still running at the bound answers a task whose work is the call
  already running: nothing restarts, and what the handler said in the
  meantime (`Task.status`, `Task.partial`, `Task.bind`, `Task.on_cancel`) is
  the task's. A request cancelled before the bound stops the call.
- A task at once, as before: a `task="required"` tool, a call carrying an
  idempotency key, a handler that asks for input (`Task.require_input`) or
  ends early (`Task.complete`, `Task.fail`), and every call when the server
  sets `inline_seconds=0`. Specification 2025-11-25 is unchanged: a call
  that carries a `task` object answers a task.
- A server whose clients must always be answered a task sets
  `TaskSettings(inline_seconds=0)`.

## 1.5.16

### A new message of a status that stays is told

- A task that stays `working` and says something new (`Task.status`, or a
  record handed to `TasksProtocol.told` / `tasks.told`) is told to who
  follows it: `notifications/tasks` on a `subscriptions/listen` stream,
  `notifications/tasks/status` to a 2025-11-25 creator. Before, only the
  first message of a status was told, and a listener kept it until the
  task ended; `tasks/get` was right at every step.
- What is compared is the pair, status and status message: the same pair
  twice is told once, and an end is told once whatever is said after. A
  stream opened later is sent the state as it is, once.
- Nothing is read or written more for it.

## 1.5.15

### Events are pushed to a client that asks for it

- `events/stream` (revision 2026-07-28), the push delivery mode of the
  Events extension: `notifications/events/active`, `event`, `heartbeat` and
  `terminated`, each carrying the request's id in
  `_meta["io.modelcontextprotocol/subscriptionId"]`, then the result as the
  last frame. The same `EventLog`, cursor, audience and `truncated` as
  `events/poll`; each event type lists `poll` and `push`.
- `publish` waits for the log and for no client: the occurrence is handed to
  a `Bus` and walks the streams of its event type only. A stream holds a
  bounded number of occurrences (`max_buffered_events`), reads the log from
  its cursor when it falls behind, and is ended when its client stops
  reading (`send_timeout_seconds`).
- `publish(..., actor=)`: who did it is never told of its own act, by poll or
  pushed (`Event.actor`).
- `end_subscriptions(principal, name=, arguments=, reason=)` ends the streams
  of a principal whose standing changed, on every replica. A stream also
  ends with the token that opened it.
- Bounds: `max_subscriptions_per_principal`, `max_subscriptions` (refused
  with `-32025`); `-32026` on an endpoint that answers JSON alone.
- `EVENT_BUSES` (`mcp.events.buses`): the bus a deployment with several
  replicas contributes. `Bus`, `MemoryBus` (`reactor_mcp_server.bus`).
- `EventPage.start`: where a truncated read started, for a log that knows.
- `EventSettings`: `push`, `heartbeat_ms`, `min_heartbeat_ms`,
  `max_heartbeat_ms`, `deliver_from_bus`, and the bounds above.

### A task's change of status is told

- The extension's shape: a `subscriptions/listen` stream that names
  `notifications.taskIds` is acknowledged with the tasks its caller holds
  and sent `notifications/tasks` (the task as `tasks/get` answers it) for
  the state each is in and for every change, until all ended.
- Specification 2025-11-25: the connection that created a task is sent
  `notifications/tasks/status`.
- `tasks/get` and `tasks/result` answer as they did.
  `TaskSettings(notifications=False)` tells nothing.
- `TASK_BUSES` (`mcp.tasks.buses`), `TasksProtocol.told(record)` and
  `tasks.told(record)` for a change made outside the extension.

### Asked by the first servers built on the extensions

- `TasksExtension` (was the private `_Tasks`, kept as a name): `store` is
  the store the host has now, `bind_store(store)` puts another in its place,
  `middleware` is what a server made by hand appends (`handshake_era` is
  kept as a name for it).
- `TASK_GUARDS` (`mcp.tasks.guards`): callables that decide whether the
  caller of a request holds a task record, on `tasks/get`, `tasks/result`,
  `tasks/update`, `tasks/cancel`, each entry of `tasks/list` and each
  notification.
- `Task.bind(external_id)` and `TaskRecord.external_id`: the record of the
  server's own a task stands for.
- `OnInitialize` is exported (was the private `_OnInitialize`, kept as a
  name).
