"""v14-edit: edit-related code-aware tool surface.

Self-contained module so v14-edit work does not collide with the v13 /
v14-navigation / v14-reasoning / v15a edits in ``actions_toolcall.py``.
Imported only when ``MSWEA_V14_EDIT_TOOLS=1`` is set; default behavior is
unchanged.

Tool list (bash + 5 edit-aware wrappers; total 6 — density-matched to v13):

    edit_symbol         -> serena-call replace_symbol_body
    add_after_symbol    -> serena-call insert_after_symbol
    add_before_symbol   -> serena-call insert_before_symbol
    write_file          -> serena-call create_text_file
    replace_in_file     -> serena-call replace_content

Per ``docs/edit-module/V14_EDITING_PLAN.md`` (P5 single mechanism): registration only.
No system_template prescription, no heredoc ban, no bootstrap.
"""
from __future__ import annotations

import json
import shlex

from jinja2 import StrictUndefined, Template

from minisweagent.exceptions import FormatError
from minisweagent.models.utils.actions_toolcall import BASH_TOOL


EDIT_AWARE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "edit_symbol",
            "description": (
                "Replace the full body of a single function, method, or class in a "
                "source file. Use this instead of `sed -i` or `cat <<EOF > file` "
                "whenever you want to rewrite exactly one named definition. The "
                "edit fails loudly if the symbol cannot be located — no silent "
                "partial overwrites. Discover symbol names with `grep -n 'def X'`, "
                "`grep -n 'class X'`, or by reading the file."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "relative_path": {
                        "type": "string",
                        "description": (
                            "Path to the source file, relative to the project root."
                        ),
                    },
                    "name_path": {
                        "type": "string",
                        "description": (
                            "Symbol name, '/' for nesting "
                            "(e.g. 'MyClass/my_method' or 'helper_function')."
                        ),
                    },
                    "body": {
                        "type": "string",
                        "description": (
                            "The new symbol body, including the signature line. "
                            "Do NOT include preceding decorators, docstrings, or "
                            "imports — those remain in place around the body."
                        ),
                    },
                },
                "required": ["relative_path", "name_path", "body"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_after_symbol",
            "description": (
                "Insert new code immediately after the end of a named symbol's "
                "body. Use this instead of `sed -i '/pattern/a ...'` or "
                "appending via heredoc to add a new helper function, method, "
                "class, field, or import block at a structurally meaningful "
                "position."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "relative_path": {"type": "string"},
                    "name_path": {
                        "type": "string",
                        "description": (
                            "Symbol after which to insert (same format as "
                            "edit_symbol's name_path)."
                        ),
                    },
                    "body": {
                        "type": "string",
                        "description": (
                            "Code to insert; placed on the line following the "
                            "anchor symbol's last line."
                        ),
                    },
                },
                "required": ["relative_path", "name_path", "body"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_before_symbol",
            "description": (
                "Insert new code immediately before the start of a named "
                "symbol's body. Use this for adding imports above the first "
                "symbol in a file, or for inserting decorators / preceding "
                "helpers before an existing definition."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "relative_path": {"type": "string"},
                    "name_path": {
                        "type": "string",
                        "description": (
                            "Symbol before which to insert."
                        ),
                    },
                    "body": {
                        "type": "string",
                        "description": (
                            "Code to insert; placed before the anchor symbol's "
                            "first line."
                        ),
                    },
                },
                "required": ["relative_path", "name_path", "body"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": (
                "Create a new file or completely overwrite an existing file "
                "with the given content. Use this instead of `cat <<EOF > path` "
                "for creating new modules, test files, or config files."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "relative_path": {"type": "string"},
                    "content": {
                        "type": "string",
                        "description": "Full file contents.",
                    },
                },
                "required": ["relative_path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "replace_in_file",
            "description": (
                "Find-and-replace inside a single file (literal or regex). "
                "The structured alternative to `sed -i 's/.../.../' file`. "
                "Errors out if the needle would match multiple places unless "
                "`allow_multiple` is true — silent multi-match is the most "
                "common cause of broken `sed -i` edits. Prefer `edit_symbol` "
                "for rewriting a whole symbol; reach for this when the change "
                "is sub-symbol (one expression, one literal, one decorator "
                "argument, one import line). Regex syntax is Python's `re` "
                "module with DOTALL+MULTILINE flags; backrefs use $!1, $!2."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "relative_path": {"type": "string"},
                    "needle": {
                        "type": "string",
                        "description": (
                            "Pattern to find. Treated literally if mode='literal', "
                            "as a Python regex if mode='regex'."
                        ),
                    },
                    "repl": {
                        "type": "string",
                        "description": (
                            "Replacement string. With mode='regex', use $!1, $!2 "
                            "for backreferences (NOT \\1, \\2)."
                        ),
                    },
                    "mode": {
                        "type": "string",
                        "enum": ["literal", "regex"],
                        "description": "How to interpret the needle.",
                    },
                    "allow_multiple": {
                        "type": "boolean",
                        "description": (
                            "Allow matching multiple occurrences. Defaults to "
                            "false for safety — first try a unique pattern."
                        ),
                    },
                },
                "required": ["relative_path", "needle", "repl", "mode"],
            },
        },
    },
]

