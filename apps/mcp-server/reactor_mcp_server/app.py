# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""Serving the host over HTTP, with the URL deciding what is served.

One endpoint, many servers. A client connects to ``/mcp`` and gets the default
toolsets; a client that connects to ``/mcp?benchmarks`` gets those as well. The
selection is read per connection, the matching server is built once and kept,
and two clients asking for the same toolsets share it.

Why per connection rather than per call: MCP is a session. A client lists the
tools once at the start and works from that list, so a server that changed its
tools mid-session would have clients calling tools that are no longer there and
never seeing the ones that are. The URL is the one place a client states what
it wants *before* the session exists.

@module reactor_mcp_server.app
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import (
    Any,
    AsyncIterator,
    Awaitable,
    Callable,
    Iterable,
    Mapping,
    MutableMapping,
    Optional,
)

import anyio
from anyio.abc import TaskStatus

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route, request_response

from reactor_mcp_server.oauth import AUTHORIZATION
from reactor_mcp_server.points import ROUTES
from reactor_mcp_server.server import McpHost
from reactor_mcp_server.toolsets import (
    Selection,
    activation_key,
    selection_from_scope,
)

logger = logging.getLogger(__name__)

Scope = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[MutableMapping[str, Any]]]
Send = Callable[[MutableMapping[str, Any]], Awaitable[None]]


