# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""What the protocol-extension tests share: a client of either revision that
declares what it is told to, and a caller the handlers see."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Iterable, Optional

from mcp import types
from mcp.client import Client
from mcp.client.extension import advertise
from mcp.server.auth.provider import AccessToken
from mcp.types.version import LATEST_MODERN_VERSION
from pydantic import TypeAdapter

import reactor_mcp_server.oauth as oauth

MODERN = LATEST_MODERN_VERSION
LEGACY = "legacy"

_ANY = TypeAdapter(dict[str, Any])


class _Request(types.Request[dict[str, Any], str]):
    pass


class Caller:
    """Who the handlers see calling: set, then every request is theirs."""

    def __init__(self, monkeypatch: Any) -> None:
        self.token: Optional[AccessToken] = None
        monkeypatch.setattr(oauth, "get_access_token", lambda: self.token)

    def is_(self, subject: str, *scopes: str, client: str = "tests") -> None:
        self.token = AccessToken(
            token=subject, client_id=client, scopes=list(scopes), subject=subject
        )

    def is_nobody(self) -> None:
        self.token = None


@asynccontextmanager
async def connected(
    server: Any, mode: str = MODERN, declares: Iterable[str] = ()
) -> AsyncIterator["Session"]:
    """A client of `server` speaking `mode` (:data:`MODERN` or :data:`LEGACY`)
    that declares the extensions in `declares` and nothing else."""
    extensions = [advertise(identifier) for identifier in declares] or None
    async with Client(server, mode=mode, extensions=extensions, cache=None) as client:
        yield Session(client)


class Session:
    def __init__(self, client: Client) -> None:
        self.client = client

    async def request(self, method: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """One request, its result as the wire carried it."""
        return await self.client.session.send_request(
            _Request(method=method, params=params or {}), _ANY
        )

    async def call(self, name: str, arguments: Optional[dict[str, Any]] = None, **more: Any) -> dict[str, Any]:
        return await self.request("tools/call", {"name": name, "arguments": arguments or {}, **more})


def text_of(result: dict[str, Any]) -> str:
    return "".join(item.get("text", "") for item in result.get("content", ()))
