"""TDD for tool-name unification (spec 2026-06-03, updated 2026-06-09)."""
import json
import os
import subprocess
import sys

from swelsp_core.spec import PUBLIC_TOOL_NAMES, TOOL_NAMES, _ALLOWED_TOOL_ALIASES, TOOL_BY_NAME


def test_canonical_names_all_snake_case():
    """Every public tool name in spec is snake_case."""
    for n in TOOL_NAMES:
        assert n == n.lower(), f"{n!r} is not lower-case"
        assert "-" not in n, f"{n!r} uses dash, expected snake_case"


def test_no_pascalcase_names_remain():
    """PascalCase names must be retired from canonical surface."""
    forbidden = {"OutlineFile", "ReadSymbol", "EditSymbol", "TraceTest"}
    assert forbidden.isdisjoint(set(TOOL_NAMES)), \
        f"PascalCase names still canonical: {forbidden & set(TOOL_NAMES)}"


def test_snake_case_replacements_exist():
    """The canonical snake_case names are present."""
    required = {
        "get_code_overview",
        "read_def",
        "find_refs",
        "trace_analysis",
    }
    missing = required - set(TOOL_NAMES)
    assert not missing, f"Missing snake_case names: {missing}"


def test_find_symbol_retired():
    """find_symbol is no longer a canonical tool name."""
    assert "find_symbol" not in TOOL_NAMES


def test_find_def_retired():
    """find_def is no longer a canonical tool name."""
    assert "find_def" not in TOOL_NAMES


def test_old_read_symbol_retired():
    """read_symbol is no longer a canonical public tool name."""
    assert "read_symbol" not in TOOL_NAMES
    assert "find_symbol_references" not in TOOL_NAMES


def test_aliases_cover_retired_names():
    """_ALLOWED_TOOL_ALIASES maps retired names to current canonical names."""
    assert _ALLOWED_TOOL_ALIASES.get("get_file_outline") == "get_code_overview"
    assert _ALLOWED_TOOL_ALIASES.get("outline_file") == "get_code_overview"
    assert _ALLOWED_TOOL_ALIASES.get("OutlineFile") == "get_code_overview"
    assert _ALLOWED_TOOL_ALIASES.get("TraceTest") == "trace_analysis"
    for old in ("ReadSymbol", "find_symbol", "FindDef", "find_def", "find_symbol_definition", "read_symbol_definition"):
        assert old not in _ALLOWED_TOOL_ALIASES


def test_find_refs_is_canonical_not_alias():
    assert "find_refs" in TOOL_NAMES
    for old in ("FindRefs", "CodeFindRefs", "find_symbol_references"):
        assert old not in _ALLOWED_TOOL_ALIASES


def test_self_references_use_snake_case():
    """Tool descriptions must not embed retired PascalCase self-references."""
    forbidden = ("OutlineFile", "ReadSymbol", "EditSymbol", "TraceTest")
    for name, tool in TOOL_BY_NAME.items():
        for bad in forbidden:
            assert bad not in tool.description, \
                f"tool {name!r} description still contains {bad!r}"


def test_read_def_has_name_path_pattern():
    """read_def requires name_path_pattern, not name_path."""
    tool = TOOL_BY_NAME["read_def"]
    assert "name_path_pattern" in tool.input_schema["properties"]
    assert "name_path_pattern" in tool.input_schema["required"]


def test_reference_lookup_schema_has_no_file_scope():
    tool = TOOL_BY_NAME["find_refs"]
    assert tool.input_schema["required"] == ["name_path"]
    assert "name_path" in tool.input_schema["properties"]
    assert "keyword_filter" in tool.input_schema["properties"]
    assert "keyword_filter" not in tool.input_schema["required"]
    assert "relative_path" not in tool.input_schema["properties"]


def _mcp_call(request: dict, env: dict | None = None) -> dict:
    """Send one JSON-RPC request to the MCP server, return parsed response."""
    proc_env = None
    if env:
        proc_env = os.environ.copy()
        proc_env.update(env)
    p = subprocess.run(
        [sys.executable, "-m", "swelsp_core.mcp_server"],
        input=json.dumps(request) + "\n",
        capture_output=True,
        text=True,
        timeout=15,
        env=proc_env,
    )
    for line in p.stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            return json.loads(line)
    raise AssertionError(f"no JSON in stdout: {p.stdout!r} stderr: {p.stderr!r}")


