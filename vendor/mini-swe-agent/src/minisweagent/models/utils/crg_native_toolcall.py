"""CRG (code-review-graph) native function tools for mini-swe-agent.

Mirrors the swelsp_native_toolcall.py pattern: model function calls named
after CRG tools are translated into shell commands that invoke
code_review_graph tool functions directly via a thin Python CLI wrapper.
No MCP server is used — graph.db is loaded on each call.

Three core tools:
  - crg_get_minimal_context: ultra-compact context for token-efficient workflows
  - crg_semantic_search: keyword + FTS5 search across graph nodes
  - crg_query_graph: predefined graph queries (callers_of, callees_of, etc.)
"""
from __future__ import annotations

import json
import os
import shlex

from jinja2 import StrictUndefined, Template

from minisweagent.exceptions import FormatError

CRG_NATIVE_TOOL_NAMES = {
    "crg_get_minimal_context",
    "crg_semantic_search",
    "crg_query_graph",
}

_REQUIRED_ARGS = {
    "crg_get_minimal_context": (),
    "crg_semantic_search": ("query",),
    "crg_query_graph": ("pattern", "target"),
}

_CRG_TO_FUNC = {
    "crg_get_minimal_context": "get_minimal_context",
    "crg_semantic_search": "semantic_search_nodes",
    "crg_query_graph": "query_graph",
}


def _schema(properties: dict[str, dict], required: list[str]) -> dict:
    return {"type": "object", "properties": properties, "required": required}


CRG_NATIVE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "crg_get_minimal_context",
            "description": (
                "Get ultra-compact context from the code knowledge graph (~100 "
                "tokens). Returns graph stats, top communities, risk score, and "
                "suggested next tools. Use as your FIRST call to orient yourself "
                "in a new codebase before deeper exploration."
            ),
            "parameters": _schema(
                {
                    "task": {
                        "type": "string",
                        "description": (
                            "Natural language description of what you are doing "
                            "(e.g. 'fix login timeout bug', 'review PR #42')."
                        ),
                    },
                    "changed_files": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Explicit changed files (relative to repo root). "
                            "Auto-detected from git diff if omitted."
                        ),
                    },
                },
                [],
            ),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "crg_semantic_search",
            "description": (
                "Search the code knowledge graph for functions, classes, files, "
                "and types by name or keyword. Uses FTS5 BM25 ranking — more "
                "precise than grep for finding definitions and symbols across "
                "the entire codebase. Returns ranked results with file paths "
                "and line numbers."
            ),
            "parameters": _schema(
                {
                    "query": {
                        "type": "string",
                        "description": (
                            "Search string to match against node names and "
                            "qualified names (e.g. 'parse_config', 'HttpClient')."
                        ),
                    },
                    "kind": {
                        "type": "string",
                        "description": (
                            "Optional filter by node kind: File, Class, "
                            "Function, Type, or Test."
                        ),
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum results to return (default: 20).",
                    },
                },
                ["query"],
            ),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "crg_query_graph",
            "description": (
                "Run a predefined graph query to trace relationships: who "
                "calls a function, what it calls, what imports a file, what "
                "inherits from a class, etc. Patterns: callers_of, callees_of, "
                "imports_of, importers_of, children_of, tests_for, "
                "inheritors_of, file_summary."
            ),
            "parameters": _schema(
                {
                    "pattern": {
                        "type": "string",
                        "description": (
                            "Query pattern. One of: callers_of, callees_of, "
                            "imports_of, importers_of, children_of, tests_for, "
                            "inheritors_of, file_summary."
                        ),
                    },
                    "target": {
                        "type": "string",
                        "description": (
                            "The node name, qualified name, or file path to "
                            "query about (e.g. 'MyClass', 'utils.py::parse')."
                        ),
                    },
                },
                ["pattern", "target"],
            ),
        },
    },
]


def with_crg_native_tools(base_tools: list[dict]) -> list[dict]:
    """Append CRG native tools to an existing tool surface.

    Preserves existing tools' order and definitions, then appends CRG tools
    unless a tool of the same name is already present.
    """
    merged: list[dict] = []
    seen: set[str] = set()
    for tool in [*base_tools, *CRG_NATIVE_TOOLS]:
        name = tool.get("function", {}).get("name")
        if not isinstance(name, str) or name in seen:
            continue
        seen.add(name)
        merged.append(tool)
    return merged


