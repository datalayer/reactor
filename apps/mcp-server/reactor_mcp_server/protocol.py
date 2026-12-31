# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""What every MCP protocol extension needs from the host.

An MCP extension (tasks, events, skills, apps) is more than a method table: it
is advertised, it is negotiated per client, and some of it is decided by what
the server's tools declared. Three things live here, and each extension is
built on them rather than on the host's internals:

* :class:`ProtocolExtension` — what a plugin contributes at
  :data:`~reactor_mcp_server.points.PROTOCOL_EXTENSIONS`: its identifier, the
  SDK ``Extension`` it serves on a built server, and the few places it acts on
  what the host builds;
* :func:`client_supports` — whether the client of this request declared an
  extension, in either of the two forms the protocol has had;
* :class:`Principal` — who a request is from, which is what a task or an
  event is bound to. Never a connection: a server may run stateless HTTP, and
  the caller who polls a task is rarely on the connection that created it.

@module reactor_mcp_server.protocol
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Mapping, Optional

from mcp.types import CLIENT_CAPABILITIES_META_KEY

from reactor_mcp_server.tools import ToolSpec

if TYPE_CHECKING:  # pragma: no cover
    from mcp.server.extension import Extension
    from mcp.server.mcpserver import MCPServer
    from reactor import ContributionPoint

    from reactor_mcp_server.server import McpHost


# --- Negotiation -------------------------------------------------------------


def client_extensions(ctx: Any) -> Mapping[str, Any]:
    """The extensions the client of this request declared, with their settings.

    Both forms are read, and a caller never has to know which it was served:
    revision 2026-07-28 declares them on every request, in
    ``_meta["io.modelcontextprotocol/clientCapabilities"].extensions``;
    earlier revisions declare them once, in ``initialize``
    (``capabilities.extensions``). The SDK records either as the connection's
    capabilities; the request's own ``_meta`` is read as well, for a
    connection the SDK built without them.

    `ctx` is what a handler is given: the SDK's ``Context`` (a tool) or
    ``ServerRequestContext`` (an extension's method).
    """
    capabilities = getattr(ctx, "client_capabilities", None)
    if capabilities is None:
        session = getattr(ctx, "session", None)
        capabilities = getattr(session, "client_capabilities", None)
    declared = getattr(capabilities, "extensions", None)
    if declared:
        return declared
    meta = getattr(ctx, "meta", None)
    if meta is None:
        meta = getattr(getattr(ctx, "request_context", None), "meta", None)
    if isinstance(meta, Mapping):
        envelope = meta.get(CLIENT_CAPABILITIES_META_KEY)
        if isinstance(envelope, Mapping) and isinstance(envelope.get("extensions"), Mapping):
            return envelope["extensions"]
    return {}


def client_supports(ctx: Any, identifier: str) -> bool:
    """Whether the client of this request declared the extension `identifier`.

    The one question an extension asks before it answers in its own shape: a
    server never returns a task, an event or a page to a client that did not
    say it reads them.
    """
    return identifier in client_extensions(ctx)


def client_settings(ctx: Any, identifier: str) -> Optional[Mapping[str, Any]]:
    """The settings the client declared for `identifier`, or ``None`` when it
    did not declare the extension."""
    declared = client_extensions(ctx)
    if identifier not in declared:
        return None
    settings = declared[identifier]
    return settings if isinstance(settings, Mapping) else {}


# --- Who is calling ----------------------------------------------------------


@dataclass(frozen=True)
class Principal:
    """Who a request is from: what a task or an event belongs to.

    The subject and the client of the verified token
    (:func:`~reactor_mcp_server.oauth.current_access_token`) and the tenant of
    the server that served the request. Where nothing authenticates a caller
    — stdio, a server without OAuth — the three are empty and every caller is
    the same one, which is what such a server is.
    """

    subject: str = ""
    client_id: str = ""
    tenant: str = ""

    @property
    def key(self) -> str:
        """One string for the three, to index by."""
        return f"{self.tenant}\x1f{self.subject}\x1f{self.client_id}"


