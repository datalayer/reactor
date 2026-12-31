# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""Building an MCP server out of what extensions offered.

The host side of the bargain: extensions offer tools, this reads the offers
and builds a server. Everything interesting happens here rather than in the
extensions — which toolsets are on, which extensions of a tool apply, what a
client ends up seeing — because that is the part that has to change per
request while the extensions stay the same.

@module reactor_mcp_server.server
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence, Union

from mcp.server.extension import Extension
from mcp.server.mcpserver import MCPServer
from mcp.types.version import HANDSHAKE_PROTOCOL_VERSIONS, MODERN_PROTOCOL_VERSIONS
from reactor import PluginPlatform, ReactorExtension

from reactor_mcp_server.extension import McpExtension, manifest_of, with_points
from reactor_mcp_server.points import (
    ADMISSIONS,
    PROMPTS,
    PROTECTED_RESOURCES,
    PROTOCOL_EXTENSIONS,
    RESOURCES,
    ROUTES,
    TOKEN_VERIFIERS,
    TOOLS,
    TOOLSETS,
    on_protocol,
    on_toolset,
)
from reactor_mcp_server.protocol import (
    ProtocolBuild,
    ProtocolExtension,
    as_protocol_extension,
)
from reactor_mcp_server.tools import ToolSpec, resolve
from reactor_mcp_server.toolsets import (
    Selection,
    Toolset,
    activation_key,
    active_toolsets,
    unknown_names,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BuiltServer:
    """A server, and what it was built from — so a host can say why.

    "Which tools am I getting and why" is the question a hosted MCP endpoint
    gets asked most, and answering it from the built server alone means
    reading the SDK's registry and guessing. This carries the answer.
    """

    server: MCPServer
    toolsets: frozenset[str]
    tools: tuple[ToolSpec, ...] = ()
    unknown: frozenset[str] = frozenset()
    #: The SDK extensions this server was made with.
    extensions: tuple[Extension, ...] = ()
    #: What this server speaks, as :meth:`McpHost.describe_protocol` answers:
    #: computed when the server is built, read for every answer after.
    protocol: Mapping[str, Any] = field(default_factory=dict)

    @property
    def tool_names(self) -> tuple[str, ...]:
        return tuple(spec.name for spec in self.tools)


@dataclass
class McpHost:
    """A reactor platform, the MCP extensions on it, and the servers built.

    One host per process. It owns the platform, so an extension's activation
    events, enablement and disposal work the way they do for any other
    reactor plugin, and it caches a server per toolset selection, because
    building one means walking every contribution and wrapping every handler.
    """

    name: str = "reactor-mcp-server"
    instructions: str = ""
    platform: PluginPlatform = field(default_factory=PluginPlatform)
    #: How a server is made, given this host's name, its instructions and
    #: the SDK extensions the host's plugins contributed
    #: (``MCPServer(extensions=…)``).
    #:
    #: A host that serves over HTTP usually needs more than a bare
    #: `MCPServer` — a subclass carrying CORS, an authentication middleware,
    #: a token verifier the deployment configured. A selection is served by
    #: the server built for it, so that subclass has to be what `build`
    #: makes, not something wrapped around it afterwards. The extensions are
    #: fixed when an `MCPServer` is constructed, which is why they are handed
    #: to the factory: a factory that drops them serves the core protocol
    #: while the host advertises more, and `build` refuses that server.
    server_factory: Callable[[str, Optional[str], Sequence[Extension]], MCPServer] = field(
        default=lambda name, instructions, extensions: MCPServer(
            name=name, instructions=instructions, extensions=extensions
        )
    )
    #: Put `list_server_toolsets` on every built server: the answer `/toolsets`
    #: gives over HTTP, as a tool — for a model that should find out, in the
    #: conversation, which toolset to ask for, and for a stdio client that has
    #: no route to read. Off by default, so a deployment's tool list does not
    #: grow a tool it did not choose.
    toolsets_tool: bool = False
    #: One built server per (tenant, toolsets); a tenant sees its own.
    _built: dict[tuple[Optional[str], str], BuiltServer] = field(
        default_factory=dict, init=False
    )
    #: What `describe_extensions` answered, per tenant, with the revision it
    #: was read at.
    _described: dict[Optional[str], tuple[int, Mapping[str, Any]]] = field(
        default_factory=dict, init=False
    )
    #: Bumped whenever a built server may be stale — an extension added, the
    #: cache dropped — so whatever holds an application made from one (the
    #: router) knows to make it again.
    revision: int = field(default=0, init=False)
    #: The extensions by the name they registered as — for `on_server`, which
    #: needs the instance rather than the contributions it made.
    _registered: dict[str, McpExtension] = field(default_factory=dict, init=False)

    # --- Extensions ----------------------------------------------------------

    def add(self, extension: Union[McpExtension, ReactorExtension]) -> str:
        """Register one extension. Answers the name it registered as.

        A plugin (:class:`McpExtension`) or a reactor extension grouping
        several (:class:`reactor.ReactorExtension`): its plugins are
        registered under its name, listed by ``platform.list_extensions()``
        and taken away together.
        """
        if isinstance(extension, ReactorExtension):
            return self._add_grouped(extension)
        manifest = manifest_of(extension)
        if manifest.name in self._registered:
            logger.info("MCP extension '%s' is already registered", manifest.name)
            return manifest.name
        self.platform.register_plugin(manifest, extension)
        self._registered[manifest.name] = extension
        # A server built before this extension arrived does not have its
        # tools, and a cached one would keep serving the old list.
        self._built.clear()
        self.revision += 1
        return manifest.name

    def _add_grouped(self, extension: ReactorExtension) -> str:
        if extension.name in {item["name"] for item in self.platform.list_extensions()}:
            logger.info("MCP extension '%s' is already registered", extension.name)
            return extension.name
        for manifest, plugin in extension.plugins:
            if not isinstance(plugin, McpExtension):
                raise ValueError(
                    f"Plugin {manifest.name} of extension {extension.name} is not an McpExtension"
                )
        self.platform.register_extension_object(
            replace(
                extension,
                plugins=[(with_points(manifest), plugin) for manifest, plugin in extension.plugins],
            )
        )
        for manifest, plugin in extension.plugins:
            self._registered[manifest.name] = plugin
        self._built.clear()
        self.revision += 1
        return extension.name

    def add_all(
        self, extensions: Iterable[Union[McpExtension, ReactorExtension]]
    ) -> list[str]:
        return [self.add(extension) for extension in extensions]

    def start(self) -> None:
        self.platform.start()

    def stop(self) -> None:
        self.platform.stop()

    # --- What has been offered ----------------------------------------------

    def declared_toolsets(self, tenant_id: Optional[str] = None) -> tuple[Toolset, ...]:
        """Every toolset the registered extensions declared, once each.

        A name is a subject, not a plugin: two extensions that add to the
        same one declare the same name, which is how a deployment puts its
        own sandbox tools in `sandboxes` beside the ones that ship. So the
        *name* is what identifies a toolset here, and the first declaration
        of it is the one described — anything else lists it twice, with two
        descriptions, to a client that asked what there is.

        An extension held back until somebody asks for its toolset has not
        contributed yet, but it has *declared*: its declarations are read
        from the extension itself, without waking it, so `/toolsets` can name
        the very toolset a client has to put in its URL.
        """
        seen: dict[str, Toolset] = {}
        for contribution in self.platform.get_contributions(TOOLSETS, tenant_id=tenant_id):
            toolset = contribution.value
            if not isinstance(toolset, Toolset):
                continue
            if toolset.name in seen:
                logger.debug(
                    "Plugin %s also declares the '%s' toolset; the first "
                    "declaration is the one described",
                    contribution.plugin,
                    toolset.name,
                )
                continue
            seen[toolset.name] = toolset
        allowed = (
            None if tenant_id is None else set(self.platform.resolve_tenant_plugins(tenant_id))
        )
        for name, extension in self._registered.items():
            if allowed is not None and name not in allowed:
                continue
            for toolset in extension.toolsets():
                if isinstance(toolset, Toolset) and toolset.name not in seen:
                    seen[toolset.name] = toolset
        return tuple(seen.values())

    def offered_tools(
        self,
        toolsets: Optional[Iterable[str]] = None,
        tenant_id: Optional[str] = None,
    ) -> list[ToolSpec]:
        """The tools on offer, with every extension of them applied.

        Restricted to `toolsets` when one is given, and to what `tenant_id`
        may use when one is given. A tool whose extension raises is left out
        rather than served half-extended: an extension that narrows a tool
        and fails to would otherwise widen it.
        """
        wanted = None if toolsets is None else set(toolsets)
        resolved: list[ToolSpec] = []
        for contribution in self.platform.get_contributions(TOOLS, tenant_id=tenant_id):
            spec = contribution.value
            if not isinstance(spec, ToolSpec):
                logger.error(
                    "Plugin %s contributed something that is not a tool: %r",
                    contribution.plugin,
                    spec,
                )
                continue
            if wanted is not None and spec.toolset not in wanted:
                continue
            extensions = [
                item.value
                for item in self.platform.get_contribution_extensions(
                    TOOLS, spec.name, tenant_id=tenant_id
                )
            ]
            try:
                resolved.append(resolve(spec, extensions))
            except Exception:  # noqa: BLE001 - one bad extension, one lost tool
                logger.exception(
                    "Tool %s is not served: an extension of it failed", spec.name
                )
        return resolved

    # --- Beyond the core protocol --------------------------------------------

    def protocol_extensions(self, tenant_id: Optional[str] = None) -> list[ProtocolExtension]:
        """The protocol extensions the registered plugins contributed.

        Reading them is what wakes a plugin held for it
        (:func:`~reactor_mcp_server.points.on_protocol`): the event is fired
        here rather than left to the first read of the point, so a plugin
        registered after a server was built is woken too.
        """
        self.platform.fire_event(on_protocol())
        found: dict[str, ProtocolExtension] = {}
        for item in self.platform.get_contributions(PROTOCOL_EXTENSIONS, tenant_id=tenant_id):
            extension = as_protocol_extension(item.value)
            if extension.identifier in found:
                raise ValueError(
                    f"The extension {extension.identifier} was contributed twice, "
                    f"the second time by {item.plugin}: a host serves one of each"
                )
            found[extension.identifier] = extension
        return list(found.values())

    def describe_protocol(
        self,
        selection: Optional[Selection] = None,
        tenant_id: Optional[str] = None,
    ) -> Mapping[str, Any]:
        """What a selection's server speaks, read from what was contributed.

        ``capabilities`` is what ``server/discover`` and ``initialize``
        answer (the SDK reads the same extensions), ``extensions`` the
        identifiers and settings among them, ``extensionsInfo`` what an
        extension publishes before a client connects, and ``name``,
        ``version``, ``instructions`` and ``protocolVersions`` what the
        server says of itself. Nothing is hand-written by the server built on
        this, and nothing is computed per request: the answer is made with
        the server and kept with it.
        """
        return self.build(selection, tenant_id=tenant_id).protocol

    def describe_extensions(self, tenant_id: Optional[str] = None) -> Mapping[str, Any]:
        """The extensions this host speaks, building no server.

        ``extensions`` (identifier → settings) and ``extensionsInfo``, as
        :meth:`describe_protocol` answers them, read from what is contributed:
        no toolset is woken, so a document served before a client has a token
        (a server card) can say them. Kept until the registrations change.
        """
        kept = self._described.get(tenant_id)
        if kept is not None and kept[0] == self.revision:
            return kept[1]
        protocols = self.protocol_extensions(tenant_id)
        specs = self.offered_tools(None, tenant_id)
        self._checked(specs, protocols, tenant_id)
        build = ProtocolBuild(host=self, tenant_id=tenant_id, tools=tuple(specs))
        extensions: dict[str, Any] = {}
        info: dict[str, Any] = {}
        for protocol in protocols:
            extension = protocol.extension(build)
            if extension is not None:
                extensions[extension.identifier] = dict(extension.settings() or {})
            for identifier, card in protocol.cards(build).items():
                info[identifier] = dict(card)
        described = {"extensions": extensions, "extensionsInfo": info}
        self._described[tenant_id] = (self.revision, described)
        return described

    def check(self, tenant_id: Optional[str] = None) -> None:
        """Refuse now what building a server would refuse, building nothing.

        Read from what is contributed: no server is made and no toolset is
        woken. For a deployment to call when it starts
        (:func:`~reactor_mcp_server.app.create_mcp_app` does).

        :raises ValueError: for a tool that declares ``task`` or ``ui`` with
            no loaded extension honouring it, or a contribution at a point no
            loaded plugin opened.
        """
        self._checked(
            self.offered_tools(None, tenant_id), self.protocol_extensions(tenant_id), tenant_id
        )

    def _checked(
        self,
        specs: Sequence[ToolSpec],
        protocols: Sequence[ProtocolExtension],
        tenant_id: Optional[str],
    ) -> None:
        """Refuse what was declared and would not be served.

        A tool that is a task, or has a page, on a host where no loaded
        extension honours that; something contributed at a point no loaded
        plugin opened. Either would be served as if it had not been said.
        """
        honoured: set[str] = set()
        for protocol in protocols:
            honoured |= protocol.tool_fields
        for spec in specs:
            for name in ("task", "ui"):
                if getattr(spec, name) and name not in honoured:
                    raise ValueError(
                        f"Tool {spec.name} declares {name}={getattr(spec, name)!r} and no "
                        f"loaded extension honours it: add the extension that serves "
                        f"`{name}` to this host (reactor_mcp_server.extensions)"
                    )
        # The server's own points are open whatever is registered.
        opened: set[str] = {
            point.id
            for point in (
                TOOLS,
                TOOLSETS,
                RESOURCES,
                PROMPTS,
                PROTECTED_RESOURCES,
                TOKEN_VERIFIERS,
                ADMISSIONS,
                PROTOCOL_EXTENSIONS,
                ROUTES,
            )
        }
        for plugin in self.platform.list_plugins():
            if plugin["enabled"]:
                opened.update(plugin["contribution_points"])
        for described in self.platform.describe_contributions(tenant_id):
            point = described["point"]
            # A contribution of one point (`mcp.tools::name`) is the point's.
            if point.startswith("mcp.") and point.split("::", 1)[0] not in opened:
                plugins = sorted({item["plugin"] for item in described["contributions"]})
                raise ValueError(
                    f"{', '.join(plugins)} contributed at {point}, which no loaded "
                    "plugin opened: add the extension that reads it to this host"
                )

    # --- OAuth ---------------------------------------------------------------

    def oauth(self) -> Any:
        """The OAuth this host was given (:class:`~reactor_mcp_server.oauth.OAuth`),
        or ``None`` when no extension contributed any.

        Half of it is a mistake, said at once rather than served: a resource
        nobody verifies tokens for would challenge every client into a flow
        whose token is then refused, and a verifier without a resource would
        refuse callers without telling them where to get a token.
        """
        from reactor_mcp_server.oauth import (  # noqa: PLC0415
            OAuth,
            ProtectedResource,
            as_verifier,
        )

        def offered(point: Any) -> list[Any]:
            return [item.value for item in self.platform.get_contributions(point)]

        resources = [
            item for item in offered(PROTECTED_RESOURCES) if isinstance(item, ProtectedResource)
        ]
        verifiers = offered(TOKEN_VERIFIERS)
        admissions = offered(ADMISSIONS)
        if not resources and not verifiers and not admissions:
            return None
        if len(resources) != 1:
            raise ValueError(
                "OAuth needs exactly one protected resource, and "
                f"{len(resources)} were contributed: a host is one resource"
            )
        if not verifiers:
            raise ValueError(
                "A protected resource was contributed and nothing verifies its "
                "tokens: contribute a token verifier"
            )
        resource = resources[0]
        described = ProtocolBuild(host=self, tenant_id=None)
        for protocol in self.protocol_extensions():
            resource = protocol.protected_resource(resource, described)
        return OAuth(
            resource=resource,
            verifier=as_verifier(verifiers),
            admissions=tuple(admissions),
        )

    def required_scopes(
        self,
        selection: Optional[Selection] = None,
        tenant_id: Optional[str] = None,
    ) -> dict[str, tuple[str, ...]]:
        """The OAuth scopes each tool of a selection's server requires: its
        toolset's, then its own. Only the tools that require any.

        Builds the selection's server, as serving it would. To authorize a
        request, ask :meth:`scopes_of` about the server it is dispatched to;
        to tell a caller nobody knows yet what a call would need, ask
        :meth:`declared_scopes`, which builds nothing.
        """
        return self.scopes_of(self.build(selection, tenant_id=tenant_id), tenant_id)

    def scopes_of(
        self, built: BuiltServer, tenant_id: Optional[str] = None
    ) -> dict[str, tuple[str, ...]]:
        """The scopes each tool of *this* built server requires.

        What a request is authorized against is the server it is served by:
        asked of another build, a tool that arrived in between would be
        called without what it requires.
        """
        return self._scopes(built.tools, tenant_id)

    def declared_scopes(
        self,
        selection: Optional[Selection] = None,
        tenant_id: Optional[str] = None,
    ) -> dict[str, tuple[str, ...]]:
        """What a selection's tools require, read from what is contributed now.

        Nothing is built and nothing is woken: no activation event, no server
        factory, no `on_server`, no cache entry. For the challenge of a caller
        nobody has admitted, who should be told what a call needs and should
        not be able to make the host work by asking. An extension still held
        back has contributed nothing yet, and its tools are not in the answer.
        """
        active = active_toolsets(self.declared_toolsets(tenant_id), selection or Selection())
        return self._scopes(self.offered_tools(active, tenant_id), tenant_id)

    def _scopes(
        self, tools: Iterable[ToolSpec], tenant_id: Optional[str]
    ) -> dict[str, tuple[str, ...]]:
        # A toolset two extensions declare requires what **either** says: the
        # one described is the first declared, and an extension adding its
        # tools to a toolset must not lose the scopes it declared for them.
        of_toolset: dict[str, tuple[str, ...]] = {}
        declarations = [
            item.value for item in self.platform.get_contributions(TOOLSETS, tenant_id=tenant_id)
        ]
        # The extensions that are switched on, a held-back one included (it
        # has declared and not contributed yet); one switched off requires
        # nothing of anybody, as its contributions are not read either.
        enabled = {plugin["name"] for plugin in self.platform.list_plugins() if plugin["enabled"]}
        if tenant_id is not None:
            enabled &= set(self.platform.resolve_tenant_plugins(tenant_id))
        for name, extension in self._registered.items():
            if name in enabled:
                declarations.extend(extension.toolsets())
        for toolset in declarations:
            if isinstance(toolset, Toolset) and toolset.scopes:
                of_toolset[toolset.name] = tuple(
                    dict.fromkeys((*of_toolset.get(toolset.name, ()), *toolset.scopes))
                )
        required: dict[str, tuple[str, ...]] = {}
        seen: set[str] = set()
        for spec in tools:
            if spec.name in seen:
                # Two tools of one name: the SDK serves the first registered
                # and drops the rest, so the first one's scopes — none
                # included — are what a call of that name needs. Taking a
                # later one's would guard one handler with another's rule.
                continue
            seen.add(spec.name)
            scopes = tuple(dict.fromkeys((*of_toolset.get(spec.toolset, ()), *spec.scopes)))
            if scopes:
                required[spec.name] = scopes
        return required

    # --- Which toolsets -------------------------------------------------------

    def active_for(
        self,
        selection: Optional[Selection] = None,
        tenant_id: Optional[str] = None,
    ) -> frozenset[str]:
        """The toolsets a selection turns on, without building a server.

        For whatever sits beside the MCP application and has to know what a
        request is about to get — a middleware that fetches credentials only
        for a request that selects the toolset needing them. Asking whether a
        name was *in the URL* is not the same question: ``?only=odoo`` never
        names it the way ``?odoo`` does, a default toolset is on without being
        named, and ``without=`` takes one away.
        """
        return active_toolsets(self.declared_toolsets(tenant_id), selection or Selection())

    def instructions_for(
        self, active: Iterable[str], tenant_id: Optional[str] = None
    ) -> str:
        """The host's instructions, and those of every active toolset.

        A toolset's instructions reach a client only when it is active, so a
        client that did not ask for a toolset does not read how to use it.
        """
        wanted = set(active)
        parts = [self.instructions] if self.instructions else []
        for toolset in sorted(self.declared_toolsets(tenant_id), key=lambda item: item.name):
            if toolset.name in wanted and toolset.instructions:
                parts.append(f"## {toolset.title or toolset.name}\n\n{toolset.instructions}")
        return "\n\n".join(parts)

    def describe(
        self,
        selection: Optional[Selection] = None,
        tenant_id: Optional[str] = None,
    ) -> dict[str, Any]:
        """What this host offers, and what a selection gets of it.

        One answer, served two ways: at ``/toolsets`` over HTTP, and by the
        ``list_server_toolsets`` tool to a client already in a session.
        """
        built = self.build(selection, tenant_id=tenant_id)
        return _description(
            self.declared_toolsets(tenant_id),
            built.toolsets,
            built.tool_names,
            built.unknown,
        )

    # --- Building ------------------------------------------------------------

    def build(
        self,
        selection: Optional[Selection] = None,
        tenant_id: Optional[str] = None,
    ) -> BuiltServer:
        """The server this selection asks for, built once and kept.

        Asking for a toolset is what activates the extensions that offer it:
        the event goes out before the contributions are read, so a plugin
        held back until somebody wanted it is registered, has contributed, and
        is in the list this call returns.

        With a `tenant_id`, only what that tenant may use is read, and the
        server is cached for that tenant: two tenants never share one.
        """
        selection = selection or Selection()
        changed = False
        for name in selection.named | frozenset(selection.only or ()):
            fired = self.platform.fire_event(on_toolset(name))
            changed = changed or bool(fired.get("activated") or fired.get("deactivated"))
        if changed:
            # A plugin woken or stood down changes what is offered — it may
            # extend a tool of a toolset already built, or retire one — so no
            # server built before it may be served again. The router follows
            # `revision` and makes new applications for new connections.
            self.forget_built()

        declared = self.declared_toolsets(tenant_id)
        active = active_toolsets(declared, selection)
        key = activation_key(active)
        unknown = unknown_names(declared, selection)
        cached = self._built.get((tenant_id, key))
        if cached is not None:
            # The server is the same; what this particular URL got wrong is
            # not, and a cached "nothing unknown" would hide the stale name in
            # somebody's configuration for as long as the process lives.
            return cached if cached.unknown == unknown else replace(
                cached, unknown=unknown
            )

        specs = self.offered_tools(active, tenant_id)
        participating = self._participating(active, tenant_id)
        if self.toolsets_tool:
            if any(spec.name == LIST_SERVER_TOOLSETS for spec in specs):
                # An extension offers a tool by that name: its tool is served,
                # not shadowed by the host's.
                logger.warning(
                    "An extension offers %s; the host's is not added", LIST_SERVER_TOOLSETS
                )
            else:
                names = (*(spec.name for spec in specs), LIST_SERVER_TOOLSETS)
                specs = [*specs, _list_server_toolsets_spec(self, active, names, tenant_id)]
        protocols = self.protocol_extensions(tenant_id)
        self._checked(specs, protocols, tenant_id)
        being_built = ProtocolBuild(host=self, tenant_id=tenant_id, tools=tuple(specs))
        for protocol in protocols:
            specs = [protocol.tool(spec, being_built) for spec in specs]
        being_built = replace(being_built, tools=tuple(specs))
        made = [(protocol, protocol.extension(being_built)) for protocol in protocols]
        extensions = tuple(extension for _, extension in made if extension is not None)
        server = self.server_factory(
            self.name, self.instructions_for(active, tenant_id) or None, extensions
        )
        put_on_server(server, specs)
        for protocol, extension in made:
            protocol.on_server(server, being_built, extension)
        earlier: dict[str, Any] = {}
        for protocol in protocols:
            earlier.update(protocol.capabilities(being_built))
        if earlier:
            server.middleware.append(OnInitialize(earlier))
        described = _protocol(server, protocols, extensions, being_built, earlier)
        # Resources, prompts and `on_server` belong to the selection the way
        # tools do: an extension whose toolset is not active — or that was
        # woken by some other client's URL — puts nothing on this server.
        for contribution in self.platform.get_contributions(RESOURCES, tenant_id=tenant_id):
            if contribution.plugin in participating:
                _apply(contribution.value, server, "resource", contribution.plugin)
        for contribution in self.platform.get_contributions(PROMPTS, tenant_id=tenant_id):
            if contribution.plugin in participating:
                _apply(contribution.value, server, "prompt", contribution.plugin)
        # Last, so an extension acting on the server sees everything that was
        # offered — including what other extensions offered.
        for name, extension in self._registered.items():
            if name not in participating:
                continue
            act = getattr(extension, "on_server", None)
            if act is None:
                continue
            try:
                act(server)
            except Exception:  # noqa: BLE001 - one plugin never breaks the rest
                logger.exception("Plugin %s failed acting on the server", name)

        built = BuiltServer(
            server=server,
            toolsets=active,
            tools=tuple(specs),
            unknown=unknown,
            extensions=extensions,
            protocol=described,
        )
        self._built[(tenant_id, key)] = built
        logger.info(
            "MCP server built for toolsets [%s] with %d tools", key, len(specs)
        )
        return built

    def _participating(
        self, active: frozenset[str], tenant_id: Optional[str]
    ) -> set[str]:
        """The plugins that are part of a selection: the ones that declared an
        active toolset or contributed a tool in one."""
        names: set[str] = set()
        for contribution in self.platform.get_contributions(TOOLSETS, tenant_id=tenant_id):
            toolset = contribution.value
            if isinstance(toolset, Toolset) and toolset.name in active:
                names.add(contribution.plugin)
        for contribution in self.platform.get_contributions(TOOLS, tenant_id=tenant_id):
            spec = contribution.value
            if isinstance(spec, ToolSpec) and spec.toolset in active:
                names.add(contribution.plugin)
        return names

    def forget_built(self) -> None:
        """Drop the cached servers — after enabling or disabling a plugin."""
        self._built.clear()
        self.revision += 1


#: The name of the tool `toolsets_tool` puts on a server.
LIST_SERVER_TOOLSETS = "list_server_toolsets"


def _description(
    declared: Iterable[Toolset],
    active: Iterable[str],
    tools: Iterable[str],
    unknown: Iterable[str] = (),
) -> dict[str, Any]:
    on = set(active)
    return {
        "toolsets": [
            {
                "name": toolset.name,
                "title": toolset.title or toolset.name,
                "description": toolset.description,
                "default": toolset.default,
                "always": toolset.always,
                "active": toolset.name in on,
            }
            for toolset in sorted(declared, key=lambda item: item.name)
        ],
        "active": sorted(on),
        "tools": sorted(tools),
        "unknown": sorted(unknown),
    }


def _protocol(
    server: MCPServer,
    protocols: Sequence[ProtocolExtension],
    extensions: Sequence[Extension],
    build: ProtocolBuild,
    earlier: Mapping[str, Any],
) -> dict[str, Any]:
    """What a built server speaks: the answer of `describe_protocol`."""
    advertised = dict(server.extensions)
    missing = [item.identifier for item in extensions if item.identifier not in advertised]
    if missing:
        raise ValueError(
            f"The server factory made a server without {', '.join(missing)}: pass the "
            "extensions it is given to MCPServer(extensions=…)"
        )
    # What the SDK itself answers `server/discover` with, asked of the server
    # rather than written again here.
    capabilities = server._lowlevel_server.get_capabilities(  # noqa: SLF001
        protocol_version=MODERN_PROTOCOL_VERSIONS[-1]
    ).model_dump(by_alias=True, exclude_none=True, mode="json")
    capabilities.update(earlier)
    info: dict[str, Any] = {}
    for protocol in protocols:
        for identifier, card in protocol.cards(build).items():
            info[identifier] = dict(card)
    return {
        "name": server.name,
        "title": server.title,
        "version": server.version,
        "description": server.description,
        "instructions": server.instructions,
        "protocolVersions": [*HANDSHAKE_PROTOCOL_VERSIONS, *MODERN_PROTOCOL_VERSIONS],
        "capabilities": capabilities,
        "extensions": {name: dict(settings) for name, settings in advertised.items()},
        "extensionsInfo": info,
    }


class OnInitialize:
    """Answer ``initialize`` with the capabilities an extension had before it
    was one (``tasks``, in specification 2025-11-25).

    The SDK advertises ``capabilities.extensions`` itself, in ``initialize``
    as in ``server/discover``; what a revision named outside of it is not the
    SDK's to know, and is added here.
    """

    def __init__(self, capabilities: Mapping[str, Any]) -> None:
        self._added = dict(capabilities)

    async def __call__(self, ctx: Any, call_next: Any) -> Any:
        result = await call_next(ctx)
        if ctx.method == "initialize" and isinstance(result, dict):
            result["capabilities"] = {**self._added, **(result.get("capabilities") or {})}
        return result


#: The name it had before it was public.
_OnInitialize = OnInitialize


def _list_server_toolsets_spec(
    host: "McpHost",
    active: frozenset[str],
    tools: tuple[str, ...],
    tenant_id: Optional[str],
) -> ToolSpec:
    from mcp.types import ToolAnnotations  # noqa: PLC0415

    async def list_server_toolsets() -> dict[str, Any]:
        """List the toolsets this server offers, and which ones this session has.

        A toolset that is not active is reached by reconnecting with its name
        in the server URL: `?name` adds it to the defaults, `?only=a,b` asks
        for exactly those, `?without=name` leaves a default one out.
        """
        answer = _description(host.declared_toolsets(tenant_id), active, tools)
        answer["how_to_select"] = (
            "Reconnect with the toolset in the URL: ?name adds it, "
            "?only=a,b asks for exactly those, ?without=name leaves one out."
        )
        return answer

    return ToolSpec(
        name=LIST_SERVER_TOOLSETS,
        handler=list_server_toolsets,
        title="List Server Toolsets",
        annotations=ToolAnnotations(
            title="List Server Toolsets",
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    )


def put_on_server(server: MCPServer, specs: Iterable[ToolSpec]) -> MCPServer:
    """Put tools on a server, the way the host does.

    The host's own step, exported: a caller assembling a server by hand — a
    test, a script, a deployment that builds one server and keeps it — should
    put a tool on it the same way, or the thing it exercises is not the thing
    that is served.
    """
    for spec in specs:
        server.add_tool(
            spec.handler,
            name=spec.name,
            title=spec.title or None,
            description=spec.documentation or None,
            annotations=spec.annotations,
            meta=spec.meta or None,
        )
    return server


def _apply(register: Any, server: MCPServer, what: str, plugin: str) -> None:
    if not callable(register):
        logger.error("Plugin %s contributed a %s that is not callable", plugin, what)
        return
    try:
        register(server)
    except Exception:  # noqa: BLE001 - one plugin never breaks the rest
        logger.exception("Plugin %s failed to register its %ss", plugin, what)


def build_host(
    extensions: Iterable[Union[McpExtension, ReactorExtension]],
    *,
    name: str = "reactor-mcp-server",
    instructions: str = "",
    server_factory: Optional[
        Callable[[str, Optional[str], Sequence[Extension]], MCPServer]
    ] = None,
    toolsets_tool: bool = False,
) -> McpHost:
    """A started host with these extensions on it.

    `server_factory` is how each selection's server is made, given the name,
    the instructions and the SDK extensions to make it with — a deployment
    serving a subclass of `MCPServer` names it here. `toolsets_tool`
    puts `list_server_toolsets` on every server built.
    """
    host = McpHost(
        name=name, instructions=instructions, toolsets_tool=toolsets_tool
    )
    if server_factory is not None:
        host.server_factory = server_factory
    host.add_all(extensions)
    host.start()
    return host