EDIT_TOOL_LIST = [BASH_TOOL] + EDIT_AWARE_TOOLS

EDIT_TOOL_NAMES = {t["function"]["name"] for t in EDIT_AWARE_TOOLS}


def _build_edit_command(tool_name: str, args: dict) -> str:
    """Translate a v14-edit tool call into the equivalent serena-call bash string.

    Mirrors the v13 ``_build_serena_command`` pattern: the executor only knows
    bash, so each tool call is pre-translated into a plain ``serena-call <verb>
    ...`` invocation. ``shlex.quote`` is mandatory on ``body`` and ``content``
    because edit payloads contain newlines, quotes, and shell metacharacters.
    """
    q = shlex.quote
    from minisweagent.models.utils.actions_toolcall import serena_call_prefix
    sc = serena_call_prefix()
    if tool_name == "edit_symbol":
        return (
            f"{sc} replace_symbol_body "
            f"--relative_path {q(args['relative_path'])} "
            f"--name_path {q(args['name_path'])} "
            f"--body {q(args['body'])}"
        )
    if tool_name == "add_after_symbol":
        return (
            f"{sc} insert_after_symbol "
            f"--relative_path {q(args['relative_path'])} "
            f"--name_path {q(args['name_path'])} "
            f"--body {q(args['body'])}"
        )
    if tool_name == "add_before_symbol":
        return (
            f"{sc} insert_before_symbol "
            f"--relative_path {q(args['relative_path'])} "
            f"--name_path {q(args['name_path'])} "
            f"--body {q(args['body'])}"
        )
    if tool_name == "write_file":
        return (
            f"{sc} create_text_file "
            f"--relative_path {q(args['relative_path'])} "
            f"--content {q(args['content'])}"
        )
    if tool_name == "replace_in_file":
        cmd = (
            f"{sc} replace_content "
            f"--relative_path {q(args['relative_path'])} "
            f"--needle {q(args['needle'])} "
            f"--repl {q(args['repl'])} "
            f"--mode {q(args['mode'])}"
        )
        if args.get("allow_multiple"):
            cmd += " --allow_multiple_occurrences true"
        return cmd
    raise ValueError(f"Unknown v14-edit tool: {tool_name}")


