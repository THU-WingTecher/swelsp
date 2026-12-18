"""v15-combined-hyperlink: merge token_analysis INTO read_symbol via inline annotation.

Mechanism (single P5 lever vs v15-combined 8t canonical):
  - Drop ``token_analysis`` from the tool list (7 tools instead of 8).
  - Reroute ``read_symbol`` dispatch to the new
    ``read_symbol_hyperlinked`` Serena operator. Every read_symbol call now
    returns the symbol body annotated with
    ``# → <resolved_name_path>@<relative_path>`` on each cross-scope ref.
  - Updated read_symbol description so the agent knows the output is hyper-linked.

Per docs/combined-module/TOKEN_ANALYSIS_DROPOUT_ANALYSIS.md §5 option 3
("collapse the two tools into one"). Targets the failure mode where
token_analysis got 0 calls in v15-combined: agents never formed an explicit
"I want dependencies" intent, so the dep-map information never reached
them. Hyper-linking removes the gate — the dep-map is a side-effect of
every body read.

P7 (parallel-friendly hygiene): self-contained module. Reuses
v15_combined_toolcall's family-aware dispatch and v14_edit_toolcall's
edit-command builder. Shared-file edits limited to:
  - litellm_model.py: one import + two cascade branches (in _query and _parse_actions)
  - serena-agent/src/serena_agent/operators.py: new operator function (additive)
  - serena-agent/src/serena_agent/bridge.py: new ALLOWED_TOOLS entry + dispatch
  - serena-agent/scripts/pilot_swebench_serena.py: env propagation list

Tool surface (7 tools):
  bash
  outline_file, read_symbol*, find_file_by_name        (* now hyper-linked)
  trace_analysis                                       (token_analysis dropped)
  edit_symbol, replace_in_file
"""
from __future__ import annotations

import json
import os
import shlex

from jinja2 import StrictUndefined, Template

from minisweagent.exceptions import FormatError
from minisweagent.models.utils.actions_toolcall import (
    BASH_TOOL,
    CODE_AWARE_TOOL_LIST_V13_MIN,
    REASONING_TOOLS,
    _build_serena_command,
)
from minisweagent.models.utils.v14_edit_toolcall import (
    MIN_EDIT_AWARE_TOOLS,
    MIN_EDIT_TOOL_NAMES,
    _build_edit_command,
)


# v13-min nav tools (excluding bash). We replace the read_symbol entry with
# a hyperlink-aware description so the agent's articulated intent matches
# what the tool actually returns.
_NAV_TOOLS_V13_MIN_NO_BASH = [
    t for t in CODE_AWARE_TOOL_LIST_V13_MIN if t["function"]["name"] != "bash"
]


def _read_symbol_hyperlink_tool() -> dict:
    """The hyperlink-aware read_symbol entry. Same arg shape (name_path,
    relative_path) — only the description changes. Per P2.c the agent
    keeps using the same call shape it was already producing."""
    return {
        "type": "function",
        "function": {
            "name": "read_symbol",
            "description": (
                "Read the source code of a single named symbol (function, method, class, "
                "or variable) by name. Returns the symbol's body with cross-scope identifier "
                "references inline-annotated as `# → name_path@file` so each external symbol "
                "is directly callable as `read_symbol(name_path=..., relative_path=...)`. "
                "Stdlib and locally-defined identifiers are filtered out. Use this whenever "
                "you know the symbol's name and want to read its body — the annotations show "
                "you which other symbols its behavior depends on, no extra tool call needed."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "relative_path": {
                        "type": "string",
                        "description": "Path to the source file, relative to the project root.",
                    },
                    "name_path": {
                        "type": "string",
                        "description": (
                            "Symbol name, optionally namespaced with '/' for nesting "
                            "(e.g. 'MyClass/my_method' or 'helper_function')."
                        ),
                    },
                },
                "required": ["relative_path", "name_path"],
            },
        },
    }


# Build NAV with read_symbol replaced.
_NAV_TOOLS_HYPERLINK = []
for t in _NAV_TOOLS_V13_MIN_NO_BASH:
    if t["function"]["name"] == "read_symbol":
        _NAV_TOOLS_HYPERLINK.append(_read_symbol_hyperlink_tool())
    else:
        _NAV_TOOLS_HYPERLINK.append(t)

_NAV_TOOL_NAMES = {t["function"]["name"] for t in _NAV_TOOLS_HYPERLINK}

