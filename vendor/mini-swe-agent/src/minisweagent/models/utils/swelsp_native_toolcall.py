"""Swelsp native function tools for mini-swe-agent.

The mini-swe-agent executor runs shell commands, while swelsp exposes its
semantic tools through ``swelsp_core.cli call``. This module bridges the two:
model function calls named like the public swelsp tools are translated into
shell commands that invoke the canonical swelsp runtime. No MCP server is used.
"""
from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path

from jinja2 import StrictUndefined, Template

from minisweagent.exceptions import FormatError
from minisweagent.models.utils.actions_toolcall import BASH_TOOL

SWELSP_NATIVE_TOOL_NAMES = {"get_code_overview", "read_def", "find_refs"}

_REQUIRED_ARGS = {
    "get_code_overview": ("relative_path",),
    "read_def": ("name_path_pattern",),
    "find_refs": ("name_path",),
}


# optional additions to the swelsp-native surface, each behind its
# own env gate so the canonical 4-tool arm stays byte-identical when unset.


def trace_tool_enabled() -> bool:
    """MSWEA_SWELSP_TRACE_TOOL=1 — add trace_analysis (run failing test +
    structured traceback frame table via the serena bridge)."""
    return os.getenv("MSWEA_SWELSP_TRACE_TOOL") == "1"


def swelsp_active_tool_names() -> set[str]:
    names = set(SWELSP_NATIVE_TOOL_NAMES)
    if trace_tool_enabled():
        names.add("trace_analysis")
    return names

_ARG_ALIASES = {
    "relativePath": "relative_path",
    "namePath": "name_path",
    "namePathPattern": "name_path_pattern",
    "keywordFilter": "keyword_filter",
    "showAll": "show_all",
}


def _schema(properties: dict[str, dict], required: list[str]) -> dict:
    return {"type": "object", "properties": properties, "required": required}


SWELSP_NATIVE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_code_overview",
            "description": (
                "Outline a source file: its classes, functions, and methods "
                "with line ranges, no bodies. Use before reading any unseen "
                "file — copy a returned symbol name straight into "
                "read_def(name_path_pattern=...)."
            ),
            "parameters": _schema(
                {
                    "relative_path": {
                        "type": "string",
                        "description": (
                            "Source file or directory relative to the project "
                            "root. Prefer concrete source files."
                        ),
                    },
                },
                ["relative_path"],
            ),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_def",
            "description": (
                "Locate a symbol's definition project-wide AND return its "
                "full numbered source body in one call. LSP-grounded — "
                "resolves inheritance, re-exports, and aliases that text "
                "search cannot. Pass a LIST of names to read several symbols "
                "in one call. Use this, never grep 'class Foo'/'def foo', to "
                "read definitions."
            ),
            "parameters": _schema(
                {
                    "name_path_pattern": {
                        "anyOf": [
                            {"type": "string"},
                            {"type": "array", "items": {"type": "string"}, "maxItems": 8},
                        ],
                        "description": (
                            "Symbol name or 'Class/method' path ('Class.method' "
                            "also accepted). A LIST batches several reads — one "
                            "section per name."
                        ),
                    },
                    "relative_path": {
                        "type": "string",
                        "description": (
                            "File or directory scope, relative to the project "
                            "root. Pass it whenever you know where the symbol "
                            "lives — it keeps same-named definitions elsewhere "
                            "out of the result."
                        ),
                    },
                    "show_all": {
                        "type": "boolean",
                        "description": (
                            "By default many matches return a names-only list. "
                            "show_all=true inlines every match's header and "
                            "body up to an output budget — scope with "
                            "relative_path so more bodies fit."
                        ),
                    },
                },
                ["name_path_pattern"],
            ),
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_refs",
            "description": (
                "List every true call site, import, or reference of a symbol "
                "project-wide. LSP-grounded — no false positives from "
                "comments or strings, unlike grep 'foo('. Use for 'who calls "
                "this?' and signature refactors. Pass a LIST to look up "
                "several symbols in one call."
            ),
            "parameters": _schema(
                {
                    "name_path": {
                        "anyOf": [
                            {"type": "string"},
                            {"type": "array", "items": {"type": "string"}, "maxItems": 8},
                        ],
                        "description": (
                            "Exact symbol name or 'Class/method' path. A LIST "
                            "batches several lookups."
                        ),
                    },
                    "keyword_filter": {
                        "type": "string",
                        "description": (
                            "Optional comma-separated keywords; keep only "
                            "callers whose body contains every keyword."
                        ),
                    },
                },
                ["name_path"],
            ),
        },
    },
]


