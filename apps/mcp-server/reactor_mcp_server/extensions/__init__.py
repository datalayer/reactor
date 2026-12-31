# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""The MCP extensions a host can load, each a reactor extension.

==================  ===================================================
``tasks``           ``io.modelcontextprotocol/tasks``
``events``          ``io.modelcontextprotocol/events``
``skills``          ``io.modelcontextprotocol/skills``
``apps``            ``io.modelcontextprotocol/ui`` (MCP Apps)
``authorization``   the grants a server's authorization server accepts
``discovery``       the server card
==================  ===================================================

Each module has an ``extension()`` answering a :class:`reactor.ReactorExtension`
— a plugin with its manifest, its activation event and the contribution
points it opens — and is published on the ``reactor.mcp.extensions``
entry-point group under ``mcp-<name>``. A host that loads none of them serves
the core protocol.

@module reactor_mcp_server.extensions
"""