class ToolsetRouter:
    """The ASGI application in front of the built servers.

    It owns nothing but the routing decision: read the query, ask the host for
    the server that selection means, and hand the connection to it. The SDK's
    own streamable-HTTP application does the protocol.

    The one piece of bookkeeping it does keep is each application's
    **lifespan**. The SDK's app starts its session manager there, and a
    sub-application's lifespan is not run by the application that routes to
    it — so an app served without one answers every request with "Task group
    is not initialized", which reads like a bug in the protocol rather than a
    missing startup.

    Each lifespan runs in a **task of its own**, started the first time that
    set of toolsets is asked for and kept until shutdown. Not opened inline
    in the request that first asked for it: a lifespan is an async context
    holding cancel scopes, and a scope entered in one task and left in
    another is an error anyio raises at the end — "Attempted to exit cancel
    scope in a different task than it was entered in", on shutdown, after the
    work is done and where nobody is looking for it.
    """

    def __init__(
        self,
        host: McpHost,
        *,
        path: str = "/mcp",
        app_options: Optional[dict[str, Any]] = None,
        tenant_resolver: Optional[Callable[[Scope], Optional[str]]] = None,
        default_selection: Optional[Selection] = None,
        ignore_query_keys: Iterable[str] = (),
    ) -> None:
        self._host = host
        self._path = path
        #: What a URL that names no toolset gets, when the deployment decides
        #: rather than each toolset's own `default` — one process serving
        #: `earthdata` to `/mcp` though the extension ships opt-in.
        self._default_selection = default_selection
        #: Query keys the deployment reads for something else, never names.
        self._ignore_query_keys = frozenset(ignore_query_keys)
        #: Which tenant a connection belongs to, read from its scope (a header,
        #: a path, an authenticated principal). None: one tenant, everybody.
        self._tenant_resolver = tenant_resolver
        #: The host revision the applications were made from.
        self._revision = host.revision
        # What the SDK's application is built with, beside the path: whether
        # sessions are issued, how large a request may be, what the transport
        # allows. They are the deployment's answers rather than this router's,
        # and every selection is served with the same ones — a client that
        # asked for another toolset did not ask for another transport.
        self._app_options = dict(app_options or {})
        #: Set by `create_mcp_app` for a host with OAuth: a request is then
        #: served only with what its guard established (`oauth.AUTHORIZATION`).
        self.requires_authorization = False
        self._apps: dict[str, Any] = {}
        self._tasks: Any = None
        self._closing: anyio.Event | None = None
        self._lock = asyncio.Lock()

    @property
    def host(self) -> McpHost:
        return self._host

    def selection_of(self, scope: Scope) -> Selection:
        """The toolsets this request asks for, as this deployment reads it."""
        selection = selection_from_scope(scope, ignore=self._ignore_query_keys)
        if selection.is_empty and self._default_selection is not None:
            return self._default_selection
        return selection

    async def start(self) -> None:
        """Open the scope the applications' lifespans live in.

        Entered and left in the same task — this one, the application's own
        lifespan — while each served application's lifespan runs in a child
        of it.
        """
        if self._tasks is None:
            self._closing = anyio.Event()
            self._tasks = anyio.create_task_group()
            await self._tasks.__aenter__()

    async def stop(self) -> None:
        """Close every lifespan this router started, and wait for it."""
        tasks, self._tasks = self._tasks, None
        closing, self._closing = self._closing, None
        self._apps.clear()
        if closing is not None:
            closing.set()
        if tasks is not None:
            await tasks.__aexit__(None, None, None)

    async def _serve(
        self, app: Any, *, task_status: "TaskStatus[None]"
    ) -> None:
        """Run one application's lifespan until this router is stopped.

        The task reports itself started once the lifespan is open, so the
        request that asked for this application waits for its session manager
        rather than racing it — and a lifespan that fails to start fails
        *there*, in the request, instead of leaving it waiting.
        """
        assert self._closing is not None
        async with app.router.lifespan_context(app):
            task_status.started()
            await self._closing.wait()

    async def app_for(self, key: str, built: Any) -> Any:
        """The SDK application serving this set of toolsets, started once.

        Keyed on the toolsets rather than on the query string: `?a&b` and
        `?b&a` are one server, and so are `?a` and `?toolsets=a`.

        Built for the path this router serves, and reached with the path the
        client sent. Mounting it instead would strip the prefix and redirect
        `/mcp` to `/mcp/` — which a client posting JSON-RPC does not follow,
        so the session never starts and the endpoint looks broken rather than
        misrouted.
        """
        self._refresh()
        existing = self._apps.get(key)
        if existing is not None:
            return existing
        async with self._lock:
            self._refresh()
            existing = self._apps.get(key)
            if existing is not None:
                return existing
            await self.start()
            app = built.server.streamable_http_app(
                streamable_http_path=self._path, **self._app_options
            )
            assert self._tasks is not None
            await self._tasks.start(self._serve, app)
            self._apps[key] = app
            return app

    def _refresh(self) -> None:
        """Forget the applications made from servers the host has since
        rebuilt — an extension added, its cache dropped. The ones in use keep
        serving the sessions they have; new connections get new ones."""
        if self._revision != self._host.revision:
            self._apps.clear()
            self._revision = self._host.revision

    def tenant_of(self, scope: Scope) -> Optional[str]:
        return self._tenant_resolver(scope) if self._tenant_resolver else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # pragma: no cover - websockets are not served
            raise RuntimeError(f"{type(self).__name__} serves HTTP only")
        selection = self.selection_of(scope)
        tenant = self.tenant_of(scope)
        built = self._host.build(selection, tenant_id=tenant)
        if self.requires_authorization:
            # Authorized against the server it is about to be served by, not
            # against one built while the request was still being read.
            established = (scope.get("state") or {}).get(AUTHORIZATION)
            if established is None:
                raise RuntimeError(
                    "This router serves a host with OAuth and was reached past its "
                    "guard: nothing established who is calling"
                )
            refusal = established.refusal(self._host.scopes_of(built, tenant))
            if refusal is not None:
                await refusal(send)
                return
        if built.unknown:
            # Named but not declared. Served anyway — a stale name in an
            # agent's configuration should not take the connection down — and
            # logged, because it is also how a client finds out it is asking
            # for something that no longer exists.
            logger.warning(
                "MCP client asked for unknown toolsets: %s",
                ", ".join(sorted(built.unknown)),
            )
        key = activation_key(built.toolsets)
        if tenant is not None:
            key = f"{tenant}\x1f{key}"
        app = await self.app_for(key, built)
        await app(scope, receive, send)