TRACE_TOOL = {
    "type": "function",
    "function": {
        "name": "trace_analysis",
        "description": (
            "Run a failing test command and parse its output into a "
            "structured frame table: each in-package stack frame is mapped "
            "to its enclosing Class/method and file path, and the failing "
            "test's source body is included. Pass test_command (e.g. "
            "'pytest tests/test_foo.py::test_bar -x') and the tool executes "
            "it, captures stdout+stderr, and parses the traceback in one "
            "step. Use it to reproduce the issue and locate the fault site "
            "before reading code."
        ),
        "parameters": _schema(
            {
                "test_command": {
                    "type": "string",
                    "description": "Shell command that runs the failing test (preferred).",
                },
                "body": {
                    "type": "string",
                    "description": "Alternative: pre-captured test output to parse.",
                },
            },
            [],
        ),
    },
}

SWELSP_NATIVE_TOOL_LIST = [BASH_TOOL] + SWELSP_NATIVE_TOOLS


def swelsp_native_tool_list() -> list[dict]:
    """Active swelsp-native surface: base 4 tools plus gated additions."""
    tools = list(SWELSP_NATIVE_TOOL_LIST)
    if trace_tool_enabled():
        tools.append(TRACE_TOOL)
    return tools


def with_swelsp_native_tools(base_tools: list[dict]) -> list[dict]:
    """Append swelsp native tools to an existing tool surface.

    ``base_tools`` may already include bash/edit/code-navigation tools. Preserve
    their order and definitions, then append read_def/find_refs/get_code_overview
    unless a tool of the same name is already present.
    """
    merged: list[dict] = []
    seen: set[str] = set()
    for tool in [*base_tools, *SWELSP_NATIVE_TOOLS]:
        name = tool.get("function", {}).get("name")
        if not isinstance(name, str) or name in seen:
            continue
        seen.add(name)
        merged.append(tool)
    return merged


def _swelsp_python() -> str:
    return os.getenv("MSWEA_SWELSP_PYTHON") or os.getenv("SWELSP_PYTHON") or sys.executable


def _swelsp_core_src() -> str:
    return (
        os.getenv("MSWEA_SWELSP_CORE_SRC")
        or os.getenv("SWELSP_CORE_SRC")
        or str(Path(__file__).resolve().parents[6] / "src")
    )


def _canonical_args(args: dict) -> dict:
    args = dict(args)
    for alias, canonical in _ARG_ALIASES.items():
        if alias in args and canonical not in args:
            args[canonical] = args.pop(alias)
    return args


def _build_trace_command(args: dict) -> str:
    """trace_analysis routes to the serena bridge's analyze_trace verb
    (not swelsp_core). serena_call_prefix() keeps it Docker-safe."""
    from minisweagent.models.utils.actions_toolcall import serena_call_prefix
    sc = serena_call_prefix()
    test_cmd = args.get("test_command")
    if test_cmd:
        return f"( {test_cmd} ) 2>&1 | {sc} analyze_trace"
    body = args.get("body")
    if body is not None:
        return f"printf '%s' {shlex.quote(body)} | {sc} analyze_trace"
    return "echo 'trace_analysis: must pass test_command or body' >&2; false"


