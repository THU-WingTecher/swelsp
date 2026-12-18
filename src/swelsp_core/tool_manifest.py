"""Single source of truth for public swelsp tool names and aliases.

The manifest owns naming, visibility, and prompt-facing usage text. Layers with
larger payloads (MCP schemas, TypeScript runtime definitions) derive their tool
IDs and alias normalization from this module instead of carrying separate name
maps.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ToolManifestEntry:
    canonical: str
    aliases: tuple[str, ...] = ()
    explore: bool = False
    debug: bool = False
    edit: bool = False
    main_read: bool = False
    mcp: bool = True
    opencode: bool = True
    prompt_usage: str = ""


TOOL_MANIFEST: tuple[ToolManifestEntry, ...] = (
    ToolManifestEntry(
        canonical="get_code_overview",
        aliases=("get_file_outline", "outline_file", "OutlineFile", "CodeOutline"),
        explore=True,
        debug=True,
        main_read=True,
        prompt_usage=(
            'get_code_overview(relative_path="path/to/file_or_dir") '
            "-- inspect symbols in a concrete source file; directory input is only for bounded source-tree browsing."
        ),
    ),
    ToolManifestEntry(
        canonical="read_def",
        aliases=(),
        explore=True,
        debug=True,
        main_read=True,
        prompt_usage='read_def(name_path_pattern="Class/method", relative_path="path.py") -- read one symbol body.',
    ),
    ToolManifestEntry(
        canonical="find_refs",
        aliases=(),
        explore=True,
        debug=True,
        main_read=True,
        prompt_usage=(
            'find_refs(name_path="Class/method", keyword_filter="optional,keywords") '
            "-- true semantic references; keyword_filter keeps callers whose body contains every keyword."
        ),
    ),
    ToolManifestEntry(
        canonical="trace_analysis",
        aliases=("TraceTest", "CodeTrace"),
        mcp=False,
        opencode=False,
        prompt_usage='trace_analysis(test_command="pytest -x ...") -- parse failing test traceback into code frames.',
    ),
)


def manifest_tool_names(*, include_internal: bool = False) -> tuple[str, ...]:
    return tuple(
        entry.canonical
        for entry in TOOL_MANIFEST
        if include_internal or (entry.explore or entry.debug or entry.edit)
    )


def explore_tool_names() -> tuple[str, ...]:
    return tuple(entry.canonical for entry in TOOL_MANIFEST if entry.explore)


def edit_tool_names() -> tuple[str, ...]:
    return tuple(entry.canonical for entry in TOOL_MANIFEST if entry.edit)


def debug_tool_names() -> tuple[str, ...]:
    return tuple(entry.canonical for entry in TOOL_MANIFEST if entry.debug)


def main_read_tool_names() -> tuple[str, ...]:
    return tuple(entry.canonical for entry in TOOL_MANIFEST if entry.main_read)


def mcp_tool_names(*, include_internal: bool = True) -> tuple[str, ...]:
    return tuple(entry.canonical for entry in TOOL_MANIFEST if entry.mcp and (include_internal or entry.debug or entry.explore or entry.edit))


def opencode_tool_names(*, include_internal: bool = False) -> tuple[str, ...]:
    return tuple(entry.canonical for entry in TOOL_MANIFEST if entry.opencode and (include_internal or entry.debug or entry.explore or entry.edit))


def alias_map(*, include_canonical: bool = True) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for entry in TOOL_MANIFEST:
        if include_canonical:
            aliases[entry.canonical] = entry.canonical
        for alias in entry.aliases:
            aliases[alias] = entry.canonical
    return aliases


def strip_tool_prefix(raw_name: str) -> str:
    """Normalize the current public namespaces."""
    bare = raw_name
    for prefix in ("mcp__swelsp__", "swelsp_"):
        if bare.startswith(prefix):
            bare = bare.removeprefix(prefix)
            break
    return bare


def resolve_tool_name(raw_name: str) -> str:
    bare = strip_tool_prefix(raw_name)
    return alias_map().get(bare, bare)


def prompt_tool_block(tools: tuple[str, ...] | None = None) -> str:
    selected = set(tools) if tools else set(explore_tool_names())
    lines = ["Available semantic tools are generated from Tool Manifest:"]
    for entry in TOOL_MANIFEST:
        if entry.canonical in selected and entry.prompt_usage:
            lines.append(f"- {entry.prompt_usage}")
    if "get_code_overview" in selected:
        lines.append(
            "Workflow: for keyword, error text, config keys, or string literals, "
            "use get_code_overview to locate candidate symbols, then "
            "call get_code_overview or read_def on the chosen candidate. Use "
            "get_code_overview on a directory only when there is no useful "
            "symptom keyword or symbol and you need a bounded source-tree map; "
            "for known concrete files, call get_code_overview on the file."
        )
    if {"find_related_codes", "find_related_test_codes"} <= selected:
        lines.append(
            "Related-code workflow: do not stop after read_def when exploring a "
            "bug fix. Once you know a plausible target symbol and its defining file, "
            "make a related-code check before the final report. After any successful "
            "read_def on a source symbol, call find_related_codes unless you can "
            "explain why usages are irrelevant; call find_related_test_codes when the "
            "task mentions tests, failures, examples, fixtures, assertions, expected "
            "behavior, or regression coverage. If you skip both related tools, state "
            "why the symbol has no useful reference/test surface. Prefer these tools "
            "over broad grep for symbol-centric impact analysis."
        )
    return "\n".join(lines)
