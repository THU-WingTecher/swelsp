"""Parse actions & format observations with toolcalls"""

import json
import shlex
import time

from jinja2 import StrictUndefined, Template

from minisweagent.exceptions import FormatError
from minisweagent.models.utils.openai_multimodal import expand_multimodal_content

BASH_TOOL = {
    "type": "function",
    "function": {
        "name": "bash",
        "description": "Execute a bash command",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "The bash command to execute",
                },
                "context_focus_question": {
                    "type": "string",
                    "description": "Optional question to filter large outputs to "
                    "show only relevant information. Must be a complete, "
                    "self-contained question (not keywords). Do not include "
                    "file-level info (filenames, line numbers).",
                },
            },
            "required": ["command"],
        },
    },
}

# ---------------------------------------------------------------------------
# v13: code-aware tool registration. ADDITIVE — does not alter BASH_TOOL or
# the original parse_toolcall_actions path. Only used when an opt-in caller
# (e.g. LitellmModel under env var MSWEA_V13_NATIVE_TOOLS=1) chooses it.
# ---------------------------------------------------------------------------

CODE_AWARE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "outline_file",
            "description": (
                "Get the class/method/function outline of a source file (Python, TypeScript, "
                "Go, Java, Ruby, etc.). Returns a structural map of all top-level definitions "
                "with their line numbers — far cheaper than reading the full file. ALWAYS call "
                "this first when you encounter a source file you have not seen yet, instead of "
                "running `cat`, `head`, or `sed -n` on it."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "relative_path": {
                        "type": "string",
                        "description": (
                            "Path to the source file, relative to the project root "
                            "(e.g. 'src/utils/parser.py')."
                        ),
                    },
                },
                "required": ["relative_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_symbol",
            "description": (
                "Read the source code of a single named symbol (function, class, or method) "
                "inside a source file. Use this instead of `sed -n 'X,Yp' file.py` whenever you "
                "know the symbol's name — no line numbers required, returns just that symbol's "
                "body. Discover names with outline_file or find_symbol_definition first."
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
    },
    {
        "type": "function",
        "function": {
            "name": "find_symbol_definition",
            "description": (
                "Locate where a symbol is defined across the project. Returns file:line of the "
                "definition. Use this instead of `grep -rn 'def foo'` or `grep -rn 'class Foo'` "
                "— it is LSP-grounded and handles inheritance, re-exports, and aliases that "
                "text grep misses."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name_path_pattern": {
                        "type": "string",
                        "description": "Symbol name pattern (supports glob-like matching).",
                    },
                    "relative_path": {
                        "type": "string",
                        "description": (
                            "Optional: restrict search to this file or directory "
                            "(relative to project root)."
                        ),
                    },
                },
                "required": ["name_path_pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_symbol_references",
            "description": (
                "Find every place that calls, imports, or otherwise references a symbol. "
                "Returns file:line for each call site. Use this instead of `grep -rn 'foo('` "
                "— accurate detection without false positives from comments, docstrings, or "
                "string literals."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name_path": {
                        "type": "string",
                        "description": "Symbol name, optionally namespaced (e.g. 'MyClass/method').",
                    },
                    "relative_path": {
                        "type": "string",
                        "description": "File where the symbol is defined (relative to project root).",
                    },
                },
                "required": ["name_path", "relative_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_file_by_name",
            "description": (
                "Find files by glob pattern over filenames (not file contents). Use this "
                "instead of `find . -name '*.py'` for cleaner output. NOTE: for searching "
                "inside file contents (text), keep using grep via bash — this tool only "
                "matches filenames."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "file_mask": {
                        "type": "string",
                        "description": "Filename glob pattern, e.g. '*.py' or 'test_*.ts'.",
                    },
                    "relative_path": {
                        "type": "string",
                        "description": "Directory to search under (defaults to project root).",
                    },
                },
                "required": ["file_mask"],
            },
        },
    },
]

# Convenience: full tool list for v13 = bash + 5 code-aware tools.
CODE_AWARE_TOOL_LIST = [BASH_TOOL] + CODE_AWARE_TOOLS

CODE_AWARE_TOOL_NAMES = {t["function"]["name"] for t in CODE_AWARE_TOOLS}


# ---------------------------------------------------------------------------
# v13-min navigation surface retained for v15 combined hyperlink imports.
#
# Tools kept: bash, outline_file, read_symbol, find_file_by_name.
# Tools dropped from this surface: find_symbol_definition,
# find_symbol_references.
# ---------------------------------------------------------------------------

