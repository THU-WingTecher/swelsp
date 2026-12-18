"""Canonical swelsp tool specification — **ForClaudeCode** descriptions.

Adapters render from this file instead of carrying hand-written copies of
tool descriptions, argument schemas, or tool-name lists.

NOTE — harness-specific descriptions (opt48, 2026-05-19):
The ``description`` fields below explicitly reference Claude Code's built-in
tool names (``Read``, ``Grep``, ``Edit``, ``Bash``) in their displacement
guidance (e.g. "Prefer this over `Read` with offset/limit ..."). When
porting to OpenCode, fork this file as ``spec_for_opencode.py`` and rewrite
the description bodies to name OpenCode's equivalents (``read``, ``grep``,
``edit``, ``bash`` — different conventions and capabilities). The tool
*names* and *input_schemas* are harness-neutral; only the descriptions
need to be harness-tuned.

System prompt counterpart for the Claude Code harness:
``experiments/swelsp-kit-baseline/system_prompt_ForClaudeCode.md``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from swelsp_core.tool_manifest import alias_map, mcp_tool_names, resolve_tool_name


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    opencode: bool = True
    claude_code: bool = True


def _schema(properties: dict[str, dict[str, Any]], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
    }


TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="get_code_overview",
        description=(
            "Outline one concrete source file (classes/functions/methods with "
            "line ranges, no bodies), or a bounded recursive overview when "
            "given a directory/repo root. Use it for a first look at an "
            "unfamiliar file. If you already know the symbol name, use "
            "`read_def` to locate a symbol. If "
            "no symbols are found the file may be module-level code or "
            "unsupported syntax — fall back to read/search. Returns entries "
            "like: [Class] MyParser L10-L85, [Method] MyParser/parse L12-L40."
        ),
        input_schema=_schema(
            {
                "relative_path": {
                    "type": "string",
                    "description": (
                        "Source file path, source directory, or repo root, "
                        "relative to the project root. Prefer concrete source "
                        "files. Directories return a bounded recursive overview "
                        "only for broad source-tree browsing (e.g. "
                        "'src/utils/parser.py', 'src', '.')."
                    ),
                },
            },
            ["relative_path"],
        ),
    ),
    ToolSpec(
        name="read_def",
        description=(
            "Find the definitions of a symbol and return the body. Call "
            "several read_defs in parallel rather than one-by-one, and pass "
            "relative_path whenever you know the file or directory — it keeps "
            "same-named definitions from unrelated parts of the repo out of "
            "your context. Prefer this over grep for `class Foo`/`def foo`: "
            "it returns the actual definition, not comment/docstring/string "
            "matches. Dotted `Class.method` normalizes to `Class/method`; Go "
            "receiver style and Rust impl style recover to the flat method "
            "name."
        ),
        input_schema=_schema(
            {
                "name_path_pattern": {
                    "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}, "maxItems": 8}],
                    "description": "Symbol name pattern (supports glob-like matching). Pass a LIST of names to look up several symbols in one call (each gets its own section; one body per symbol).",
                },
                "relative_path": {
                    "type": "string",
                    "description": (
                        "Recommended whenever you can name a file or directory "
                        "(relative to the project root): restrict the search "
                        "to it. Scoping keeps the output to the definitions "
                        "you actually care about — an unscoped pattern "
                        "searches the whole repo and can pull many same-named, "
                        "unrelated definitions into your context. Omit it only "
                        "when you genuinely don't know where the symbol lives."
                    ),
                },
                "show_all": {
                    "type": "boolean",
                    "description": (
                        "When the pattern matches many definitions, read_def "
                        "returns a names-only list. Pass show_all=true to list "
                        "every match instead: all headers (location, kind, "
                        "line range) are always included, and full bodies are "
                        "inlined up to an output budget — matches beyond the "
                        "budget keep their header plus an omitted-bodies note, "
                        "and each can be read in full via "
                        "read_def(name_path_pattern=<exact name from the "
                        "list>). If you use show_all=true, scope it with "
                        "relative_path so more bodies fit the budget."
                    ),
                },
            },
            ["name_path_pattern"],
        ),
    ),
    ToolSpec(
        name="find_refs",
        description=(
            "Find every call, import, or reference of a KNOWN symbol — "
            "LSP-grounded, so it skips the comment/docstring/string false "
            "positives a grep for `foo(` would hit. Pass the symbol as "
            "`name_path` (copy it from get_code_overview/read_def; no "
            "defining file path needed). Optional `keyword_filter`: "
            "comma-separated words keeping only callers whose body contains "
            "all of them — a filter for known targets, not a way to find "
            "missing ones.\n"
            "\n"
            "Returns: a directory-tree impact map (containing symbols + short "
            "reference snippets; large results truncated with explicit "
            "`(N more)` markers). Follow up with parallel read_def calls on "
            "the relevant callers. If lookup reports `target not found`, "
            "locate the definition first via read_def or the listed similar "
            "symbols — do not retry blindly. Dotted `Class.method`, Ruby "
            "`Class#method`, and `A::B` are auto-normalized."
        ),
        input_schema=_schema(
            {
                "name_path": {
                    "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}, "maxItems": 8}],
                    "description": (
                        "Exact defining symbol name or name_path, preferably copied "
                        "from get_code_overview/read_def (e.g. 'MyParser/parse', "
                        "'parse_config'). Dotted form 'Class.method', Ruby "
                        "'Class#method', and qualified form 'A::B' are accepted "
                        "and normalized to slash name_paths."
                    ),
                },
                "keyword_filter": {
                    "type": "string",
                    "description": (
                        "Optional comma-separated plain-text keywords. When set, "
                        "find_refs returns only references whose containing symbol "
                        "body contains every keyword, case-insensitively. Example: "
                        "'timeline,VersionedInterval'."
                    ),
                },
            },
            ["name_path"],
        ),
    ),
    ToolSpec(
        name="trace_analysis",
        description=(
            "Run a failing test command and parse the traceback into structured "
            "in-package frames (skipping stdlib/third-party noise), including the "
            "failing test's source body inline.\n"
            "\n"
            "Use this when:\n"
            "- You have a reproduction like `pytest -x tests/test_foo.py::test_bar`.\n"
            "- You'd otherwise run pytest in Bash and manually parse the "
            "traceback to find the failing file:line:function.\n"
            "\n"
            "Prefer this over `Bash` + manual parsing for any specific failing "
            "test — it replaces the 'run test → grep output → sed to function' "
            "chain with one structured call."
        ),
        input_schema=_schema(
            {
                "test_command": {
                    "type": "string",
                    "description": "Shell command to run and parse (e.g. 'pytest -x tests/test_foo.py::test_bar').",
                },
                "body": {
                    "type": "string",
                    "description": "Pre-captured traceback text, alternative to test_command.",
                },
            },
            [],
        ),
    ),
)

TOOL_BY_NAME = {tool.name: tool for tool in TOOLS}
TOOL_NAMES = tuple(tool.name for tool in TOOLS)
OPENCODE_TOOL_NAMES = tuple(tool.name for tool in TOOLS if tool.opencode)
CLAUDE_CODE_TOOL_NAMES = tuple(tool.name for tool in TOOLS if tool.claude_code)


def public_tool_metadata(name: str) -> dict[str, Any]:
    if name in TOOL_BY_NAME:
        tool = TOOL_BY_NAME[name]
        return {
            "name": tool.name,
            "description": tool.description,
            "input_schema": tool.input_schema,
            "opencode": tool.opencode,
            "claude_code": tool.claude_code,
        }
    raise KeyError(name)


PUBLIC_TOOL_NAMES = mcp_tool_names(include_internal=True)
OPENCODE_PUBLIC_TOOL_NAMES = PUBLIC_TOOL_NAMES
CLAUDE_CODE_PUBLIC_TOOL_NAMES = PUBLIC_TOOL_NAMES

_ALLOWED_TOOL_ALIASES = alias_map(include_canonical=False)


def mcp_tools() -> list[dict[str, Any]]:
    # opt36: optional env-controlled tool subset (SWELSP_MCP_TOOLS_ALLOWED).
    # Reduces the MCP descriptors injected into the system prefix when only
    # a subset of tools are in scope for the current experiment.
    import os
    allowed_env = os.environ.get("SWELSP_MCP_TOOLS_ALLOWED", "").strip()
    allowed: set[str] | None = None
    if allowed_env:
        allowed = {
            resolve_tool_name(t.strip())
            for t in allowed_env.split(",")
            if t.strip()
        }
    excluded_env = os.environ.get("SWELSP_MCP_TOOLS_EXCLUDED", "").strip()
    excluded = {
        resolve_tool_name(t.strip())
        for t in excluded_env.split(",")
        if t.strip()
    }
    tools = []
    for name in PUBLIC_TOOL_NAMES:
        meta = public_tool_metadata(name)
        if meta["name"] in excluded:
            continue
        if meta["claude_code"] and (allowed is None or meta["name"] in allowed):
            tools.append(
                {
                    "name": meta["name"],
                    "description": meta["description"],
                    "inputSchema": meta["input_schema"],
                }
            )
    return tools


def tool_exposed(name: str) -> bool:
    """Whether the tool is in the MCP surface under the current
    SWELSP_MCP_TOOLS_ALLOWED / SWELSP_MCP_TOOLS_EXCLUDED env filters.
    Output hints and server instructions must not recommend tools the
    agent cannot call."""
    canonical = resolve_tool_name(name)
    return any(t["name"] == canonical for t in mcp_tools())
