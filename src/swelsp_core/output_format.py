"""Shared swelsp tool output formatting.

Both Claude Code hook dispatch and OpenCode runner dispatch must pass through
this module so the same tool call produces the same model-facing text.
"""
from __future__ import annotations

import json
import os
import re
from difflib import SequenceMatcher
from typing import Any


def collect_json_objects(value: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if isinstance(value, dict):
        out.append(value)
        for child in value.values():
            out.extend(collect_json_objects(child))
    elif isinstance(value, list):
        for child in value:
            out.extend(collect_json_objects(child))
    return out


def symbol_range(obj: dict[str, Any]) -> tuple[int, int] | None:
    loc = obj.get("body_location") if isinstance(obj.get("body_location"), dict) else None
    if loc is None:
        loc = obj.get("location") if isinstance(obj.get("location"), dict) else None
    if loc is None:
        loc = obj.get("range") if isinstance(obj.get("range"), dict) else None
    if loc is None:
        return None
    start = loc.get("start_line")
    end = loc.get("end_line")
    if start is None and isinstance(loc.get("start"), dict):
        start = loc["start"].get("line")
    if end is None and isinstance(loc.get("end"), dict):
        end = loc["end"].get("line")
    if not isinstance(start, int) or not isinstance(end, int):
        return None
    if end < start:
        end = start
    return start, end


def _outline_entries(kind: str, value: Any) -> list[str]:
    lines: list[str] = []
    if isinstance(value, str):
        return [f"{kind}: {value}"]
    if isinstance(value, list):
        names: list[str] = []
        nested: list[str] = []
        for item in value:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict):
                for key, child in item.items():
                    nested.append(f"{kind}: {key}")
                    if isinstance(child, dict):
                        for child_kind, child_value in child.items():
                            for child_line in _outline_entries(str(child_kind), child_value):
                                nested.append(f"  {child_line}")
        if names:
            lines.append(f"{kind}: {', '.join(names)}")
        lines.extend(nested)
        return lines
    if isinstance(value, dict):
        for key, child in value.items():
            lines.append(f"{kind}: {key}")
            if isinstance(child, dict):
                for child_kind, child_value in child.items():
                    for child_line in _outline_entries(str(child_kind), child_value):
                        lines.append(f"  {child_line}")
        return lines
    return []


def format_outline_result(
    relative_path: str,
    stdout: str,
    *,
    source_has_definitions: bool,
) -> str:
    try:
        data = json.loads(stdout) if stdout.strip() else None
    except json.JSONDecodeError:
        return stdout
    if data not in ({}, []):
        if not isinstance(data, dict):
            return stdout
        lines = [f"Symbols in {relative_path}:"]
        for kind, value in data.items():
            lines.extend(_outline_entries(str(kind), value))
        if len(lines) == 1:
            return stdout
        lines.extend(
            [
                "",
                "Next: call read_def(relative_path=<file>, name_path_pattern=<symbol>) for the symbol body.",
                "If you need callers/usages/impact for a listed symbol, call find_refs(name_path=<symbol>).",
            ]
        )
        return "\n".join(lines) + "\n"
    if source_has_definitions:
        return (
            f"AST-based overview fallback for {relative_path!r}.\n"
            "The language server returned no symbols, but the source appears to contain definitions. "
            "Use read_def candidates, symbols_in_range, or a direct file read as fallback.\n"
        )
    return (
        f"No symbols found in {relative_path!r}. Try a different source file, or use read/search if this file has "
        "only module-level statements, generated data, tests, or unsupported syntax.\n"
    )


def format_outline_empty_result(
    relative_path: str,
    stdout: str,
    *,
    source_has_definitions: bool,
) -> str:
    return format_outline_result(
        relative_path,
        stdout,
        source_has_definitions=source_has_definitions,
    )