CODE_AWARE_TOOL_LIST_V13_MIN = [BASH_TOOL] + [
    t for t in CODE_AWARE_TOOLS
    if t["function"]["name"] not in ("find_symbol_definition", "find_symbol_references")
]
# CODE_AWARE_TOOL_NAMES already covers all v13 tool names — v13-min is a
# subset, no new names. The dispatcher will reject find_symbol_* calls
# (they aren't in CODE_AWARE_TOOL_LIST_V13_MIN's tool surface, so the
# model never sees them and won't emit them).


# ---------------------------------------------------------------------------
# Shared reasoning tool schemas used by v15 combined hyperlink.
# ---------------------------------------------------------------------------

REASONING_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "token_analysis",
            "description": (
                "Decompose a symbol's body into its external dependencies. Returns the symbol's "
                "annotated source: every cross-scope identifier reference is marked with `[->Sn]`, "
                "and a SYMBOL TABLE lists each Sn with its definition site (file:line). "
                "Stdlib and locally-defined identifiers are filtered out. Use this on a function "
                "or method when you want to understand what other symbols its behavior depends on, "
                "WITHOUT executing code to test hypotheses."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name_path": {
                        "type": "string",
                        "description": (
                            "Symbol name, optionally namespaced with '/' for nesting "
                            "(e.g. 'MyClass/my_method' or 'helper_function')."
                        ),
                    },
                    "relative_path": {
                        "type": "string",
                        "description": "Path to the source file, relative to the project root.",
                    },
                },
                "required": ["name_path", "relative_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "trace_analysis",
            "description": (
                "Run a failing test command and parse its traceback into a structured frame table. "
                "Each in-package frame is mapped to its Class/method name and source path, and the "
                "failing test's source body is included in the response. Use this whenever you need "
                "to triage a failing test — pass `test_command` and the tool will execute it, capture "
                "stdout+stderr, and parse the output in one step. No need to manually marshal the "
                "test runner's output."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "test_command": {
                        "type": "string",
                        "description": (
                            "The shell command to run (e.g. 'pytest tests/test_foo.py::test_bar -xvs --tb=long'). "
                            "The tool will execute it, combine stdout+stderr, and parse the traceback. Preferred."
                        ),
                    },
                    "body": {
                        "type": "string",
                        "description": (
                            "Alternative to `test_command`: pre-captured stdout+stderr from a test runner. "
                            "Use only if you have already run the test in a previous bash step."
                        ),
                    },
                },
                "required": [],
            },
        },
    },
]

REASONING_TOOL_LIST = [BASH_TOOL] + REASONING_TOOLS

REASONING_TOOL_NAMES = {t["function"]["name"] for t in REASONING_TOOLS}


def serena_call_prefix() -> str:
    """Command prefix that invokes serena-call.

    Bare ``serena-call`` resolves only when the agent shell's PATH carries
    the host bin dir — inside SWE-bench Docker containers it doesn't, and
    every serena tool died with rc=127. Docker mode overrides via
    ``MSWEA_SERENA_CALL_BIN`` (e.g. the mounted copy run through the
    python wrapper: ``/opt/swelsp_core_src/swelsp_python_wrapper.sh
    /opt/swelsp_core_src/bin/serena-call``).
    """
    import os
    return os.getenv("MSWEA_SERENA_CALL_BIN", "serena-call")


def _build_serena_command(tool_name: str, args: dict) -> str:
    """Translate a v13 code-aware tool call into the equivalent serena-call bash command.

    The executor (env.execute) only knows how to run bash strings, so each code-aware
    tool call is pre-translated into a plain `serena-call <verb> ...` invocation.
    """
    sc = serena_call_prefix()
    if tool_name == "outline_file":
        return f"{sc} get_symbols_overview --relative_path {shlex.quote(args['relative_path'])}"
    if tool_name == "read_symbol":
        return (
            f"{sc} read_file --relative_path {shlex.quote(args['relative_path'])} "
            f"--name_path {shlex.quote(args['name_path'])}"
        )
    if tool_name == "find_symbol_definition":
        cmd = f"{sc} find_symbol --name_path_pattern {shlex.quote(args['name_path_pattern'])}"
        if args.get("relative_path"):
            cmd += f" --relative_path {shlex.quote(args['relative_path'])}"
        return cmd
    if tool_name == "find_symbol_references":
        return (
            f"{sc} find_referencing_symbols --name_path {shlex.quote(args['name_path'])} "
            f"--relative_path {shlex.quote(args['relative_path'])}"
        )
    if tool_name == "find_file_by_name":
        cmd = f"{sc} find_file --file_mask {shlex.quote(args['file_mask'])}"
        if args.get("relative_path"):
            cmd += f" --relative_path {shlex.quote(args['relative_path'])}"
        return cmd
    if tool_name == "token_analysis":
        return (
            f"{sc} analyze_code --name_path {shlex.quote(args['name_path'])} "
            f"--relative_path {shlex.quote(args['relative_path'])}"
        )
    if tool_name == "trace_analysis":
        # Two interfaces: test_command (preferred — runs and pipes in one step)
        # or body (legacy — agent already captured the output).
        test_cmd = args.get("test_command")
        if test_cmd:
            # Run the test command and pipe stdout+stderr into analyze_trace.
            # Wrap test_cmd in `( ... ) 2>&1` so the redirection survives even
            # if test_cmd contains its own pipes / redirects.
            return f"( {test_cmd} ) 2>&1 | {sc} analyze_trace"
        body = args.get("body")
        if body is not None:
            return f"printf '%s' {shlex.quote(body)} | {sc} analyze_trace"
        # Neither provided — emit an error-shaped command that produces a
        # diagnostic the agent will see and can correct.
        return "echo 'trace_analysis: must pass test_command or body' >&2; false"
    raise ValueError(f"Unknown code-aware tool: {tool_name}")