def test_mcp_tools_list_returns_snake_case():
    resp = _mcp_call({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    tools = resp["result"]["tools"]
    names = [t["name"] for t in tools]
    for n in names:
        assert n == n.lower(), f"MCP tools/list returned non-snake_case {n!r}"
    forbidden = {"OutlineFile", "ReadSymbol", "EditSymbol", "TraceTest", "read_symbol", "find_symbol", "find_def", "read_symbol_definition", "find_symbol_references"}
    assert forbidden.isdisjoint(set(names)), \
        f"MCP still exposes retired names: {forbidden & set(names)}"
    assert names == [
        "get_code_overview",
        "read_def",
        "find_refs",
    ]
    find_refs = next(t for t in tools if t["name"] == "find_refs")
    assert find_refs["inputSchema"]["required"] == ["name_path"]
    assert "keyword_filter" in find_refs["inputSchema"]["properties"]
    assert "relative_path" not in find_refs["inputSchema"]["properties"]


def test_mcp_initialize_instructions_are_harness_neutral():
    resp = _mcp_call({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    instructions = resp["result"]["instructions"]

    assert "Prefer semantic navigation over raw grep/read" in instructions
    assert "dedicated code-navigation agent" in instructions
    assert "overview -> definition -> references" in instructions
    assert "repository-wide discovery" in instructions
    assert "explore" not in instructions.lower()
    assert "main agent" not in instructions.lower()


def test_mcp_initialize_instructions_can_use_explore_subagent_variant():
    resp = _mcp_call(
        {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        {"SWELSP_MCP_INSTRUCTIONS_VARIANT": "explore_subagent"},
    )
    instructions = resp["result"]["instructions"]

    assert "explore subagent" in instructions
    assert "Main agents should use swelsp directly only for lightweight" in instructions
    assert "Explore subagents should be semantic-first" in instructions


def test_mcp_tools_call_rejects_old_public_names():
    for old_name in ("read_symbol", "read_symbol_definition", "find_symbol_references"):
        resp = _mcp_call({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": old_name,
                "arguments": {
                    "relative_path": "pkg/mod.py",
                    "name_path": "Thing",
                    "name_path_pattern": "Thing",
                },
            },
        })
        result = resp["result"]
        assert result["isError"] is True
        text = result["content"][0]["text"]
        assert "unknown tool" in text
        assert "read_def" in text or "find_refs" in text


def test_runtime_alias_normalizes_to_snake_case():
    """Backward-compat dispatch: `_TOOL_NAME_ALIAS` maps retired names to
    canonical snake_case before any branch dispatches."""
    from swelsp_core.runtime import _TOOL_NAME_ALIAS
    assert _TOOL_NAME_ALIAS.get("get_file_outline") == "outline_file"
    assert _TOOL_NAME_ALIAS.get("get_code_overview") == "outline_file"
    assert _TOOL_NAME_ALIAS.get("OutlineFile") == "outline_file"
    for old in ("ReadSymbol", "find_symbol", "FindDef", "find_def", "find_symbol_definition", "read_symbol_definition"):
        assert old not in _TOOL_NAME_ALIAS
    assert _TOOL_NAME_ALIAS.get("TraceTest") == "trace_analysis"


def test_call_graph_aliases_are_public_not_canonical():
    assert "trace_callers" not in TOOL_NAMES
    assert "trace_callees" not in TOOL_NAMES
    assert {"trace_callers", "trace_callees"}.isdisjoint(set(PUBLIC_TOOL_NAMES))


def test_tool_exposed_respects_allowed_whitelist(monkeypatch):
    from swelsp_core.spec import tool_exposed

    monkeypatch.delenv("SWELSP_MCP_TOOLS_ALLOWED", raising=False)
    monkeypatch.delenv("SWELSP_MCP_TOOLS_EXCLUDED", raising=False)

    # codex C3E arm whitelist (codex_c3e_smoke.py config.toml)
    monkeypatch.setenv("SWELSP_MCP_TOOLS_ALLOWED", "get_code_overview,read_def,find_refs")
    assert tool_exposed("read_def")

    monkeypatch.delenv("SWELSP_MCP_TOOLS_ALLOWED", raising=False)
    monkeypatch.setenv("SWELSP_MCP_TOOLS_EXCLUDED", "find_refs")
    assert not tool_exposed("find_refs")
    assert tool_exposed("read_def")