def format_read_def_empty_result(
    pattern: str,
    relative_path: str | None,
    candidates: list[tuple[str, str]] | None = None,
    *,
    was_glob_stripped: bool = False,
    was_keyword_stripped: bool = False,
) -> str:
    """Format a read_def miss after runtime has collected any candidates."""
    lines = [f'No definitions found for "{pattern}".']
    if was_glob_stripped:
        lines.append(
            "Lookup note: glob/regex syntax was auto-stripped and retried as a bounded substring match."
        )
    elif was_keyword_stripped:
        lines.append("Lookup note: language declaration keywords were stripped before lookup.")
    elif not relative_path:
        lines.append("Lookup note: no relative_path was provided.")
    elif candidates is None:
        lines.append("Lookup note: get_code_overview returned no candidates for this path.")
    elif not candidates:
        lines.append("Lookup note: get_code_overview returned no candidates for this path.")
    else:
        wanted = pattern.rsplit("/", 1)[-1].lower()
        any_close = any(wanted and wanted in name_path.lower() for name_path, _kind in candidates)
        if any_close:
            lines.append("Lookup note: the symbol may need a class prefix or a different name_path format.")
        else:
            lines.append("Lookup note: this symbol was not found in the language-server index.")

    if not relative_path:
        lines.append("Fallback: locate the defining file, then retry read_def with relative_path and name_path_pattern.")
        return "\n".join(lines) + "\n"

    if candidates is None:
        lines.append("No candidate symbols were returned by get_code_overview for this path.")
        lines.append("This file type may not be fully supported by the language server.")
        lines.append("Fallback: use get_code_overview on a nearby source file, broaden relative_path, or inspect the file directly.")
        return "\n".join(lines) + "\n"
    if not candidates:
        lines.append("No candidate symbols were returned by get_code_overview for this path.")
        lines.append("Fallback: use get_code_overview on a nearby source file, broaden relative_path, or inspect the file directly.")
        return "\n".join(lines) + "\n"

    wanted = pattern.rsplit("/", 1)[-1].lower()

    def score(item: tuple[str, str]) -> float:
        name_path, _kind = item
        name = name_path.rsplit("/", 1)[-1].lower()
        base = SequenceMatcher(None, wanted, name).ratio()
        if wanted and (wanted in name or name in wanted):
            base += 0.2
        return -base

    ranked = sorted(candidates, key=score)
    lines.append(f"Closest symbols in {relative_path}:")
    for name_path, kind in ranked[:5]:
        lines.append(f"  - {name_path} ({kind})")
    lines.append("Fallback: retry read_def with one candidate above, or broaden relative_path if none match.")
    return "\n".join(lines) + "\n"


def format_read_def_grep_fallback(pattern: str, relative_path: str, stdout: str) -> str:
    try:
        data = json.loads(stdout) if stdout.strip() else {}
    except json.JSONDecodeError:
        data = {}
    if not isinstance(data, dict) or not data:
        return ""

    lines = [
        f'No definitions found for "{pattern}" in the semantic index.',
        f'Symbol "{pattern}" not found in LSP index. Text search results:',
        "",
    ]
    max_files = int(os.environ.get("SWELSP_READ_DEF_GREP_MAX_FILES", "8"))
    max_matches = int(os.environ.get("SWELSP_READ_DEF_GREP_MAX_MATCHES_PER_FILE", "6"))
    files = sorted(str(path) for path in data)[:max_files]
    for path in files:
        matches = data.get(path)
        if not isinstance(matches, list) or not matches:
            continue
        lines.append(f"{path}:")
        for raw_match in matches[:max_matches]:
            for line in str(raw_match).rstrip().splitlines():
                lines.append(f"  {line}")
        if len(matches) > max_matches:
            lines.append(f"  ... ({len(matches) - max_matches} more matches)")
    if not any(line.startswith("  ") for line in lines):
        return ""
    if len(data) > max_files:
        lines.append(f"... ({len(data) - max_files} more files)")
    lines.extend(
        [
            "",
            "Note: These are text matches, not semantic definitions.",
            "Next: pick one matched source file listed here, call get_code_overview(relative_path=<file>) "
            "to list actual symbols, then read_def on the intended name_path.",
        ]
    )
    return "\n".join(lines) + "\n"


def format_read_def_fallback_note(original_query: str, fallback_query: str) -> str:
    return (
        f"Resolved language-specific qualified query {original_query!r} "
        f"to flat method name {fallback_query!r}."
    )