def current_principal(tenant: Optional[str] = None) -> Principal:
    """The principal of the request being served.

    Read from the verified token; `tenant` is the tenant of the server the
    request reached (an extension is built per tenant and knows its own).
    """
    from reactor_mcp_server.oauth import current_access_token  # noqa: PLC0415

    token = current_access_token()
    if token is None:
        return Principal(tenant=tenant or "")
    return Principal(
        subject=token.subject or "",
        client_id=token.client_id or "",
        tenant=tenant or "",
    )


# --- What a plugin contributes ----------------------------------------------


@dataclass(frozen=True)
class ProtocolBuild:
    """One server being built: what an extension may read to take its part.

    Everything an extension decides is decided here, once per built server —
    which tools are task-capable, which pages exist — so nothing is looked up
    while a request is served.
    """

    host: "McpHost"
    tenant_id: Optional[str]
    #: The tools of this server, with every extension of them applied.
    tools: tuple[ToolSpec, ...] = ()

    def values(self, point: "ContributionPoint[Any]") -> list[Any]:
        """What was contributed at `point`, as this server's tenant sees it."""
        return [
            item.value
            for item in self.host.platform.get_contributions(point, tenant_id=self.tenant_id)
        ]


class ProtocolExtension:
    """An MCP protocol extension, as a reactor plugin contributes it.

    Contributed at :data:`~reactor_mcp_server.points.PROTOCOL_EXTENSIONS`.
    Every method has a default, so an extension that only serves methods
    writes :meth:`extension` and nothing else.
    """

    #: The extension identifier (``io.modelcontextprotocol/tasks``).
    identifier: str = ""
    #: The :class:`~reactor_mcp_server.tools.ToolSpec` fields this extension
    #: honours (``"task"``, ``"ui"``). A tool that sets one on a host where no
    #: loaded extension honours it is refused at build, not silently served
    #: without it.
    tool_fields: frozenset[str] = frozenset()

    def tool(self, spec: ToolSpec, build: ProtocolBuild) -> ToolSpec:
        """A tool as this extension publishes it (its ``_meta`` stamped)."""
        return spec

    def extension(self, build: ProtocolBuild) -> Optional["Extension"]:
        """The SDK extension served on this server: its methods, its resources,
        its interception of ``tools/call``, the settings it advertises.
        ``None`` for an extension that serves nothing in the protocol."""
        return None

    def on_server(
        self, server: "MCPServer", build: ProtocolBuild, extension: Optional["Extension"]
    ) -> None:
        """Act on the built server, for what the SDK's extension cannot say.
        `extension` is what :meth:`extension` answered for this server."""

    def capabilities(self, build: ProtocolBuild) -> Mapping[str, Any]:
        """Capabilities advertised outside ``capabilities.extensions`` — the
        form a revision before extensions gave the feature. Added to the
        answer of ``initialize`` and to :meth:`McpHost.describe_protocol`."""
        return {}

    def protected_resource(self, resource: Any, build: ProtocolBuild) -> Any:
        """The OAuth protected resource as this extension publishes it."""
        return resource

    def card(self, build: ProtocolBuild) -> Mapping[str, Any]:
        """What the server card says of this extension before a client
        connects (``remotes[].extensionsInfo[identifier]``). Empty: nothing."""
        return {}

    def cards(self, build: ProtocolBuild) -> Mapping[str, Mapping[str, Any]]:
        """The same, by identifier: for an extension that publishes under
        more than its own (a grant each, for authorization)."""
        card = self.card(build)
        return {self.identifier: card} if card else {}


class _SdkExtension(ProtocolExtension):
    """An SDK ``Extension`` contributed as it is: served on every server."""

    def __init__(self, extension: "Extension") -> None:
        self._extension = extension
        self.identifier = extension.identifier

    def extension(self, build: ProtocolBuild) -> Optional["Extension"]:
        return self._extension


def as_protocol_extension(value: Any) -> ProtocolExtension:
    """A contribution of the point, as the host reads it."""
    from mcp.server.extension import Extension  # noqa: PLC0415

    if isinstance(value, ProtocolExtension):
        if not value.identifier:
            raise ValueError(f"{type(value).__name__} names no extension identifier")
        return value
    if isinstance(value, Extension):
        return _SdkExtension(value)
    raise ValueError(
        f"{value!r} was contributed as a protocol extension and is neither a "
        "ProtocolExtension nor the SDK's Extension"
    )