# Drop token_analysis from REASONING_TOOLS (its capability is now folded
# into read_symbol's output). Keep trace_analysis.
_REASONING_TOOLS_NO_TOKEN = [
    t for t in REASONING_TOOLS if t["function"]["name"] != "token_analysis"
]
_REASONING_TOOL_NAMES = {t["function"]["name"] for t in _REASONING_TOOLS_NO_TOKEN}

COMBINED_HYPERLINK_TOOL_LIST = (
    [BASH_TOOL]
    + _NAV_TOOLS_HYPERLINK
    + _REASONING_TOOLS_NO_TOKEN
    + MIN_EDIT_AWARE_TOOLS
)
COMBINED_HYPERLINK_TOOL_NAMES = (
    _NAV_TOOL_NAMES | _REASONING_TOOL_NAMES | MIN_EDIT_TOOL_NAMES
)


def v15_edit_opt_enabled() -> bool:
    """v15-edit-opt: canonical-of-record (V15_EDIT_OPT_REPORT.md).

    7-tool surface with hyper-linked read_symbol (cross-file annotations
    only). The bridge appends a POST_EDIT_CONTEXT section (`git diff -U30`)
    on successful edits, and SERENA_FAIL_PAYLOAD=current_body enriches
    failed-edit responses — both forwarded by the pilot script when this
    flag is set. The cue-stripped overlay carries no IF-AN-EDIT-FAILS
    prompt prescription (per P8).
    """
    return os.getenv("MSWEA_V15_EDIT_OPT") == "1"


def v15_edit_opt_samefile_enabled() -> bool:
    """v15-edit-opt-samefile (the `hyperlink` experiment): same-file
    (def-outside-body) hyperlinks restored on top of the v15-edit-opt
    substrate.

    Mechanism: SAME tool surface and bridge enrichments as v15-edit-opt
    (POST_EDIT_CONTEXT + SERENA_FAIL_PAYLOAD, cue-stripped overlay), but
    the read_symbol filter is the v0 full-filter (annotates same-file
    def-outside-body refs AND cross-file refs; only intra-target-body refs
    — params, nested defs, self-refs — are filtered).

    Hypothesis (V15_COMBINED_HYPERLINK_REPORT.md §6.5): cross-file-only
    filtering pulls the agent away from same-file structural verification.
    The original v0 (full filter, no anchors) lost; this iteration tests
    whether v15-edit-opt's anchors make the denser annotations safe.
    """
    return os.getenv("MSWEA_V15_EDIT_OPT_SAMEFILE") == "1"


def _build_serena_command_with_hyperlink(tool_name: str, args: dict) -> str:
    """Reroute read_symbol -> read_symbol_hyperlinked. Delegate everything
    else to the existing _build_serena_command."""
    if tool_name == "read_symbol":
        from minisweagent.models.utils.actions_toolcall import serena_call_prefix
        return (
            f"{serena_call_prefix()} read_symbol_hyperlinked "
            f"--name_path {shlex.quote(args['name_path'])} "
            f"--relative_path {shlex.quote(args['relative_path'])}"
        )
    return _build_serena_command(tool_name, args)


def parse_toolcall_actions_v15_combined_hyperlink(
    tool_calls: list, *, format_error_template: str
) -> list[dict]:
    """v15-combined-hyperlink dispatcher. Family routing identical to
    v15_combined except read_symbol is rerouted to the hyperlink backend.
    """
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
        elif name in _NAV_TOOL_NAMES or name in _REASONING_TOOL_NAMES:
            try:
                command_str = _build_serena_command_with_hyperlink(name, args)
            except KeyError as e:
                error_msg += f"Missing required argument {e} for tool '{name}'."
                command_str = ""
            except Exception as e:
                error_msg += f"Error building command for tool '{name}': {e}."
                command_str = ""
        elif name in MIN_EDIT_TOOL_NAMES:
            try:
                command_str = _build_edit_command(name, args)
            except KeyError as e:
                error_msg += f"Missing required argument {e} for tool '{name}'."
                command_str = ""
            except Exception as e:
                error_msg += f"Error building command for tool '{name}': {e}."
                command_str = ""
        else:
            allowed = sorted(COMBINED_HYPERLINK_TOOL_NAMES)
            error_msg += f"Unknown tool '{name}'. Available: bash, {', '.join(allowed)}."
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
        actions.append(
            {
                "command": command_str,
                "tool_call_id": tool_call.id,
                "tool_name": name,
            }
        )
    return actions


__all__ = [
    "COMBINED_HYPERLINK_TOOL_LIST",
    "COMBINED_HYPERLINK_TOOL_NAMES",
    "parse_toolcall_actions_v15_combined_hyperlink",
    "v15_edit_opt_enabled",
    "v15_edit_opt_samefile_enabled",
]