def _format_reference_location(obj: dict[str, Any]) -> str:
    rng = symbol_range(obj)
    if rng is None:
        return "(no location)"
    start, end = rng
    return f"L{start + 1}-L{end + 1}"


def _trim_reference_snippet(snippet: Any, *, max_lines: int) -> list[str]:
    if not isinstance(snippet, str) or not snippet.strip() or max_lines <= 0:
        return []
    lines = [line.rstrip() for line in snippet.splitlines() if line.strip()]
    out: list[str] = []
    for line in lines[:max_lines]:
        line = re.sub(r"^(\s*(?:>|\.\.\.)?\s*)(\d+)(\s*:)",
                      lambda m: m[1] + str(int(m[2]) + 1) + m[3], line)
        if len(line) > 160:
            line = line[:157].rstrip() + "..."
        out.append(line)
    if len(lines) > max_lines:
        out.append(f"... ({len(lines) - max_lines} more snippet lines)")
    return out


_SNIPPET_LINE_RE = re.compile(r"^\s*>?\s*(\d+)\s*:\s?(.*)$")
_IDENTIFIER_CHAR_RE = r"A-Za-z0-9_"


def _reference_leaf(name_path: str) -> str:
    normalized = name_path.replace("::", "/").replace("#", "/").replace(".", "/")
    return normalized.rstrip("/").rsplit("/", 1)[-1].strip()


def _reference_leaf_pattern(name_path: str) -> re.Pattern[str] | None:
    leaf = _reference_leaf(name_path)
    if len(leaf) <= 1:
        return None
    return re.compile(rf"(?<![{_IDENTIFIER_CHAR_RE}]){re.escape(leaf)}(?![{_IDENTIFIER_CHAR_RE}])")


def _line_is_comment_only(text: str) -> bool:
    stripped = text.strip()
    return stripped.startswith(("#", "//", "/*", "--")) or bool(re.match(r"^\s*\*\s", text))


def _line_is_definition_for_leaf(text: str, leaf: str) -> bool:
    stripped = text.strip()
    escaped = re.escape(leaf)
    return bool(
        re.match(rf"(?:async\s+)?def\s+{escaped}(?![{_IDENTIFIER_CHAR_RE}])", stripped)
        or re.match(rf"(?:async\s+)?function\s+{escaped}(?![{_IDENTIFIER_CHAR_RE}])", stripped)
        or re.match(rf"func\s+(?:\([^)]*\)\s*)?{escaped}(?![{_IDENTIFIER_CHAR_RE}])", stripped)
        or re.match(rf"fn\s+{escaped}(?![{_IDENTIFIER_CHAR_RE}])", stripped)
    )


def _reference_site_lines(
    obj: dict[str, Any],
    *,
    leaf: str,
    target_pattern: re.Pattern[str] | None,
) -> list[int | None]:
    snippet = obj.get("content_around_reference")
    matched_lines: list[int] = []
    comment_only_match = False
    definition_match = False
    saw_snippet_line = False
    if isinstance(snippet, str) and snippet.strip() and target_pattern is not None:
        for raw_line in snippet.splitlines():
            match = _SNIPPET_LINE_RE.match(raw_line)
            if not match:
                continue
            saw_snippet_line = True
            line_no = int(match.group(1)) + 1
            text = match.group(2)
            if not target_pattern.search(text):
                continue
            if _line_is_comment_only(text):
                comment_only_match = True
                continue
            if _line_is_definition_for_leaf(text, leaf):
                definition_match = True
                continue
            matched_lines.append(line_no)
        if matched_lines:
            return sorted(set(matched_lines))
        if comment_only_match or definition_match:
            return []
        if saw_snippet_line:
            return []

    rng = symbol_range(obj)
    if rng is not None:
        return [rng[0] + 1]
    return [None]