def parse_toolcall_actions_v14_edit(
    tool_calls: list, *, format_error_template: str
) -> list[dict]:
    """v14-edit dispatcher: accepts bash + the 5 edit-aware tool names.

    Mirrors ``parse_toolcall_actions_v13`` shape (separate function so the
    two surfaces stay independently maintainable). Each edit-aware call is
    translated into a bash ``serena-call ...`` command before returning.

    Per-tool counts can be reconstructed from the trajectory by parsing the
    bash command prefix (e.g. ``serena-call replace_symbol_body ...`` came
    from ``edit_symbol``).
    """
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
        args = {}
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
        elif name in EDIT_TOOL_NAMES:
            try:
                command_str = _build_edit_command(name, args)
            except KeyError as e:
                error_msg += f"Missing required argument {e} for tool '{name}'."
                command_str = ""
            except Exception as e:
                error_msg += f"Error building command for tool '{name}': {e}."
                command_str = ""
        else:
            error_msg += (
                f"Unknown tool '{name}'. Available: bash, "
                f"{', '.join(sorted(EDIT_TOOL_NAMES))}."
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
        actions.append(
            {
                "command": command_str,
                "tool_call_id": tool_call.id,
                "tool_name": name,
            }
        )
    return actions


# ---------------------------------------------------------------------------
# v15-edit: minimal-surface variant of v14-edit.
#
# Drops the three dead tools (insert_after_symbol, insert_before_symbol,
# create_text_file — 0 / 3 / 1 calls in v14-edit's Verified-40 pilot) and
# adds a failure-recovery nudge to edit_symbol's description. Per
# docs/edit-module/V15_EDITING_PLAN.md, the recovery nudge targets the
# 25% replace_symbol_body → replace_symbol_body bigram observed in v14-edit
# (cost of fail-loud LSP edits when the agent retries on the same target
# instead of reading the current state).
#
# Selected at runtime via MSWEA_V15_EDIT_TOOLS=1 (mutually exclusive with
# v14-edit / v13 / v14-nav / v15a / v14-reasoning via cascade in
# litellm_model._query). Self-contained additions in this module to avoid
# touching shared files (P10 in EXPERIMENTATION_PRINCIPLES.md).
# ---------------------------------------------------------------------------

# v15-edit's edit_symbol: same backend (replace_symbol_body), same args, but
# the description prescribes the failure-recovery workflow explicitly. The
# only delta vs v14-edit's edit_symbol description is the trailing paragraph.
_EDIT_SYMBOL_TOOL_V15 = {
    "type": "function",
    "function": {
        "name": "edit_symbol",
        "description": (
            "Replace the full body of a single function, method, or class in a "
            "source file. Use this instead of the python-c "
            "\"open().read().replace().write()\" pattern whenever you want to "
            "rewrite exactly one named definition. Discover symbol names with "
            "`grep -n 'def X'`, `grep -n 'class X'`, or by reading the file.\n\n"
            "IF THE EDIT FAILS (symbol not found, ambiguous match, or body "
            "argument doesn't match the actual current body): the LSP backend "
            "tells you precisely why. Your recovery is NOT to call edit_symbol "
            "again with another guess. Your recovery IS to read the symbol's "
            "current body via `sed -n 'START,ENDp' FILE`, then construct a "
            "correct body argument from what you saw. One re-read costs ~30 "
            "output tokens; one wrong-retry costs the entire body re-emission."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "relative_path": {
                    "type": "string",
                    "description": (
                        "Path to the source file, relative to the project root."
                    ),
                },
                "name_path": {
                    "type": "string",
                    "description": (
                        "Symbol name, '/' for nesting "
                        "(e.g. 'MyClass/my_method' or 'helper_function')."
                    ),
                },
                "body": {
                    "type": "string",
                    "description": (
                        "The new symbol body, including the signature line. "
                        "Do NOT include preceding decorators, docstrings, or "
                        "imports — those remain in place around the body."
                    ),
                },
            },
            "required": ["relative_path", "name_path", "body"],
        },
    },
}

# v15-edit reuses replace_in_file from EDIT_AWARE_TOOLS unchanged.
_REPLACE_IN_FILE_TOOL = next(
    t for t in EDIT_AWARE_TOOLS if t["function"]["name"] == "replace_in_file"
)

MIN_EDIT_AWARE_TOOLS = [_EDIT_SYMBOL_TOOL_V15, _REPLACE_IN_FILE_TOOL]
MIN_EDIT_TOOL_LIST = [BASH_TOOL] + MIN_EDIT_AWARE_TOOLS
MIN_EDIT_TOOL_NAMES = {t["function"]["name"] for t in MIN_EDIT_AWARE_TOOLS}


def parse_toolcall_actions_v15_edit(
    tool_calls: list, *, format_error_template: str
) -> list[dict]:
    """v15-edit dispatcher: accepts bash + 2 edit-aware tool names (edit_symbol,
    replace_in_file). Reuses ``_build_edit_command`` from v14-edit since both
    live tools have the same backend mapping; only the surface narrows.
    """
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
        args = {}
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
            error_msg += (
                f"Unknown tool '{name}'. Available: bash, "
                f"{', '.join(sorted(MIN_EDIT_TOOL_NAMES))}."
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
        actions.append(
            {
                "command": command_str,
                "tool_call_id": tool_call.id,
                "tool_name": name,
            }
        )
    return actions


__all__ = [
    "EDIT_AWARE_TOOLS",
    "EDIT_TOOL_LIST",
    "EDIT_TOOL_NAMES",
    "MIN_EDIT_AWARE_TOOLS",
    "MIN_EDIT_TOOL_LIST",
    "MIN_EDIT_TOOL_NAMES",
    "parse_toolcall_actions_v14_edit",
    "parse_toolcall_actions_v15_edit",
]
