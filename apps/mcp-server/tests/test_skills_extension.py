# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""Skills: contributed by a plugin, read once, served by the SDK's extension.

Launch the tests:
```
$ pytest tests/test_skills_extension.py -v
```
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS
from mcp_protocol_helpers import LEGACY, MODERN, connected
from reactor import PluginManifest

from reactor_mcp_server import McpExtension, build_host, tool
from reactor_mcp_server.extensions import skills
from reactor_mcp_server.extensions.skills import SKILLS, SKILLS_EXTENSION, SkillDefinition

DECLARES = [SKILLS_EXTENSION]
CHECKLIST = "- read the diff\n- run the tests\n"
REVIEW = SkillDefinition(
    name="review",
    description="Review a change before it is merged",
    instructions="""
        Read the diff, then follow [the checklist](checklist.md).
    """,
    files={"checklist.md": CHECKLIST},
    frontmatter={"license": "BSD-3-Clause"},
)


class Team(McpExtension):
    """A plugin with a skill written in Python and a directory of skills."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def manifest(self) -> PluginManifest:
        return PluginManifest(name="team", version="1.0.0")

    def contributions(self):
        return ((SKILLS, REVIEW), (SKILLS, self.directory))

    @tool()
    async def quick(self) -> str:
        """An ordinary tool."""
        return "quick"


@pytest.fixture
def directory(tmp_path: Path) -> Path:
    skill = tmp_path / "skills" / "handover"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: handover\ndescription: Hand a session over to another agent\n---\n"
        "Say what is done and what is left.\n"
    )
    (skill / "scripts").mkdir()
    (skill / "scripts" / "summary.py").write_text("print('summary')\n")
    return tmp_path / "skills"


@pytest.fixture
def server(directory: Path) -> Any:
    return build_host([Team(directory), skills.extension()]).build().server


async def test_the_skills_are_listed_with_frontmatter_digests_and_sizes(server: Any) -> None:
    async with connected(server, MODERN, DECLARES) as session:
        discovered = await session.request("server/discover")
        listed = await session.request("skills/list")
    assert discovered["capabilities"]["extensions"][SKILLS_EXTENSION] == {"directoryRead": True}
    by_uri = {skill["uri"]: skill for skill in listed["skills"]}
    assert set(by_uri) == {"skill://review/SKILL.md", "skill://handover/SKILL.md"}
    review = by_uri["skill://review/SKILL.md"]
    assert review["frontmatter"] == {
        "name": "review",
        "description": "Review a change before it is merged",
        "license": "BSD-3-Clause",
    }
    files = {item["uri"]: item for item in review["resources"]}
    assert set(files) == {"skill://review/SKILL.md", "skill://review/checklist.md"}
    checklist = files["skill://review/checklist.md"]
    assert checklist["digest"] == "sha256:" + hashlib.sha256(CHECKLIST.encode()).hexdigest()
    assert checklist["size"] == len(CHECKLIST.encode())
    handover = {item["uri"] for item in by_uri["skill://handover/SKILL.md"]["resources"]}
    assert "skill://handover/scripts/summary.py" in handover


async def test_one_skill_is_got_and_its_files_are_read(server: Any) -> None:
    async with connected(server, MODERN, DECLARES) as session:
        got = await session.request("skills/get", {"uri": "skill://review/SKILL.md"})
        body = await session.request("resources/read", {"uri": "skill://review/SKILL.md"})
        file = await session.request("resources/read", {"uri": "skill://review/checklist.md"})
        folder = await session.request(
            "resources/directory/read", {"uri": "skill://handover/scripts"}
        )
        with pytest.raises(MCPError) as unknown:
            await session.request("skills/get", {"uri": "skill://nothing/SKILL.md"})
    assert got["skill"]["frontmatter"]["name"] == "review"
    assert "follow [the checklist](checklist.md)" in body["contents"][0]["text"]
    assert body["contents"][0]["mimeType"] == "text/markdown"
    assert file["contents"][0]["text"] == CHECKLIST
    assert [item["uri"] for item in folder["resources"]] == ["skill://handover/scripts/summary.py"]
    assert unknown.value.error.code == INVALID_PARAMS


async def test_a_client_that_declares_nothing_is_served_plainly(server: Any) -> None:
    async with connected(server, MODERN) as session:
        called = await session.call("quick")
        resources = await session.request("resources/list")
    assert called["content"][0]["text"] == "quick"
    # A skill is a resource: read by a client that knows only resources.
    assert "skill://review/SKILL.md" in {item["uri"] for item in resources["resources"]}


async def test_an_earlier_revision_is_served_skills_too(server: Any) -> None:
    async with connected(server, LEGACY, DECLARES) as session:
        body = await session.request("resources/read", {"uri": "skill://review/SKILL.md"})
        listed = await session.request("skills/list")
    assert "checklist" in body["contents"][0]["text"]
    assert len(listed["skills"]) == 2


def test_it_is_an_extension_of_one_plugin_with_its_point() -> None:
    extension = skills.extension()
    assert extension.manifest.name == "mcp-skills"
    [(manifest, _plugin)] = extension.plugins
    assert manifest.contribution_points == [SKILLS.id]
    assert manifest.activation_events == ["onContributionPoint:mcp.protocol.extensions"]


def test_skills_without_the_extension_are_refused(directory: Path) -> None:
    with pytest.raises(ValueError, match="mcp.skills.sources"):
        build_host([Team(directory)]).build()


def test_an_invalid_skill_is_refused_when_the_server_is_built(tmp_path: Path) -> None:
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "SKILL.md").write_text("---\nname: other\ndescription: x\n---\nbody\n")
    with pytest.raises(ValueError):
        build_host([Team(broken), skills.extension()]).build()


async def test_a_host_with_no_skill_lists_none() -> None:
    server = build_host([skills.extension()]).build().server
    async with connected(server, MODERN, DECLARES) as session:
        listed = await session.request("skills/list")
    assert listed["skills"] == []
