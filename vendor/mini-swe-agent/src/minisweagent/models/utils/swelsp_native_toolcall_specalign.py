"""Spec-aligned tool descriptions for ablation experiment 1.

Same as swelsp_native_toolcall.py but with tool descriptions adapted from
codex spec.py (9085636) to test whether detailed descriptions improve adoption.
References to Claude Code tools (Read, Grep, cat, head) replaced with
swe-agent equivalents (bash cat, bash grep).
"""
from __future__ import annotations

import json
import os
import shlex
import sys

from jinja2 import StrictUndefined, Template

from minisweagent.exceptions import FormatError
from minisweagent.models.utils.actions_toolcall import BASH_TOOL

SWELSP_NATIVE_TOOL_NAMES = {"get_code_overview", "read_def", "find_refs"}

_REQUIRED_ARGS = {
    "get_code_overview": ("relative_path",),
    "read_def": ("name_path_pattern",),
    "find_refs": ("name_path",),
}

_ARG_ALIASES = {
    "relativePath": "relative_path",
    "namePath": "name_path",
    "namePathPattern": "name_path_pattern",
    "keywordFilter": "keyword_filter",
}


def _schema(properties: dict[str, dict], required: list[str]) -> dict:
    return {"type": "object", "properties": properties, "required": required}


SWELSP_NATIVE_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_code_overview",
            "description": (
                "Outline one concrete source file, or return a bounded recursive "
                "overview for a directory/repo root when no narrower file is known. "
                "For files, list classes, functions, and methods with line ranges, "
                "without bodies. For directories, list source files and "
                "subdirectories with depth/file caps so you can choose the next "
                "concrete file or subdirectory.\n"
                "\n"
                "Use this when:\n"
                "- First inspecting a concrete source file you haven't seen before.\n"
                "- You need a map of what's defined to pick the right symbol.\n"
                "- You only have a directory or repo root, no useful symptom keyword "
                "or symbol, and need a bounded source tree overview before choosing "
                "files or symbols.\n"
                "\n"
                "Do NOT use this when:\n"
                "- You already know the symbol name — use read_def directly.\n"
                "- You need the full body of a function — use read_def.\n"
                "- You have an error message, config key, string literal, or source "
                "text pattern but not the exact file — use bash grep first.\n"
                "\n"
                "Prefer this over bash cat/head on the full file when you only need "
                "to know what's defined. If it says no symbols were found, try a "
                "different source file or fall back to bash cat/grep for files with "
                "module-level code or unsupported syntax.\n"
                "\n"
                "Returns: a list of symbols, each with {kind, name, name_path, "
                "line_start, line_end}. Example: [Class] MyParser L10-L85, "
                "[Method] MyParser/parse L12-L40, [Function] helper L87-L95."
            ),
            "parameters": _schema(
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
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_def",
            "description": (
                "Find the definitions of a symbol and return its body. "
                "To inspect several definitions, call read_def multiple times "
                "in parallel instead of one-by-one. Whenever you already know "
                "the defining file or directory (from get_code_overview, a "
                "traceback, an import, or a previous result), pass "
                "relative_path to scope the search — it keeps same-named "
                "definitions from unrelated parts of the repo out of your "
                "context.\n"
                "Use this when:\n"
                "- You see a class/function/method name and need its definition.\n"
                "- A traceback or get_code_overview gave you a name to read.\n"
                "- You're about to edit a symbol and need its current body + location.\n"
                "\n"
                "Prefer this over bash grep with patterns like 'class Foo' or 'def foo' "
                "— grep finds matches in comments, docstrings, and strings; this "
                "finds the actual definition. Dotted form Class.method is "
                "auto-normalized to Class/method. Go receiver-style "
                "Type/Method and Rust impl-style queries can recover to the "
                "flat method name when LSP exposes methods that way."
            ),
            "parameters": _schema(
                {
                    "name_path_pattern": {
                        "type": "string",
                        "description": "Symbol name pattern (supports glob-like matching).",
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
                "Find every call, import, or reference of a symbol across the project "
                "— LSP-grounded reference lookup that only matches true semantic "
                "references (no comment/docstring/string-literal false positives).\n"
                "\n"
                "Input: pass the target symbol as name_path, preferably copied "
                "from get_code_overview/read_def. You do not need to provide a "
                "defining file path; swelsp resolves reference targets across the "
                "workspace and aggregates duplicate exact targets. Optionally pass "
                "keyword_filter with comma-separated keywords to keep only "
                "reference locations whose containing symbol body contains every "
                "keyword; this is for filtering known-target callers, not for "
                "finding a missing target.\n"
                "\n"
                "Returns: a directory-tree grouped impact map. Files with multiple "
                "references list each containing symbol, followed by a short "
                "reference snippet; very large results are truncated with explicit "
                "markers. Recommended next step: choose the relevant callers "
                "from the map and issue parallel read_def calls to read their "
                "bodies.\n"
                "\n"
                "Use this when:\n"
                "- You need a flat exhaustive reference list or all direct call-sites.\n"
                "- You are checking rename/signature impact before refactoring.\n"
                "- You want broad usage coverage more than caller/callee chain shape.\n"
                "- You already know the target and need callers whose body also "
                "mentions specific keywords — use keyword_filter instead of "
                "bash grep piped to grep.\n"
                "\n"
                "Do NOT use this when:\n"
                "- You don't yet know where the symbol is defined — use read_def "
                "or bash grep to locate a concrete definition first.\n"
                "\n"
                "Prefer this over bash grep with patterns like 'foo(' — grep matches "
                "strings; this finds actual references. Dotted form Class.method, "
                "Ruby Class#method, and qualified A::B form are auto-normalized "
                "to slash name_paths."
            ),
            "parameters": _schema(
                {
                    "name_path": {
                        "type": "string",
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
        },
    },
]

SWELSP_NATIVE_TOOL_LIST = [BASH_TOOL] + SWELSP_NATIVE_TOOLS