def _format_symbol_callers_fact(
    rows_by_file: dict[str, list[dict[str, Any]]],
    *,
    shown_files: list[str],
    max_per_file: int,
) -> str:
    limit = int(os.environ.get("SWELSP_FIND_REFS_FACT_LIMIT", "12"))
    entries: list[str] = []
    total_available = 0
    for rel_path in shown_files:
        for row in rows_by_file[rel_path][:max_per_file]:
            total_available += 1
            if len(entries) >= limit:
                continue
            site_line = row.get("site_line")
            loc = f"{rel_path}:{site_line}" if isinstance(site_line, int) else rel_path
            entries.append(f"{row['name_path']}({loc})")
    if not entries:
        return ""
    remaining = max(0, total_available - len(entries))
    remaining += sum(max(0, len(rows_by_file[rel_path]) - max_per_file) for rel_path in shown_files)
    remaining += sum(len(rows_by_file[rel_path]) for rel_path in rows_by_file if rel_path not in shown_files)
    suffix = f", ... ({remaining} more)" if remaining else ""
    return "Symbol callers: " + ", ".join(entries) + suffix


def _extract_similar_workspace_symbols(text: str) -> list[dict[str, Any]]:
    marker = "Similar workspace symbols:"
    marker_index = text.find(marker)
    if marker_index < 0:
        return []
    payload = text[marker_index + len(marker):].lstrip()
    if not payload:
        return []
    try:
        parsed, _end = json.JSONDecoder().raw_decode(payload)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    out: list[dict[str, Any]] = []
    for item in parsed:
        if isinstance(item, dict):
            out.append(item)
    return out


def _backend_detail_without_similar_symbols(text: str) -> str:
    marker = "Similar workspace symbols:"
    if marker in text:
        text = text[: text.find(marker)].rstrip()
    return text


def _ensure_trailing_newline(text: str) -> str:
    return text if text.endswith("\n") else text + "\n"


def _extract_ambiguous_symbol_candidates(text: str) -> list[dict[str, Any]]:
    marker = "They are:"
    marker_index = text.find(marker)
    if marker_index < 0:
        return []
    payload = text[marker_index + len(marker):].lstrip()
    if not payload:
        return []
    try:
        parsed, _end = json.JSONDecoder().raw_decode(payload)
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict)]


def _format_symbol_candidate_lines(candidates: list[dict[str, Any]], *, limit: int = 8) -> list[str]:
    lines: list[str] = []
    seen: set[tuple[str, str, str, str]] = set()
    for item in candidates:
        candidate = str(item.get("name_path") or item.get("name") or "?")
        kind = str(item.get("kind") or "?")
        rel = str(item.get("relative_path") or "?")
        line = item.get("line")
        suffix = f":L{line}" if isinstance(line, int) else ""
        key = (candidate, kind, rel, suffix)
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"  - {candidate} ({kind}) at {rel}{suffix}")
        if len(lines) >= limit:
            break
    return lines


def _legacy_reference_fallback_label(reason_line: str) -> str:
    reason = reason_line.split("=", 1)[-1].strip()
    return {
        "reference_symbol_not_found": "target not found",
        "reference_zero_refs": "no usage references",
        "reference_symbol_ambiguous": "multiple target candidates",
    }.get(reason, "semantic backend fallback")


def is_find_refs_fallback_text(text: str) -> bool:
    stripped = text.lstrip()
    return stripped.startswith("Reference lookup fallback:") or stripped.startswith("fallback_reason=reference_")


def _format_find_refs_not_found_next_steps(name_path: str, *, has_suggestions: bool) -> list[str]:
    if has_suggestions:
        return [
            "",
            "Recommended next steps:",
            "  1. Use read_def on the closest similar symbol above to inspect whether it is the intended semantic target.",
            f"  2. If none of the similar symbols is the intended target, call read_def(name_path_pattern={name_path!r}) before another reference lookup.",
        ]
    return [
        "",
        "Recommended next steps:",
        f"  1. Call read_def(name_path_pattern={name_path!r}) within a bounded scope from the current context.",
        "  2. Then call get_code_overview/read_def on a candidate file or symbol.",
    ]