def _build_swelsp_command(tool_name: str, args: dict) -> str:
    args = _canonical_args(args)
    if tool_name == "trace_analysis":
        return _build_trace_command(args)
    missing = [name for name in _REQUIRED_ARGS[tool_name] if name not in args or args[name] in (None, "")]
    if missing:
        raise KeyError(", ".join(missing))

    allowed = "get_code_overview,read_def,find_refs"
    payload = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
    # Circuit breaker: a cold language server (jdtls/gopls on big
    # repos) can outlast the docker-exec budget, which used to kill the
    # WHOLE observation with a raw exception (29x GCO docker_timeouts in
    # combined M300). Cap the tool itself below that budget and return a
    # degraded, actionable message on expiry instead.
    tool_timeout = os.getenv("MSWEA_SWELSP_TOOL_TIMEOUT", "100")
    import math
    if not math.isfinite(float(tool_timeout)) or float(tool_timeout) <= 25:
        raise ValueError("semantic tool timeout must exceed 25s")
    backend_budget = min(150, float(tool_timeout) - 25)
    env_bits = [
        f"SWELSP_SEMANTIC_BUDGET_S={backend_budget}",
        f"PYTHONPATH={shlex.quote(_swelsp_core_src())}${{PYTHONPATH:+:$PYTHONPATH}}",
        'SERENA_CWD="${SERENA_CWD:-$PWD}"',
        f"SWELSP_MCP_TOOLS_ALLOWED={allowed}",
    ]
    env_prefix = " ".join(env_bits)
    degraded_msg = (
        f"{tool_name} timed out after {tool_timeout}s — the language server "
        "is most likely still indexing this repository. Continue with bash "
        "for now (ls/grep for orientation) and retry this tool a bit later; "
        "it usually succeeds once indexing finishes."
    )
    return (
        f"printf '%s' {shlex.quote(payload)} | "
        f"{env_prefix} timeout {shlex.quote(tool_timeout)} "
        f"{shlex.quote(_swelsp_python())} -m swelsp_core.cli call {shlex.quote(tool_name)}"
        f"; _rc=$?; if [ $_rc -eq 124 ]; then echo {shlex.quote(degraded_msg)}; exit 124; "
        f"elif [ $_rc -ne 0 ]; then exit $_rc; fi"
    )


def parse_toolcall_actions_swelsp_native(tool_calls: list, *, format_error_template: str) -> list[dict]:
    """Parse bash + swelsp native tool calls into shell actions."""
    if not tool_calls:
        raise FormatError(
            {
                "role": "user",
                "content": Template(format_error_template, undefined=StrictUndefined).render(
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

        if name == "bash":
            if "command" not in args:
                error_msg += "Missing 'command' argument in bash tool call."
            command_str = args.get("command", "")
        elif name in swelsp_active_tool_names():
            try:
                command_str = _build_swelsp_command(name, args)
            except KeyError as e:
                error_msg += f"Missing required argument {e} for tool '{name}'."
                command_str = ""
            except Exception as e:
                error_msg += f"Error building command for tool '{name}': {e}."
                command_str = ""
        else:
            allowed = ", ".join(["bash", *sorted(swelsp_active_tool_names())])
            error_msg += f"Unknown tool '{name}'. Available: {allowed}."
            command_str = ""

        if error_msg:
            raise FormatError(
                {
                    "role": "user",
                    "content": Template(format_error_template, undefined=StrictUndefined).render(
                        actions=[], error=error_msg.strip()
                    ),
                    "extra": {"interrupt_type": "FormatError"},
                }
            )
        actions.append({"command": command_str, "tool_call_id": tool_call.id, "tool_name": name})
    return actions


def parse_toolcall_actions_swelsp_native_mixed(
    tool_calls: list,
    *,
    format_error_template: str,
    fallback_parser,
) -> list[dict]:
    """Parse swelsp native tools plus another native mini-swe-agent surface.

    This is used when edit/hyperlink tools are enabled: bash and swelsp calls
    are handled here, while edit/read_symbol/trace tools are delegated to the
    existing parser one call at a time so mixed tool responses preserve order.
    """
    if not tool_calls:
        return parse_toolcall_actions_swelsp_native(tool_calls, format_error_template=format_error_template)
    actions: list[dict] = []
    for tool_call in tool_calls:
        name = tool_call.function.name
        if name == "bash" or name in swelsp_active_tool_names():
            actions.extend(
                parse_toolcall_actions_swelsp_native([tool_call], format_error_template=format_error_template)
            )
        else:
            actions.extend(fallback_parser([tool_call], format_error_template=format_error_template))
    return actions


__all__ = [
    "SWELSP_NATIVE_TOOL_LIST",
    "SWELSP_NATIVE_TOOL_NAMES",
    "SWELSP_NATIVE_TOOLS",
    "parse_toolcall_actions_swelsp_native",
    "parse_toolcall_actions_swelsp_native_mixed",
    "with_swelsp_native_tools",
]
