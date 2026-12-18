"""Test tool registry consistency — single source of truth verification."""
from configs.tool_registry import (
    SWELSP_EXPLORE_TOOLS, SWELSP_EDIT_TOOLS, SWELSP_TOOLS,
    SWELSP_SUBAGENT_TOOLS, CC_TOOL_RENAME, SWELSP_MCP_ALL,
    OC_TOOL_RENAME, OC_SWELSP_MCP_TOOLS,
    CC_EXPLORE_MCP_TOOLS, CC_EXPLORE_FRONTMATTER_TOOLS, ToolProfile,
)


def test_tool_counts():
    assert len(SWELSP_EXPLORE_TOOLS) == 3
    assert len(SWELSP_EDIT_TOOLS) == 0
    assert len(SWELSP_TOOLS) == 3
    assert len(SWELSP_MCP_ALL) == 3
    assert len(OC_SWELSP_MCP_TOOLS) == 3


def test_tools_union():
    assert set(SWELSP_TOOLS) == set(SWELSP_EXPLORE_TOOLS + SWELSP_EDIT_TOOLS)


def test_subagent_gets_all_tools():
    assert set(SWELSP_SUBAGENT_TOOLS) == set(SWELSP_TOOLS)


def test_cc_rename_covers_all_tools():
    assert set(CC_TOOL_RENAME.keys()) == set(SWELSP_TOOLS)


def test_oc_rename_covers_all_tools():
    assert set(OC_TOOL_RENAME.keys()) == set(SWELSP_TOOLS)
    assert set(OC_SWELSP_MCP_TOOLS) == {f"swelsp_{tool}" for tool in SWELSP_TOOLS}


def test_mcp_all_matches_rename_values():
    assert set(SWELSP_MCP_ALL) == set(CC_TOOL_RENAME.values())


def test_cc_frontmatter_includes_only_explore_mcp():
    expected = {
        "mcp__swelsp__get_code_overview",
        "mcp__swelsp__read_def",
        "mcp__swelsp__find_refs",
    }
    assert set(CC_EXPLORE_MCP_TOOLS) == expected
    for tool in expected:
        assert tool in CC_EXPLORE_FRONTMATTER_TOOLS
    for tool in {
        "mcp__swelsp__trace_analysis",
        "mcp__swelsp__edit_symbol",
        "mcp__swelsp__replace_in_file",
    }:
        assert tool not in CC_EXPLORE_FRONTMATTER_TOOLS


def test_profile_explore_allow():
    p = ToolProfile.explore_allow()
    assert set(p) == set(ToolProfile.NATIVE_EXPLORE_ONLY)
    assert "trace_analysis" not in p
    assert "edit_symbol" not in p
    assert all(v == "allow" for v in p.values())


def test_profile_explore_deny():
    p = ToolProfile.explore_deny()
    assert p == {}


def test_profile_debug_allow():
    p = ToolProfile.debug_allow()
    assert set(p) == set(ToolProfile.NATIVE_DEBUG)
    for tool in SWELSP_TOOLS:
        assert p[tool] == "allow"
    assert p["get_code_overview"] == "allow"
    assert p["read_def"] == "allow"
    assert p["find_refs"] == "allow"
    assert p["grep"] == "allow"
    assert p["read"] == "allow"
    assert p["bash"] == "allow"


def test_profile_main_allow_all():
    p = ToolProfile.main_allow_all()
    assert set(p) == set(SWELSP_TOOLS)
    assert all(v == "allow" for v in p.values())


def test_profile_main_deny_kept_for_legacy_callers():
    p = ToolProfile.main_deny()
    assert len(p) == 3
    assert all(v == "deny" for v in p.values())


def test_profile_main_hybrid_allow_returns_all_current_tools():
    allowed = ToolProfile.main_hybrid_allow()
    assert set(SWELSP_TOOLS) == allowed
    assert {"read_def", "find_refs", "get_code_overview"} <= allowed
    assert "find_related_codes" not in allowed
    assert "find_related_test_codes" not in allowed
    assert "find_symbol_references" not in allowed
    assert "edit_symbol" not in allowed


def test_profile_cc_disallowed():
    d = ToolProfile.cc_disallowed()
    assert set(d) == set()
    assert all(t.startswith("mcp__swelsp__") for t in d)


def test_cc_disallowed_does_not_hide_explore_navigation_tools():
    d = set(ToolProfile.cc_disallowed())
    needed_by_explore = {
        "mcp__swelsp__get_code_overview",
        "mcp__swelsp__read_def",
        "mcp__swelsp__find_refs",
    }
    assert d.isdisjoint(needed_by_explore)