def _sanitize_find_refs_target_not_found_fallback(text: str, name_path: str) -> str:
    if "Recommended next steps:" in text:
        return _ensure_trailing_newline(text)

    lines: list[str] = []
    has_suggestions = False
    saw_no_similar = False
    for line in text.rstrip().splitlines():
        stripped = line.strip()
        lowered = stripped.lower()
        if stripped == "Similar workspace symbols:":
            has_suggestions = True
        if stripped.startswith("No similar workspace symbols were found."):
            if not saw_no_similar:
                lines.append("No similar workspace symbols were found.")
                saw_no_similar = True
            continue
        if lowered.startswith("next:") and "find_refs" in lowered:
            continue
        if lowered.startswith("fallback:") and "find_refs" in lowered:
            continue
        lines.append(line)

    while lines and not lines[-1].strip():
        lines.pop()
    lines.extend(_format_find_refs_not_found_next_steps(name_path, has_suggestions=has_suggestions))
    return "\n".join(lines).rstrip() + "\n"


def format_find_refs_tree(args: dict[str, Any], stdout: str) -> str:
    if stdout.lstrip().startswith("The answer is too long"):
        note = "Reference context was shortened by the language server. Narrow with keyword_filter or relative_path."
        _, _, shortened = stdout.strip().partition("\n")
        for heading in ("References without surrounding lines:", "Reference counts per file:"):
            if shortened.startswith(heading):
                payload = shortened[len(heading):].lstrip()
                try:
                    counts = json.loads(payload)
                except json.JSONDecodeError:
                    return note + "\n"
                if heading == "Reference counts per file:" and isinstance(counts, dict):
                    if not all(isinstance(v, int) and v >= 0 for v in counts.values()):
                        return note + "\n"
                    limit = int(os.environ.get("SWELSP_FIND_REFS_MAX_FILES", "30"))
                    rows = [f"  {path}: {count}" for path, count in sorted(counts.items())[:limit]]
                    if len(counts) > limit:
                        rows.append(f"  ... {len(counts) - limit} more files")
                    return f"References for {args.get('name_path', '?')}: {sum(counts.values())} locations in {len(counts)} files (counts only).\n" + "\n".join(rows) + "\n" + note + "\n"
                return format_find_refs_tree(args, payload).rstrip() + "\n" + note + "\n"
        # The most compact backend fallback has no locations left to format.
        summary = shortened if re.fullmatch(r"Found \d+ references\.", shortened) else ""
        return (summary + "\n" if summary else "") + note + "\n"
    try:
        data = json.loads(stdout) if stdout.strip() else {}
    except json.JSONDecodeError:
        return stdout
    if not isinstance(data, dict):
        return stdout
    meta: dict[str, Any] = {}
    if isinstance(data.get("__swelsp_meta__"), dict) and isinstance(data.get("references"), dict):
        meta = data["__swelsp_meta__"]
        data = data["references"]

    max_files = int(os.environ.get("SWELSP_FIND_REFS_MAX_FILES", "30"))
    max_per_file = int(os.environ.get("SWELSP_FIND_REFS_MAX_PER_FILE", "12"))
    max_snippet_lines = int(os.environ.get("SWELSP_FIND_REFS_MAX_SNIPPET_LINES", "3"))
    rows_by_file: dict[str, list[dict[str, Any]]] = {}
    name_path = str(args.get("name_path") or args.get("name_path_pattern") or "?")
    target_leaf = _reference_leaf(name_path)
    target_pattern = _reference_leaf_pattern(name_path)
    seen_sites: set[tuple[str, int | None, str, str]] = set()

    for rel_path, kind_to_symbols in data.items():
        if not isinstance(kind_to_symbols, dict):
            continue
        file_rows: list[dict[str, Any]] = []
        for kind, symbols in kind_to_symbols.items():
            if not isinstance(symbols, list):
                continue
            for symbol in symbols:
                if not isinstance(symbol, dict):
                    continue
                symbol_name_path = symbol.get("name_path") or symbol.get("name") or "?"
                rng = symbol_range(symbol)
                row_kind = str(kind or symbol.get("kind") or symbol.get("symbol_kind") or "?")
                snippet = _trim_reference_snippet(symbol.get("content_around_reference"), max_lines=max_snippet_lines)
                for site_line in _reference_site_lines(
                    symbol,
                    leaf=target_leaf,
                    target_pattern=target_pattern,
                ):
                    site_key = (str(rel_path), site_line, row_kind, str(symbol_name_path))
                    if site_key in seen_sites:
                        continue
                    seen_sites.add(site_key)
                    file_rows.append(
                        {
                            "kind": row_kind,
                            "name_path": str(symbol_name_path),
                            "loc": _format_reference_location(symbol),
                            "sort_line": (site_line - 1) if isinstance(site_line, int) else (rng[0] if rng else 10**9),
                            "site_line": site_line,
                            "snippet": snippet,
                        }
                    )
        if file_rows:
            rows_by_file[str(rel_path)] = sorted(
                file_rows,
                key=lambda row: (row["sort_line"], row["kind"], row["name_path"]),
            )

    total_refs = sum(len(rows) for rows in rows_by_file.values())
    all_files = sorted(rows_by_file)
    shown_files = all_files[:max_files]
    raw_keywords = meta.get("keyword_filter")
    if isinstance(raw_keywords, list):
        keywords = [str(keyword) for keyword in raw_keywords if str(keyword).strip()]
    else:
        keywords = [keyword.strip() for keyword in str(args.get("keyword_filter") or "").split(",") if keyword.strip()]
    total_before_filter = meta.get("total_before_filter")
    filtered_suffix = ""
    if keywords and isinstance(total_before_filter, int):
        filtered_suffix = f" (filtered from {total_before_filter} total)"
    header = f'References for "{name_path}"'
    if keywords:
        header += f" (filtered by keywords: {', '.join(keywords)})"

    lines = [
        header,
        f"Found {total_refs} reference/definition location{'s' if total_refs != 1 else ''} "
        f"across {len(rows_by_file)} file{'s' if len(rows_by_file) != 1 else ''}{filtered_suffix}.",
    ]
    callers_fact = _format_symbol_callers_fact(
        rows_by_file,
        shown_files=shown_files,
        max_per_file=max_per_file,
    )
    if callers_fact:
        lines.append(callers_fact)
    lines.append("")
    if not rows_by_file:
        if keywords:
            lines.append("No references matched keyword_filter.")
            lines.append("Next: relax keyword_filter, or inspect unfiltered find_refs results for this target.")
        else:
            lines.append("No references were reported.")
            lines.append(
                "Fallback: verify the target with read_def(relative_path=<file>, "
                "name_path_pattern=<symbol>) and retry find_refs with the exact name_path."
            )
        return "\n".join(lines) + "\n"

    root: dict[str, Any] = {"dirs": {}, "files": {}}
    for rel_path in shown_files:
        parts = [part for part in rel_path.split("/") if part]
        if not parts:
            parts = [rel_path]
        node = root
        for part in parts[:-1]:
            node = node["dirs"].setdefault(part, {"dirs": {}, "files": {}})
        node["files"][parts[-1]] = rows_by_file[rel_path]

    def render_node(node: dict[str, Any], prefix: str = "") -> None:
        entries: list[tuple[str, str, Any]] = []
        entries.extend(("dir", name, child) for name, child in sorted(node["dirs"].items()))
        entries.extend(("file", name, rows) for name, rows in sorted(node["files"].items()))
        for index, (entry_type, name, value) in enumerate(entries):
            is_last = index == len(entries) - 1
            connector = "└── " if is_last else "├── "
            child_prefix = prefix + ("    " if is_last else "│   ")
            if entry_type == "dir":
                lines.append(f"{prefix}{connector}{name}")
                render_node(value, child_prefix)
                continue

            rows = value
            lines.append(f"{prefix}{connector}{name} ({len(rows)} ref{'s' if len(rows) != 1 else ''})")
            shown_rows = rows[:max_per_file]
            for row_index, row in enumerate(shown_rows):
                row_is_last = row_index == len(shown_rows) - 1 and len(rows) <= max_per_file
                row_connector = "└── " if row_is_last else "├── "
                row_prefix = child_prefix + ("    " if row_is_last else "│   ")
                lines.append(
                    f"{child_prefix}{row_connector}[{row['kind']}] "
                    f"{row['name_path']} {row['loc']}"
                )
                for snippet_line in row["snippet"]:
                    lines.append(f"{row_prefix}{snippet_line}")
            if len(rows) > max_per_file:
                lines.append(f"{child_prefix}└── ... ({len(rows) - max_per_file} more refs)")

    render_node(root)
    if len(all_files) > max_files:
        lines.append(f"... ({len(all_files) - max_files} more files)")
    lines.extend(
        [
            "",
            "Next: read relevant callers with parallel read_def("
            "relative_path=<file>, name_path_pattern=<symbol>).",
        ]
    )
    if not keywords:
        lines.append(
            "To narrow callers by body text, rerun find_refs("
            "name_path=<same target>, keyword_filter=<keywords>)."
        )
    lines.append("Definitions are included when the language server reports them.")
    return "\n".join(lines) + "\n"