def _crg_site_packages() -> str:
    return os.getenv(
        "MSWEA_CRG_SITE_PACKAGES",
        "/path/to/code-review-graph/lib/python3.12/site-packages",
    )


def _crg_python() -> str:
    return os.getenv("MSWEA_CRG_PYTHON", "python3")


def _build_crg_command(tool_name: str, args: dict) -> str:
    """Build a shell command that invokes a CRG tool function directly.

    Uses a one-liner Python invocation that imports the CRG tool function,
    calls it with the provided args, and prints JSON output.
    """
    args = dict(args)
    missing = [
        name for name in _REQUIRED_ARGS[tool_name]
        if name not in args or args[name] in (None, "")
    ]
    if missing:
        raise KeyError(", ".join(missing))

    func_name = _CRG_TO_FUNC[tool_name]

    if func_name == "get_minimal_context":
        module = "code_review_graph.tools.context"
    elif func_name in ("semantic_search_nodes", "query_graph"):
        module = "code_review_graph.tools.query"
    else:
        module = "code_review_graph.tools.query"

    repo_root = os.environ.get("CRG_REPO_ROOT", "")
    if repo_root:
        args["repo_root"] = repo_root

    payload = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
    site_packages = _crg_site_packages()
    python = _crg_python()

    path_insert = f"sys.path.insert(0,{site_packages!r});" if site_packages else ""
    py_script = (
        f"import sys,json;"
        f"{path_insert}"
        f"from {module} import {func_name};"
        f"a=json.loads(sys.stdin.read());"
        f"r={func_name}(**a);"
        f"print(json.dumps(r,default=str,ensure_ascii=False))"
    )

    return (
        f"printf '%s' {shlex.quote(payload)} | "
        f"{shlex.quote(python)} -c {shlex.quote(py_script)}"
    )


def parse_toolcall_actions_crg_native(
    tool_calls: list,
    *,
    format_error_template: str,
) -> list[dict]:
    """Parse CRG native tool calls into shell actions."""
    if not tool_calls:
        raise FormatError(
            {
                "role": "user",
                "content": Template(
                    format_error_template, undefined=StrictUndefined
                ).render(
                    error=(
                        "No tool calls found in the response. Every response "
                        "MUST include at least one tool call."
                    ),
                    actions=[],
                ),
                "extra": {"interrupt_type": "FormatError"},
            }
        )

    actions = []
    for tool_call in tool_calls:
        name = tool_call.function.name
        error_msg = ""
        args: dict = {}
        try:
            args = json.loads(tool_call.function.arguments)
        except Exception as e:
            error_msg = f"Error parsing tool call arguments: {e}."
        if not isinstance(args, dict):
            error_msg += "Tool arguments must be a JSON object."
            args = {}

        if name in CRG_NATIVE_TOOL_NAMES:
            try:
                command_str = _build_crg_command(name, args)
            except KeyError as e:
                error_msg += f"Missing required argument {e} for tool '{name}'."
                command_str = ""
            except Exception as e:
                error_msg += f"Error building command for tool '{name}': {e}."
                command_str = ""
        else:
            error_msg += (
                f"Unknown CRG tool '{name}'. "
                f"Available: {', '.join(sorted(CRG_NATIVE_TOOL_NAMES))}."
            )
            command_str = ""

        if error_msg:
            raise FormatError(
                {
                    "role": "user",
                    "content": Template(
                        format_error_template, undefined=StrictUndefined
                    ).render(actions=[], error=error_msg.strip()),
                    "extra": {"interrupt_type": "FormatError"},
                }
            )
        actions.append({
            "command": command_str,
            "tool_call_id": tool_call.id,
            "tool_name": name,
        })
    return actions


__all__ = [
    "CRG_NATIVE_TOOL_NAMES",
    "CRG_NATIVE_TOOLS",
    "parse_toolcall_actions_crg_native",
    "with_crg_native_tools",
]
