"""Aider repo-map native function tool for mini-swe-agent.

The mini-swe-agent executor only runs shell actions. This bridge exposes a
native function tool named ``repo_map`` to the model and translates each call
into ``python -m inject.repomap call`` against the current worktree.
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

REPO_MAP_NATIVE_TOOL_NAMES = {"repo_map"}

_ARG_ALIASES = {
    "relativePath": "relative_path",
    "mapTokens": "map_tokens",
}


def _schema(properties: dict[str, dict], required: list[str]) -> dict:
    return {"type": "object", "properties": properties, "required": required}


REPO_MAP_NATIVE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "repo_map",
            "description": (
                "Return an Aider repo-map for the current repository. Use this "
                "as the first broad codebase-navigation step when the relevant "
                "files or symbols are not already known. Provide concise issue "
                "keywords, error text, API names, filenames, or symbols in "
                "query to personalize the ranking. Treat the result as a "
                "read-only structural index for choosing files and symbols to "
                "inspect; always inspect real source files before editing."
            ),
            "parameters": _schema(
                {
                    "query": {
                        "type": "string",
                        "description": (
                            "Issue keywords, error text, API names, filenames, "
                            "or symbols used to focus repo-map ranking."
                        ),
                    },
                    "relative_path": {
                        "type": "string",
                        "description": (
                            "Optional repository-relative file or directory path "
                            "to emphasize in the returned map."
                        ),
                    },
                    "map_tokens": {
                        "type": "integer",
                        "description": (
                            "Approximate token budget for the returned map. "
                            "Default is REPO_MAP_TOKENS or 4096."
                        ),
                    },
                },
                [],
            ),
        },
    }
]

REPO_MAP_NATIVE_TOOL_LIST = [BASH_TOOL] + REPO_MAP_NATIVE_TOOLS


def with_repo_map_native_tools(base_tools: list[dict]) -> list[dict]:
    """Append repo_map to an existing mini-swe-agent native tool surface."""
    merged: list[dict] = []
    seen: set[str] = set()
    for tool in [*base_tools, *REPO_MAP_NATIVE_TOOLS]:
        name = tool.get("function", {}).get("name")
        if not isinstance(name, str) or name in seen:
            continue
        seen.add(name)
        merged.append(tool)
    return merged


def _repo_map_python() -> str:
    return os.getenv("MSWEA_REPO_MAP_PYTHON") or os.getenv("REPO_MAP_PYTHON") or sys.executable


def _repo_map_pythonpath() -> str:
    override = os.getenv("MSWEA_REPO_MAP_PYTHONPATH") or os.getenv("REPO_MAP_PYTHONPATH")
    if override:
        return override
    root = Path(os.getenv("MSWEA_REPO_MAP_SRC") or os.getenv("REPO_MAP_SRC") or "/path/to/repo-map-src")
    if root.name == "src":
        return os.pathsep.join([str(root.parent), str(root)])
    if (root / "src").is_dir():
        return os.pathsep.join([str(root), str(root / "src")])
    return str(root)


def _repo_map_command(subcommand: str) -> str:
    script = os.getenv("MSWEA_REPO_MAP_SCRIPT") or os.getenv("REPO_MAP_SCRIPT")
    if script:
        return f"{shlex.quote(_repo_map_python())} {shlex.quote(script)} {shlex.quote(subcommand)}"
    return f"{shlex.quote(_repo_map_python())} -m inject.repomap {shlex.quote(subcommand)}"


def _canonical_args(args: dict) -> dict:
    args = dict(args)
    for alias, canonical in _ARG_ALIASES.items():
        if alias in args and canonical not in args:
            args[canonical] = args.pop(alias)
    return args


def _build_repo_map_command(args: dict) -> str:
    payload = json.dumps(_canonical_args(args), ensure_ascii=False, separators=(",", ":"))
    env_bits = [
        f"PYTHONPATH={shlex.quote(_repo_map_pythonpath())}${{PYTHONPATH:+:$PYTHONPATH}}",
        'REPO_MAP_CWD="${REPO_MAP_CWD:-${SERENA_CWD:-$PWD}}"',
        "PYTHONNOUSERSITE=1",
        "TQDM_DISABLE=1",
    ]
    env_prefix = " ".join(env_bits)
    return (
        f"printf '%s' {shlex.quote(payload)} | "
        f"{env_prefix} {_repo_map_command('call')}"
    )


def _format_error(format_error_template: str, error_msg: str) -> FormatError:
    return FormatError(
        {
            "role": "user",
            "content": Template(format_error_template, undefined=StrictUndefined).render(
                actions=[], error=error_msg.strip()
            ),
            "extra": {"interrupt_type": "FormatError"},
        }
    )


def parse_toolcall_actions_repo_map_native(tool_calls: list, *, format_error_template: str) -> list[dict]:
    """Parse bash + repo_map native tool calls into shell actions."""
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
        elif name in REPO_MAP_NATIVE_TOOL_NAMES:
            try:
                command_str = _build_repo_map_command(args)
            except Exception as e:
                error_msg += f"Error building command for tool '{name}': {e}."
                command_str = ""
        else:
            allowed = ", ".join(["bash", *sorted(REPO_MAP_NATIVE_TOOL_NAMES)])
            error_msg += f"Unknown tool '{name}'. Available: {allowed}."
            command_str = ""

        if error_msg:
            raise _format_error(format_error_template, error_msg)
        actions.append({"command": command_str, "tool_call_id": tool_call.id, "tool_name": name})
    return actions


def parse_toolcall_actions_repo_map_native_mixed(
    tool_calls: list,
    *,
    format_error_template: str,
    fallback_parser,
) -> list[dict]:
    """Parse repo_map calls and delegate all other calls to another parser."""
    if not tool_calls:
        return fallback_parser(tool_calls, format_error_template=format_error_template)
    actions: list[dict] = []
    for tool_call in tool_calls:
        name = tool_call.function.name
        if name in REPO_MAP_NATIVE_TOOL_NAMES:
            actions.extend(
                parse_toolcall_actions_repo_map_native(
                    [tool_call],
                    format_error_template=format_error_template,
                )
            )
        else:
            actions.extend(fallback_parser([tool_call], format_error_template=format_error_template))
    return actions


__all__ = [
    "REPO_MAP_NATIVE_TOOL_LIST",
    "REPO_MAP_NATIVE_TOOL_NAMES",
    "REPO_MAP_NATIVE_TOOLS",
    "parse_toolcall_actions_repo_map_native",
    "parse_toolcall_actions_repo_map_native_mixed",
    "with_repo_map_native_tools",
]
