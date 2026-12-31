# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""Authorization metadata: the ways a client may obtain a token, said once.

The MCP authorization extensions, as a reactor extension. A server's plugin
contributes the grants its authorization server accepts (:data:`GRANTS`);
discovery publishes them (``McpHost.describe_protocol()["extensionsInfo"]``,
the server card), so a client knows before it connects whether a machine may
sign in without a person (:data:`CLIENT_CREDENTIALS`) or through an
organization's identity provider (:data:`ENTERPRISE_MANAGED`)::

    class Platform(McpExtension):
        def contributions(self):
            return [(GRANTS, CLIENT_CREDENTIALS), (GRANTS, ENTERPRISE_MANAGED)]

**Metadata only.** Nothing here issues or exchanges a token: the
authorization server does, and its own metadata (RFC 8414) is what a client
finally trusts. These grants are not capabilities of the MCP connection, so
they are not in ``capabilities.extensions``.

@module reactor_mcp_server.extensions.authorization
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

from reactor import ExtensionManifest, PluginManifest, ReactorExtension, define_contribution_point

from reactor_mcp_server.extension import McpExtension
from reactor_mcp_server.points import on_protocol
from reactor_mcp_server.protocol import ProtocolBuild, ProtocolExtension

#: The grants a server's authorization server accepts: :class:`Grant`, by name.
GRANTS = define_contribution_point("mcp.authorization.grants")


@dataclass(frozen=True)
class Grant:
    """One way a client obtains a token for this server."""

    #: The identifier of the authorization extension.
    name: str
    #: The OAuth ``grant_type`` the token endpoint is asked with.
    grant_type: str = ""
    #: The authorization grant profile, as the authorization server lists it
    #: in ``authorization_grant_profiles_supported``.
    profile: str = ""
    description: str = ""
    #: Anything more a client should read (the token endpoint's auth methods).
    settings: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("A grant needs a name")
        if not self.grant_type and not self.profile:
            raise ValueError(f"The grant {self.name} names a grant type or a profile")

    def described(self) -> dict[str, Any]:
        entry: dict[str, Any] = dict(self.settings)
        if self.grant_type:
            entry["grantType"] = self.grant_type
        if self.profile:
            entry["grantProfile"] = self.profile
        if self.description:
            entry["description"] = self.description
        return entry


#: A machine signs in as itself, with no person: OAuth client credentials.
CLIENT_CREDENTIALS = Grant(
    name="io.modelcontextprotocol/oauth-client-credentials",
    grant_type="client_credentials",
    description="A client signs in as itself, without a person",
)

#: A person's organization decides: the identity provider issues an identity
#: assertion (ID-JAG) the authorization server exchanges for a token.
ENTERPRISE_MANAGED = Grant(
    name="io.modelcontextprotocol/enterprise-managed-authorization",
    grant_type="urn:ietf:params:oauth:grant-type:jwt-bearer",
    profile="urn:ietf:params:oauth:grant-profile:id-jag",
    description="Access decided by the organization's identity provider",
)


class AuthorizationProtocol(ProtocolExtension):
    """The grants of a host, for discovery. Puts nothing on a server."""

    #: This extension's own name on the host: it is never published, the
    #: grants are, each under its own identifier.
    identifier = "reactor.mcp/authorization"

    def grants(self, build: ProtocolBuild) -> list[Grant]:
        found: dict[str, Grant] = {}
        for value in build.values(GRANTS):
            if not isinstance(value, Grant):
                raise ValueError(f"{value!r} was contributed as a grant and is not one")
            if value.name in found and found[value.name] != value:
                raise ValueError(f"The grant {value.name} was contributed twice, differently")
            found[value.name] = value
        return [found[name] for name in sorted(found)]

    def cards(self, build: ProtocolBuild) -> Mapping[str, Mapping[str, Any]]:
        return {grant.name: grant.described() for grant in self.grants(build)}


class AuthorizationPlugin(McpExtension):
    """The plugin that makes a host publish its grants."""

    def __init__(self) -> None:
        self.protocol = AuthorizationProtocol()

    def manifest(self) -> PluginManifest:
        from reactor_mcp_server import __version__  # noqa: PLC0415

        return PluginManifest(
            name="mcp-authorization",
            version=__version__,
            display_name="MCP Authorization Metadata",
            description="The grants a client may obtain a token with, for discovery",
            activation_events=[on_protocol()],
            contribution_points=[GRANTS.id],
        )

    def toolsets(self) -> Sequence[Any]:
        return ()

    def protocol_extensions(self) -> Sequence[Any]:
        return (self.protocol,)


def extension() -> ReactorExtension:
    """The authorization metadata extension, for ``McpHost.add`` and the
    entry point ``reactor.mcp.extensions``."""
    plugin = AuthorizationPlugin()
    return ReactorExtension(
        manifest=ExtensionManifest(
            name="mcp-authorization",
            display_name="MCP Authorization Metadata",
            description="The grants a client may obtain a token with",
        ),
        plugins=[(plugin.manifest(), plugin)],
    )
