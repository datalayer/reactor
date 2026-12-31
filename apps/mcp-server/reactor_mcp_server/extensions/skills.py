# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""Skills: instructions an agent loads when it needs them.

The MCP Skills extension (``io.modelcontextprotocol/skills``), as a reactor
extension. A server's plugin contributes where its skills come from
(:data:`SKILLS`): a directory, a :class:`SkillDefinition` written in Python,
a mapping of paths to contents. The host reads them **once, when a server is
built**, and serves::

    skills/list                 each skill: its SKILL.md URI, its frontmatter,
                                its files with their SHA-256 digest and size
    skills/get {uri}            one skill
    resources/read {uri}        a file of a skill (skill://name/SKILL.md, …)
    resources/directory/read    the files of a directory of a skill

The protocol is the SDK's own (``mcp.extensions.skills``): this module only
makes skills a contribution, so a server declares them and writes none of it.
Reading ``SKILL.md`` frontmatter needs PyYAML, which the ``skills`` extra of
this package installs (``reactor-mcp-server[skills]``).

@module reactor_mcp_server.extensions.skills
"""

from __future__ import annotations

from typing import Any, Sequence

from mcp.extensions.skills.catalog import SkillCatalog, SkillDefinition, SkillSource
from mcp.extensions.skills.server import Skills
from mcp.extensions.skills.types import EXTENSION_ID
from mcp.server.extension import Extension
from reactor import ExtensionManifest, PluginManifest, ReactorExtension, define_contribution_point

from reactor_mcp_server.extension import McpExtension
from reactor_mcp_server.points import on_protocol
from reactor_mcp_server.protocol import ProtocolBuild, ProtocolExtension

__all__ = [
    "SKILLS",
    "SKILLS_EXTENSION",
    "SkillCatalog",
    "SkillDefinition",
    "SkillSource",
    "SkillsPlugin",
    "SkillsProtocol",
    "extension",
]

#: The extension identifier.
SKILLS_EXTENSION = EXTENSION_ID

#: Where skills come from: a directory (of one skill or of several), a
#: :class:`SkillDefinition`, a mapping of ``name/path`` to file contents, or
#: a :class:`SkillCatalog`.
SKILLS = define_contribution_point("mcp.skills.sources")


class SkillsProtocol(ProtocolExtension):
    """The skills extension on a host: one catalog per built server."""

    identifier = SKILLS_EXTENSION

    def __init__(self, *, follow_symlinks: bool = False) -> None:
        self._follow_symlinks = follow_symlinks

    def catalog(self, build: ProtocolBuild) -> SkillCatalog:
        """Every contributed skill, read now and held.

        :raises ValueError: for an invalid skill, or one file in two sources.
        """
        return SkillCatalog(*build.values(SKILLS), follow_symlinks=self._follow_symlinks)

    def extension(self, build: ProtocolBuild) -> Extension:
        return Skills(self.catalog(build))


class SkillsPlugin(McpExtension):
    """The plugin that makes a host serve skills."""

    def __init__(self, *, follow_symlinks: bool = False) -> None:
        self.protocol = SkillsProtocol(follow_symlinks=follow_symlinks)

    def manifest(self) -> PluginManifest:
        from reactor_mcp_server import __version__  # noqa: PLC0415

        return PluginManifest(
            name="mcp-skills",
            version=__version__,
            display_name="MCP Skills",
            description="Skills an agent loads when it needs them (io.modelcontextprotocol/skills)",
            activation_events=[on_protocol()],
            contribution_points=[SKILLS.id],
        )

    def toolsets(self) -> Sequence[Any]:
        return ()

    def protocol_extensions(self) -> Sequence[Any]:
        return (self.protocol,)


def extension(*, follow_symlinks: bool = False) -> ReactorExtension:
    """The Skills extension, for ``McpHost.add`` and the entry point
    ``reactor.mcp.extensions``. A symlink in a skill directory is refused
    unless `follow_symlinks`: it could publish any file of the machine."""
    plugin = SkillsPlugin(follow_symlinks=follow_symlinks)
    return ReactorExtension(
        manifest=ExtensionManifest(
            name="mcp-skills",
            display_name="MCP Skills",
            description="Skills an agent loads when it needs them",
        ),
        plugins=[(plugin.manifest(), plugin)],
    )