def parse_toolcall_actions_v13(tool_calls: list, *, format_error_template: str) -> list[dict]:
    """v13 dispatcher: accepts bash + the 5 code-aware tool names. Each code-aware
    call is translated into a plain bash `serena-call ...` command before returning,
    so the rest of the harness (env.execute, observation formatting, metrics) sees
    a uniform list of bash commands and needs no further changes.

    Per-tool counts can be reconstructed from the trajectory by parsing the bash
    command prefix (e.g. `serena-call get_symbols_overview ...` came from outline_file).
    """
    if not tool_calls:
        raise FormatError(
            {
                "role": "user",
                "content": Template(format_error_template, undefined=StrictUndefined).render(
                    error="No tool calls found in the response. Every response MUST include at least one tool call.",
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
        elif name in CODE_AWARE_TOOL_NAMES or name in REASONING_TOOL_NAMES:
            try:
                command_str = _build_serena_command(name, args)
            except KeyError as e:
                error_msg += f"Missing required argument {e} for tool '{name}'."
                command_str = ""
            except Exception as e:
                error_msg += f"Error building command for tool '{name}': {e}."
                command_str = ""
        else:
            allowed = sorted(CODE_AWARE_TOOL_NAMES | REASONING_TOOL_NAMES)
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
        actions.append({"command": command_str, "tool_call_id": tool_call.id, "tool_name": name})
    return actions


def parse_toolcall_actions(tool_calls: list, *, format_error_template: str) -> list[dict]:
    """Parse tool calls from the response. Raises FormatError if unknown tool or invalid args."""
    if not tool_calls:
        raise FormatError(
            {
                "role": "user",
                "content": Template(format_error_template, undefined=StrictUndefined).render(
                    error="No tool calls found in the response. Every response MUST include at least one tool call.",
                    actions=[],
                ),
                "extra": {"interrupt_type": "FormatError"},
            }
        )
    actions = []
    for tool_call in tool_calls:
        error_msg = ""
        args = {}
        try:
            args = json.loads(tool_call.function.arguments)
        except Exception as e:
            error_msg = f"Error parsing tool call arguments: {e}."
        if tool_call.function.name != "bash":
            error_msg += f"Unknown tool '{tool_call.function.name}'."
        if not isinstance(args, dict) or "command" not in args:
            error_msg += "Missing 'command' argument in bash tool call."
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
        actions.append({"command": args["command"], "tool_call_id": tool_call.id})
    return actions


def format_toolcall_observation_messages(
    *,
    actions: list[dict],
    outputs: list[dict],
    observation_template: str,
    template_vars: dict | None = None,
    multimodal_regex: str = "",
) -> list[dict]:
    """Format execution outputs into tool result messages."""
    not_executed = {"output": "", "returncode": -1, "exception_info": "action was not executed"}
    padded_outputs = outputs + [not_executed] * (len(actions) - len(outputs))
    results = []
    for action, output in zip(actions, padded_outputs):
        content = Template(observation_template, undefined=StrictUndefined).render(
            output=output, **(template_vars or {})
        )
        msg = {
            "content": content,
            "extra": {
                "raw_output": output.get("output", ""),
                "returncode": output.get("returncode"),
                "timestamp": time.time(),
                "exception_info": output.get("exception_info"),
                **output.get("extra", {}),
            },
        }
        if "tool_call_id" in action:
            msg["tool_call_id"] = action["tool_call_id"]
            msg["role"] = "tool"
        else:
            msg["role"] = "user"  # human issued commands
        if multimodal_regex:
            msg = expand_multimodal_content(msg, pattern=multimodal_regex)
        results.append(msg)
    return results
