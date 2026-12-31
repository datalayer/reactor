# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""An extensible MCP server built on Reactor.

Three ideas, and the rest follows:

* **A tool is a contribution.** An extension offers tools at a contribution
  point instead of registering them on a server object, so what a server is
  made of can be read before one is built.
* **A contribution can be extended.** An extension may narrow, wrap or
  re-describe a tool another extension offered, by name and in a declared
  order — rather than registering a tool of the same name and hoping to load
  second.
* **The URL decides what is served.** Tools belong to named toolsets, and a
  client says which ones it wants in the URL it connects to:
  ``https://mcp.example.com/mcp?benchmarks``.

OAuth is contributed the same way (:mod:`reactor_mcp_server.oauth`): what the
protected resource is, what verifies a token, the scopes a tool requires.

@module reactor_mcp_server
"""

from reactor_mcp_server.app import ToolsetRouter, create_mcp_app
from reactor_mcp_server.bus import Bus, MemoryBus
from reactor_mcp_server.extension import (
    McpExtension,
    load_extensions,
    manifest_of,
)
from reactor_mcp_server.files import (
    APPROVAL_ARGUMENT,
    APPROVAL_META,
    APPROVAL_SECONDS,
    FILES_TOOLS,
    FILES_TOOLSET,
    FilesExtension,
    ApprovalRefused,
    FilesToolError,
    PathOutsideRoot,
    files_tool_note,
    resolve_in_root,
)
from reactor_mcp_server.local import (
    LOCAL_MCP_PATH,
    LocalMcpUnavailable,
    describe_local_mcp_server,
    include_local_mcp_server,
    local_mcp_line,
    require_loopback,
)
from reactor_mcp_server.oauth import (
    JWTVerifier,
    OAuth,
    OAuthExtension,
    ProtectedResource,
    current_access_token,
)
from reactor_mcp_server.points import (
    ADMISSIONS,
    ENTRY_POINT_GROUP,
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
    Principal,
    ProtocolBuild,
    ProtocolExtension,
    client_extensions,
    client_settings,
    client_supports,
    current_principal,
)
from reactor_mcp_server.server import (
    LIST_SERVER_TOOLSETS,
    BuiltServer,
    McpHost,
    OnInitialize,
    build_host,
    put_on_server,
)
from reactor_mcp_server.tools import (
    Handler,
    ToolExtension,
    ToolSpec,
    Wrapper,
    resolve,
    tool,
    tool_spec_of,
)
from reactor_mcp_server.toolsets import (
    Selection,
    Toolset,
    activation_key,
    active_toolsets,
    parse_selection,
    unknown_names,
)

try:
    from importlib.metadata import version as _distribution_version

    __version__ = _distribution_version("reactor_mcp_server")
except Exception:  # pragma: no cover - not installed as a distribution
    __version__ = "1.5.15"

__all__ = [
    "ADMISSIONS",
    "APPROVAL_ARGUMENT",
    "APPROVAL_META",
    "APPROVAL_SECONDS",
    "ApprovalRefused",
    "BuiltServer",
    "Bus",
    "ENTRY_POINT_GROUP",
    "FILES_TOOLS",
    "FILES_TOOLSET",
    "FilesExtension",
    "FilesToolError",
    "LIST_SERVER_TOOLSETS",
    "LOCAL_MCP_PATH",
    "LocalMcpUnavailable",
    "Handler",
    "JWTVerifier",
    "McpExtension",
    "McpHost",
    "MemoryBus",
    "OAuth",
    "OnInitialize",
    "OAuthExtension",
    "PROMPTS",
    "PathOutsideRoot",
    "PROTECTED_RESOURCES",
    "PROTOCOL_EXTENSIONS",
    "Principal",
    "ProtectedResource",
    "ProtocolBuild",
    "ProtocolExtension",
    "RESOURCES",
    "ROUTES",
    "Selection",
    "TOKEN_VERIFIERS",
    "TOOLS",
    "TOOLSETS",
    "ToolExtension",
    "ToolSpec",
    "Toolset",
    "ToolsetRouter",
    "Wrapper",
    "__version__",
    "activation_key",
    "active_toolsets",
    "build_host",
    "client_extensions",
    "client_settings",
    "client_supports",
    "current_principal",
    "describe_local_mcp_server",
    "files_tool_note",
    "create_mcp_app",
    "current_access_token",
    "include_local_mcp_server",
    "local_mcp_line",
    "load_extensions",
    "manifest_of",
    "on_protocol",
    "on_toolset",
    "parse_selection",
    "put_on_server",
    "require_loopback",
    "resolve",
    "resolve_in_root",
    "tool",
    "tool_spec_of",
    "unknown_names",
]