def create_mcp_app(
    host: McpHost,
    *,
    path: str = "/mcp",
    healthz: Optional[str] = "/healthz",
    toolsets_route: Optional[str] = "/toolsets",
    app_options: Optional[dict[str, Any]] = None,
    tenant_resolver: Optional[Callable[[Scope], Optional[str]]] = None,
    default_selection: Optional[Selection] = None,
    ignore_query_keys: Iterable[str] = (),
    public_toolsets: bool = False,
    cors: Optional[Mapping[str, Any]] = None,
) -> Starlette:
    """An application serving `host` at `path`.

    Two routes come with it, both answering questions a hosted endpoint is
    asked constantly:

    * ``/healthz`` — whether the process is up, without opening a session;
    * ``/toolsets`` — what this deployment offers and what a URL would
      activate, so a client can be *told* which name to put in its URL rather
      than being sent to read the deployment's source.

    `default_selection` is what a URL naming no toolset gets, in place of each
    toolset's own `default`. `ignore_query_keys` are query keys this
    deployment reads for something else, so they are never taken for names.

    A host that was given OAuth (:mod:`reactor_mcp_server.oauth`) is served
    as a protected resource: the protected-resource document at its
    well-known paths, a bearer token verified and required for `path` and
    everything else the servers answer, the scopes a tool declares required on
    its calls, and the challenge on every ``401``. ``/healthz`` and the
    document stay open; ``/toolsets`` needs a token too unless
    `public_toolsets` says it describes nothing private. What was contributed
    is read here, once: an extension held back by an activation event
    contributes its OAuth too late to be served.

    Routes the plugins contributed
    (:data:`~reactor_mcp_server.points.ROUTES`, a server card) are served
    open, before the endpoint.

    `cors` is for a deployment browsers call: the options of Starlette's
    ``CORSMiddleware`` (``allow_origins`` at least; the protocol's methods
    and any request header are allowed unless it says otherwise), applied
    **outside** everything else — so a preflight, which carries no token, is
    answered rather than challenged, and a ``401`` reaches the page with its
    CORS headers and a ``WWW-Authenticate`` it may read. CORS configured on
    the servers themselves (a ``server_factory``) sits behind the bearer
    guard and answers neither.
    """
    oauth = host.oauth()
    # What was declared and cannot be served — a task tool without the tasks
    # extension — stops the deployment here, not at its first request.
    host.check()
    router = ToolsetRouter(
        host,
        path=path,
        app_options=app_options,
        tenant_resolver=tenant_resolver,
        default_selection=default_selection,
        ignore_query_keys=ignore_query_keys,
    )

    async def toolsets(request: Request) -> JSONResponse:
        return JSONResponse(
            host.describe(
                router.selection_of(request.scope),
                tenant_id=router.tenant_of(request.scope),
            )
        )

    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"success": True, "service": host.name})

    routes: list[Any] = []
    served: Any = router
    middleware: list[Any] = []
    if healthz:
        routes.append(Route(healthz, health, methods=["GET"]))
    if oauth is not None:
        from reactor_mcp_server.oauth import (  # noqa: PLC0415
            ChallengeMiddleware,
            RequireBearer,
        )

        def declared_scopes(scope: Scope) -> dict[str, tuple[str, ...]]:
            return host.declared_scopes(router.selection_of(scope), router.tenant_of(scope))

        routes.extend(oauth.resource.routes())
        middleware = oauth.middleware()
        router.requires_authorization = True
        served = ChallengeMiddleware(
            RequireBearer(router, oauth, declared_scopes=declared_scopes), oauth.resource
        )
    # What the plugins serve beside the endpoint (a server card): open, as
    # the documents a client reads before it has a token are.
    for contribution in host.platform.get_contributions(ROUTES):
        routes.extend(contribution.value(host, path))
    if toolsets_route:
        described: Any = toolsets
        if oauth is not None and not public_toolsets:
            described = RequireBearer(request_response(toolsets), oauth)
        routes.append(Route(toolsets_route, described, methods=["GET"]))
    # Last, and mounted at the root so the path reaches the SDK's application
    # exactly as the client sent it. The routes above are matched first.
    routes.append(Mount("", app=served))

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        await router.start()
        try:
            yield
        finally:
            await router.stop()

    if cors is not None:
        exposed = dict.fromkeys(
            ("WWW-Authenticate", "Mcp-Session-Id", *(cors.get("expose_headers") or ()))
        )
        # First, so outermost: before the authentication and the guard.
        options = {
            # What the protocol uses, unless the deployment says otherwise:
            # Starlette's own default allows GET alone and no request header.
            "allow_methods": ["GET", "POST", "DELETE", "OPTIONS"],
            "allow_headers": ["*"],
            **dict(cors),
            "expose_headers": list(exposed),
        }
        middleware = [Middleware(CORSMiddleware, **options), *middleware]
    app = Starlette(routes=routes, middleware=middleware, lifespan=lifespan)
    app.state.mcp_host = host
    app.state.mcp_oauth = oauth
    return app
