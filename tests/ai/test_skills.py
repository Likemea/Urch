# tests/ai/test_skills.py
"""Tests for Urch's startup-cached built-in agent skills and progressive disclosure."""

from __future__ import annotations

import pytest

from systems.ai.agent import READ_ONLY_TOOLS, TAINT_SOURCE_TOOLS, UNTRUSTED_OUTPUT_TOOLS
from systems.ai.functions.dispatcher import dispatch_tool_call
from systems.ai.functions.tools_schema import AGENT_TOOLS
from systems.ai.prompts import build_system_message, resolve_enabled_tool_names
from systems.ai.skills import SkillRegistry, skill_registry


def test_builtin_skills_loaded_and_index_is_frontmatter_only():
    expected = {"cloud-sandbox", "image-prompting", "media-production", "research-and-utilities"}
    assert expected.issubset(set(skill_registry.names()))
    assert skill_registry.names() == sorted(skill_registry.names())

    index = skill_registry.format_index()
    assert index.startswith("<available_skills>")
    assert index.endswith("</available_skills>")
    # Progressive disclosure: frontmatter descriptions are present, detailed bodies are not.
    assert "media-production:" in index
    assert "https://vega.github.io/schema/vega-lite/v5.json" not in index
    assert index == skill_registry.format_index()


def test_build_system_message_toggles_skill_index():
    with_skills = build_system_message(enabled_tools=["load_skill", "web_search"], mode="chat")
    assert "<available_skills>" in with_skills["content"]

    without_tool = build_system_message(enabled_tools=["web_search"], mode="chat")
    assert "<available_skills>" not in without_tool["content"]

    explicit_off = build_system_message(
        enabled_tools=["load_skill", "web_search"],
        mode="chat",
        include_skills=False,
    )
    assert "<available_skills>" not in explicit_off["content"]


@pytest.mark.asyncio
async def test_load_skill_dispatch_and_trust_classification():
    assert "load_skill" in READ_ONLY_TOOLS
    assert "load_skill" not in TAINT_SOURCE_TOOLS
    assert "load_skill" not in UNTRUSTED_OUTPUT_TOOLS

    out, file_obj = await dispatch_tool_call("load_skill", '{"name": "media-production"}', {})
    assert file_obj is None
    assert out.startswith('<skill name="media-production">')
    assert "renderChart" in out
    assert out.endswith("</skill>")

    err, _ = await dispatch_tool_call("load_skill", '{"name": "does-not-exist"}', {})
    assert err.startswith("Error: Unknown skill")
    assert "media-production" in err


def test_skill_registry_skips_malformed_files(tmp_path):
    good = tmp_path / "demo" / "SKILL.md"
    good.parent.mkdir()
    good.write_text("---\nname: demo\ndescription: Short trigger.\n---\n# Demo\nBody.", "utf-8")

    bad = tmp_path / "broken.md"
    bad.write_text("# No frontmatter at all", "utf-8")

    reg = SkillRegistry(skills_dir=tmp_path)
    assert reg.names() == ["demo"]
    skill = reg.get("DEMO")
    assert skill is not None
    assert skill.description == "Short trigger."
    assert "# Demo" in skill.body


def test_resolve_enabled_tool_names_auto_enables_load_skill_for_skill_tools():
    with_skill_tool = resolve_enabled_tool_names("render_ui,generate_media", AGENT_TOOLS)
    assert set(with_skill_tool) == {"render_ui", "generate_media", "load_skill"}

    without_skill_tool = resolve_enabled_tool_names("web_search,fetch_webpage", AGENT_TOOLS)
    assert set(without_skill_tool) == {"web_search", "fetch_webpage"}

    assert resolve_enabled_tool_names("False", AGENT_TOOLS) == []
    assert "load_skill" in resolve_enabled_tool_names("Auto", AGENT_TOOLS)