def format_find_refs_error(args: dict[str, Any], stderr: str) -> str:
    text = stderr.strip()
    name_path = str(args.get("name_path") or args.get("name_path_pattern") or "?")
    if not text:
        return (
            f"Reference lookup failed for {name_path!r}.\n"
            "The semantic backend did not return a usable reference result.\n"
            "Next: verify the target with get_code_overview/read_def, then retry find_refs with the exact name_path.\n"
        )
    if "bridge not running" in text.lower() or "socket unavailable" in text.lower() or "SERENA_SOCKET" in text:
        return _ensure_trailing_newline(text)
    for diagnostic in ("Reference targets are excluded by the current build configuration:", "Cannot determine Go build context for"):
        if diagnostic in text:
            return f"Reference lookup failed for {name_path!r}.\n" + text[text.index(diagnostic):].splitlines()[0] + "\n"
    if text.lstrip().startswith("Reference lookup fallback: target not found"):
        return _sanitize_find_refs_target_not_found_fallback(text, name_path)
    if text.lstrip().startswith("Reference lookup fallback:"):
        return _ensure_trailing_newline(text)
    if text.lstrip().startswith("fallback_reason=reference_"):
        raw_lines = text.splitlines()
        label = _legacy_reference_fallback_label(raw_lines[0])
        lines = [f"Reference lookup fallback: {label}"]
        lines.extend(line for line in raw_lines[1:] if not line.startswith("fallback_reason="))
        return "\n".join(lines).rstrip() + "\n"
    if "timed out" in text.lower() or "timeout" in text.lower():
        return (
            "Reference lookup fallback: semantic backend timed out\n"
            f"References for {name_path!r} were not collected before the timeout.\n"
            "Next: retry after indexing finishes, or inspect likely callers with get_code_overview and read_def.\n"
        )
    if "No symbol matching" in text and "found" in text:
        lines = [
            "Reference lookup fallback: target not found",
            f"No reference target {name_path!r} was found.",
        ]
        suggestions = _extract_similar_workspace_symbols(text)
        if suggestions:
            lines.append("Similar workspace symbols:")
            lines.extend(_format_symbol_candidate_lines(suggestions))
        else:
            lines.append("No similar workspace symbols were found.")
        lines.extend(_format_find_refs_not_found_next_steps(name_path, has_suggestions=bool(suggestions)))
        return "\n".join(lines) + "\n"
    if "Found multiple" in text and "symbols matching" in text:
        lines = [
            "Reference lookup fallback: multiple target candidates",
            f"Reference target {name_path!r} matched multiple symbols.",
        ]
        candidates = _extract_ambiguous_symbol_candidates(text)
        if candidates:
            lines.append("Candidate symbols:")
            lines.extend(_format_symbol_candidate_lines(candidates))
        lines.append("Next: retry find_refs with one exact candidate name_path.")
        return "\n".join(lines) + "\n"
    return (
        f"Reference lookup failed for {name_path!r}.\n"
        "The semantic backend returned an internal error before references could be collected.\n"
        "Next: verify the target with get_code_overview/read_def, then retry find_refs with the exact name_path.\n"
    )


