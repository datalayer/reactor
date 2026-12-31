# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""Discovery: the server card, written from what was contributed.

A reactor extension that serves the MCP server card beside the endpoint::

    GET /mcp/server-card        application/mcp-server-card+json

The card says what a client needs **before it connects**: the server's name
and version, where it is served, the protocol revisions it speaks and, per
extension, its settings and what the extension publishes
(``remotes[].extensionsInfo``). It is read from the host
(``McpHost.describe_extensions``): no server is built to answer it, nothing
is woken, and a server built on this writes no card by hand.

A card does not list tools, resources or capabilities: those are the
connection's, answered by ``server/discover`` and ``initialize``, which the
SDK serves from the same extensions.

The route is open, like the OAuth documents: it is what a client reads to
learn how to sign in.

@module reactor_mcp_server.extensions.discovery
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional, Sequence

from mcp.types.version import HANDSHAKE_PROTOCOL_VERSIONS, MODERN_PROTOCOL_VERSIONS
from reactor import ExtensionManifest, PluginManifest, ReactorExtension
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from reactor_mcp_server.extension import McpExtension

#: The media type of a server card.
CARD_MEDIA_TYPE = "application/mcp-server-card+json"
#: The schema a card is written to.
CARD_SCHEMA = "https://static.modelcontextprotocol.io/schemas/v1/server-card.schema.json"
#: Where the card is served, after the endpoint's path.
CARD_SUFFIX = "/server-card"

_NAME = re.compile(r"^[a-zA-Z0-9.-]+/[a-zA-Z0-9._-]+$")
_UNSAFE = re.compile(r"[^a-zA-Z0-9._-]+")


@dataclass(frozen=True)
class ServerCard:
    """What a server says of itself, that the host cannot know."""

    #: ``namespace/name``, the namespace in reverse-DNS: ``ai.datalayer/mcp``.
    #: Empty: ``reactor/<the host's name>``.
    name: str = ""
    #: The server's version. Empty: this package's.
    version: str = ""
    description: str = ""
    title: str = ""
    website_url: str = ""
    #: The endpoint's public URL. Empty: the protected resource's (OAuth),
    #: else the URL the request for the card was sent to.
    url: str = ""

    def __post_init__(self) -> None:
        if self.name and not _NAME.match(self.name):
            raise ValueError(f"A server card's name is namespace/name, not {self.name!r}")


class DiscoveryPlugin(McpExtension):
    """The plugin that serves the card."""

    def __init__(self, card: Optional[ServerCard] = None) -> None:
        self.card = card or ServerCard()

    def manifest(self) -> PluginManifest:
        from reactor_mcp_server import __version__  # noqa: PLC0415

        # Eager, with no activation event: the route is asked for when the
        # application is made, before any client wakes anything.
        return PluginManifest(
            name="mcp-discovery",
            version=__version__,
            display_name="MCP Discovery",
            description="The server card, written from what was contributed",
        )

    def toolsets(self) -> Sequence[Any]:
        return ()

    def document(self, host: Any, url: str) -> dict[str, Any]:
        """The card of `host`, served at `url`."""
        from reactor_mcp_server import __version__  # noqa: PLC0415

        described = host.describe_extensions()
        info: dict[str, Any] = {
            name: dict(settings) for name, settings in described["extensions"].items()
        }
        for name, published in described["extensionsInfo"].items():
            info[name] = {**info.get(name, {}), **published}
        card: dict[str, Any] = {
            "$schema": CARD_SCHEMA,
            "name": self.card.name or f"reactor/{_UNSAFE.sub('-', host.name).strip('-') or 'mcp'}",
            "version": self.card.version or __version__,
            "description": self.card.description or f"The MCP server {host.name}",
        }
        if self.card.title:
            card["title"] = self.card.title
        if self.card.website_url:
            card["websiteUrl"] = self.card.website_url
        card["remotes"] = [
            {
                "type": "streamable-http",
                "url": url,
                "supportedProtocolVersions": [
                    *HANDSHAKE_PROTOCOL_VERSIONS,
                    *MODERN_PROTOCOL_VERSIONS,
                ],
                "extensionsInfo": info,
            }
        ]
        return card

    def routes(self) -> Sequence[Any]:
        def routes(host: Any, path: str) -> list[Route]:
            oauth = host.oauth()
            public = self.card.url or (oauth.resource.resource if oauth is not None else "")
            #: The card per URL it was asked at, with the revision it was
            #: written at: a request reads a dictionary.
            kept: dict[str, tuple[int, dict[str, Any]]] = {}

            async def card(request: Request) -> Response:
                url = public or str(request.url.replace(query="")).removesuffix(CARD_SUFFIX)
                held = kept.get(url)
                if held is None or held[0] != host.revision:
                    if len(kept) > 16:
                        kept.clear()
                    held = kept[url] = (host.revision, self.document(host, url))
                return JSONResponse(
                    held[1],
                    media_type=CARD_MEDIA_TYPE,
                    headers={
                        "Access-Control-Allow-Origin": "*",
                        "Cache-Control": "public, max-age=300",
                    },
                )

            return [Route(path.rstrip("/") + CARD_SUFFIX, card, methods=["GET"])]

        return (routes,)


def extension(card: Optional[ServerCard] = None) -> ReactorExtension:
    """The discovery extension, for ``McpHost.add`` and the entry point
    ``reactor.mcp.extensions``."""
    plugin = DiscoveryPlugin(card)
    return ReactorExtension(
        manifest=ExtensionManifest(
            name="mcp-discovery",
            display_name="MCP Discovery",
            description="The server card, written from what was contributed",
        ),
        plugins=[(plugin.manifest(), plugin)],
    )
