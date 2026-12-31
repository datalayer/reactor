# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""An MCP server inside a host that serves a page on this machine, for the page's agent.

A product host (``docs server``, ``decks server``, ``cells server``,
``jupyter-react server``) serves one page, and the agent beside that page runs
its loop in the page. :func:`include_local_mcp_server` puts a reactor MCP
server on that host, at ``/mcp`` of the same origin, built from the
extensions the host names — :class:`~reactor_mcp_server.files.FilesExtension`
for the folder it serves, and the product's own — and answers what the page
reads from the host's ``/config`` to connect its agent to it
(:func:`describe_local_mcp_server`).

The tools act as the person who started the host — they write files — so,
as the host's code sandbox, the server answers this machine only: the host
has to listen on a loopback interface, a request whose ``Host`` is not a
loopback name (a rebound DNS name) is refused, and so is one from a page of
another origin. There is no other authentication: what reaches it is the
person's own page on their own machine.

@module reactor_mcp_server.local
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Iterable
from urllib.parse import urlsplit

from starlette.responses import JSONResponse

from reactor_mcp_server.app import create_mcp_app
from reactor_mcp_server.extension import McpExtension
from reactor_mcp_server.server import McpHost, build_host

#: Where a host serves its MCP server.
LOCAL_MCP_PATH = "/mcp"


def is_loopback(host: str) -> bool:
    """Whether ``host`` is an interface (or a name of one) only this machine reaches."""
    import ipaddress  # noqa: PLC0415

    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


class LocalMcpUnavailable(RuntimeError):
    """The host cannot serve its MCP server; the message says why."""


def local_refusal(host_header: str | None, origin: str | None, scheme: str = "http") -> str | None:
    """Why a request to the local MCP server is refused, if it is.

    ``scheme`` is the one the request came in on. An origin is a scheme, a
    host and a port: ``Origin`` has to be this host's in all three.
    """
    hostname = urlsplit(f"//{host_header}").hostname if host_header else None
    if not hostname or not is_loopback(hostname):
        return "The MCP server answers this machine only."
    if origin is not None:
        asked = urlsplit(origin)
        if asked.scheme.lower() != scheme.lower() or asked.netloc.lower() != (host_header or "").lower():
            return "The MCP server answers this host's own page only."
    return None


class _LocalMcpDispatch:
    """In front of the host: what is under ``path`` goes to the MCP application, guarded."""

    def __init__(self, app: Any, mcp_app: Any, path: str) -> None:
        self.app = app
        self.mcp_app = mcp_app
        self.path = path

    def _ours(self, path: str) -> bool:
        return path == self.path or path.startswith(f"{self.path}/")

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or not self._ours(scope.get("path", "")):
            await self.app(scope, receive, send)
            return
        headers = {key.decode("latin-1").lower(): value.decode("latin-1") for key, value in scope.get("headers", [])}
        why = local_refusal(headers.get("host"), headers.get("origin"), scope.get("scheme", "http"))
        if why is not None:
            await JSONResponse({"detail": why}, status_code=403)(scope, receive, send)
            return
        await self.mcp_app(scope, receive, send)


def include_local_mcp_server(
    app: Any,
    extensions: Iterable[McpExtension],
    *,
    name: str,
    instructions: str = "",
    path: str = LOCAL_MCP_PATH,
) -> McpHost:
    """Serve an MCP server of ``extensions`` at ``path`` of ``app``, for its own page.

    ``app`` is the host's FastAPI (or Starlette) application, not serving
    yet: the MCP server's sessions are opened and closed with its lifespan,
    and its requests are dispatched before the host's routes (a UI
    catch-all included). ``/toolsets`` is answered under ``path``. Answers
    the MCP host, kept on ``app.state.mcp_host``.
    """
    host = build_host(list(extensions), name=name, instructions=instructions)
    mcp_app = create_mcp_app(
        host,
        path=path,
        healthz=None,
        toolsets_route=f"{path}/toolsets",
    )
    previous = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application: Any) -> AsyncIterator[Any]:
        # The MCP application's lifespan opens the task group its sessions
        # run in: in the host's own, so they are opened and closed in one task.
        # The host was started when it was built: it is stopped here, after
        # the transport, whether the application ran or failed to start, so
        # each extension's ``on_stop`` runs.
        try:
            async with previous(application) as state:
                async with mcp_app.router.lifespan_context(mcp_app):
                    yield state
        finally:
            host.stop()

    app.router.lifespan_context = lifespan
    app.add_middleware(_LocalMcpDispatch, mcp_app=mcp_app, path=path)
    app.state.mcp_host = host
    return host


def describe_local_mcp_server(host: McpHost, *, path: str = LOCAL_MCP_PATH) -> dict[str, Any]:
    """What a host's ``/config`` says of its MCP server, for the page's agent to connect to it."""
    built = host.build()
    return {
        "url": path,
        "name": host.name,
        "toolsets": sorted(built.toolsets),
        "tools": sorted(built.tool_names),
    }


def local_mcp_line(host: McpHost, origin: str, *, path: str = LOCAL_MCP_PATH) -> str:
    """The line a ``server`` command prints of its agent's MCP server: where it is, and its tools."""
    described = describe_local_mcp_server(host, path=path)
    return f"The agent's MCP server: {origin.rstrip('/')}{path} (tools: {', '.join(described['tools'])})"


def require_loopback(interface: str) -> None:
    """Refuse to serve the local MCP server on an interface other machines reach.

    :raises LocalMcpUnavailable: with the reason, and what to do.
    """
    if not is_loopback(interface):
        raise LocalMcpUnavailable(
            "The agent's MCP server reads and writes your files, so it is served on a loopback "
            f"interface only, and {interface} is not one: serve on 127.0.0.1 (the default) or localhost."
        )
