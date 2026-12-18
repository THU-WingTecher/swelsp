from configs.tool_registry import SWELSP_TOOLS, ToolProfile
from swelsp_core.spec import mcp_tools
from swelsp_core.tool_manifest import (
    alias_map,
    debug_tool_names,
    edit_tool_names,
    explore_tool_names,
    main_read_tool_names,
    prompt_tool_block,
    resolve_tool_name,
)


def test_manifest_resolves_only_supported_public_names():
    assert resolve_tool_name("mcp__swelsp__read_symbol_definition") == "read_symbol_definition"
    assert resolve_tool_name("read_symbol") == "read_symbol"
    assert resolve_tool_name("read_def") == "read_def"
    assert resolve_tool_name("find_refs") == "find_refs"
    assert resolve_tool_name("find_symbol_references") == "find_symbol_references"
    assert resolve_tool_name("get_code_overview") == "get_code_overview"
    assert resolve_tool_name("get_file_outline") == "get_code_overview"
    assert resolve_tool_name("outline_file") == "get_code_overview"
    assert "read_symbol_definition" not in alias_map()
    assert "read_symbol" not in alias_map(include_canonical=False)


def test_tool_profiles_are_manifest_derived():
    assert ToolProfile.NATIVE_EXPLORE_ONLY == list(explore_tool_names())
    assert ToolProfile.MAIN_READ_TOOLS == list(main_read_tool_names())
    assert set(edit_tool_names()) == set()
    assert set(debug_tool_names()) >= set(SWELSP_TOOLS)


def test_mcp_tools_use_manifest_canonical_names(monkeypatch):
    monkeypatch.delenv("SWELSP_MCP_TOOLS_ALLOWED", raising=False)
    monkeypatch.delenv("SWELSP_MCP_TOOLS_EXCLUDED", raising=False)
    names = [tool["name"] for tool in mcp_tools()]

    assert names == [
        "get_code_overview",
        "read_def",
        "find_refs",
    ]
    for removed in (
        "read_symbol",
        "read_symbol_definition",
        "find_symbol_references",
        "find_related_codes",
        "find_related_test_codes",
        "find_files_by_name",
        "call_graph",
        "trace_callers",
        "trace_callees",
    ):
        assert removed not in names
    assert "outline_file" not in names


def test_mcp_allowed_and_excluded_resolve_supported_manifest_aliases(monkeypatch):
    monkeypatch.setenv("SWELSP_MCP_TOOLS_ALLOWED", "read_def,find_refs,outline_file,find_file_by_name")
    monkeypatch.setenv("SWELSP_MCP_TOOLS_EXCLUDED", "outline_file")

    names = [tool["name"] for tool in mcp_tools()]
    assert names == ["read_def", "find_refs"]


def test_prompt_tool_block_is_manifest_derived():
    block = prompt_tool_block(("read_def", "find_refs"))
    assert "read_def(" in block
    assert "find_refs(" in block
    assert "keyword_filter" in block
    assert "get_code_overview(" not in block
