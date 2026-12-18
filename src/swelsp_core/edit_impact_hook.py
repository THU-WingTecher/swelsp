"""Claude Code Edit hook impact facts.

The hook is intentionally fact-only. It does not suggest workflow changes; it
maps an Edit/MultiEdit range to the edited symbol, asks the Serena
``find_referencing_symbols`` backend for references, and injects a concise
caller/test summary through Claude Code ``additionalContext`` after the edit.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import runtime

EDIT_TOOLS = {"Edit", "MultiEdit"}
DEFAULT_MAX_SYMBOLS = 3
DEFAULT_MAX_REFS_PER_SYMBOL = 8
DEFAULT_MAX_TEST_BFS_DEPTH = 3
DEFAULT_MAX_TEST_BFS_WIDTH = 8
DEFAULT_MAX_TEST_BFS_QUERIES = 24
DEFAULT_MAX_TEST_BFS_WALL_SECONDS = 30
CONTEXT_CAP = 12000
_SNIPPET_LINE_RE = re.compile(r"^\s*>?\s*(\d+)\s*:\s?(.*)$")
_IDENTIFIER_CHARS = "A-Za-z0-9_"


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _hook_event_name(event: dict[str, Any]) -> str:
    return str(event.get("hook_event_name") or event.get("hookEventName") or "")


def _tool_name(event: dict[str, Any]) -> str:
    return str(event.get("tool_name") or event.get("toolName") or "")


def _tool_input(event: dict[str, Any]) -> dict[str, Any]:
    value = event.get("tool_input")
    if not isinstance(value, dict):
        value = event.get("toolInput")
    return value if isinstance(value, dict) else {}


def _event_cwd(event: dict[str, Any]) -> str:
    input_obj = _tool_input(event)
    cwd = event.get("cwd") or input_obj.get("cwd") or os.environ.get("SERENA_CWD") or os.getcwd()
    return str(Path(str(cwd)).resolve())


def _relative_path(file_path: str, cwd: str) -> str:
    path = Path(file_path)
    if not path.is_absolute():
        return path.as_posix()
    try:
        return path.resolve().relative_to(Path(cwd).resolve()).as_posix()
    except ValueError:
        return os.path.relpath(str(path), cwd).replace(os.sep, "/")


def _edit_operations(event: dict[str, Any]) -> list[dict[str, str]]:
    tool = _tool_name(event)
    args = _tool_input(event)
    file_path = args.get("file_path") or args.get("filePath") or args.get("path")
    if not isinstance(file_path, str) or not file_path.strip():
        return []
    if tool == "Edit":
        return [{
            "file_path": file_path,
            "old_string": str(args.get("old_string") or args.get("oldString") or ""),
            "new_string": str(args.get("new_string") or args.get("newString") or ""),
        }]
    if tool == "MultiEdit":
        edits = args.get("edits")
        if not isinstance(edits, list):
            return []
        out: list[dict[str, str]] = []
        for edit in edits:
            if not isinstance(edit, dict):
                continue
            out.append({
                "file_path": file_path,
                "old_string": str(edit.get("old_string") or edit.get("oldString") or ""),
                "new_string": str(edit.get("new_string") or edit.get("newString") or ""),
            })
        return out
    return []


def _line_span_for_text(cwd: str, relative_path: str, needle: str) -> tuple[int, int] | None:
    if not needle:
        return None
    try:
        content = (Path(cwd) / relative_path).read_text(errors="replace")
    except OSError:
        return None
    index = content.find(needle)
    if index < 0:
        return None
    start = content.count("\n", 0, index) + 1
    end = start + needle.count("\n")
    if needle.endswith("\n") and end > start:
        end -= 1
    return start, max(start, end)


@contextmanager
def _serena_cwd(cwd: str):
    previous = os.environ.get("SERENA_CWD")
    os.environ["SERENA_CWD"] = cwd
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("SERENA_CWD", None)
        else:
            os.environ["SERENA_CWD"] = previous


def _symbol_rank(symbol: dict[str, Any]) -> tuple[int, int, int, str]:
    kind = str(symbol.get("kind") or "")
    priority = {
        "Method": 0,
        "Function": 0,
        "AsyncMethod": 0,
        "AsyncFunction": 0,
        "Constructor": 1,
        "Class": 5,
        "Struct": 5,
        "Interface": 5,
    }.get(kind, 3)
    start = int(symbol.get("start_line") or 0)
    end = int(symbol.get("end_line") or start)
    return priority, max(0, end - start), start, str(symbol.get("name_path") or "")


def _symbols_for_operation(cwd: str, op: dict[str, str], *, phase: str) -> list[dict[str, Any]]:
    relative_path = _relative_path(op["file_path"], cwd)
    primary = op["old_string"] if phase == "PreToolUse" else op["new_string"]
    fallback = op["new_string"] if phase == "PreToolUse" else op["old_string"]
    span = _line_span_for_text(cwd, relative_path, primary) or _line_span_for_text(cwd, relative_path, fallback)
    if span is None:
        return []
    try:
        with _serena_cwd(cwd):
            payload = runtime.symbols_in_range(relative_path, span[0], span[1])
    except Exception:
        return []
    symbols = payload.get("symbols") if isinstance(payload, dict) else None
    if not isinstance(symbols, list):
        return []
    ranked = sorted((s for s in symbols if isinstance(s, dict)), key=_symbol_rank)
    if not ranked:
        return []
    symbol = dict(ranked[0])
    symbol.setdefault("relative_path", relative_path)
    return [symbol]


def _symbols_for_operations(cwd: str, ops: list[dict[str, str]], *, phase: str) -> list[dict[str, Any]]:
    max_symbols = _env_int("SWELSP_EDIT_IMPACT_MAX_SYMBOLS", DEFAULT_MAX_SYMBOLS)
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for op in ops:
        for symbol in _symbols_for_operation(cwd, op, phase=phase):
            key = (str(symbol.get("relative_path") or ""), str(symbol.get("name_path") or ""))
            if not key[0] or not key[1] or key in seen:
                continue
            seen.add(key)
            out.append(symbol)
            if len(out) >= max_symbols:
                return out
    return out


def _leaf(name_path: str) -> str:
    normalized = name_path.replace("::", "/").replace("#", "/").replace(".", "/")
    return normalized.rstrip("/").rsplit("/", 1)[-1].strip()


def _reference_obj_is_definition(obj: dict[str, Any]) -> bool:
    for key in ("is_definition", "isDefinition", "definition"):
        value = obj.get(key)
        if isinstance(value, bool) and value:
            return True
        if isinstance(value, str) and value.lower() in {"true", "definition", "declaration"}:
            return True
    role = str(
        obj.get("reference_kind")
        or obj.get("referenceKind")
        or obj.get("role")
        or obj.get("symbol_role")
        or ""
    ).lower()
    return role in {"definition", "declaration"}


def _is_test_path(path: str) -> bool:
    path = path.replace("\\", "/")
    leaf = path.rsplit("/", 1)[-1]
    return (
        path.startswith(("test/", "tests/", "testing/", "spec/"))
        or "/test/" in path
        or "/tests/" in path
        or "/testing/" in path
        or "/spec/" in path
        or leaf.startswith("test_")
        or any(token in path for token in (".test.", ".spec.", "_test.", "_spec.", "Test.java"))
    )


def _line_is_comment_only(text: str) -> bool:
    stripped = text.strip()
    return stripped.startswith(("#", "//", "/*", "--")) or bool(re.match(r"^\s*\*\s", text))


def _reference_line(obj: dict[str, Any], target_leaf: str) -> int | None:
    snippet = obj.get("content_around_reference")
    if isinstance(snippet, str) and snippet.strip() and target_leaf:
        pattern = re.compile(rf"(?<![{_IDENTIFIER_CHARS}]){re.escape(target_leaf)}(?![{_IDENTIFIER_CHARS}])")
        for raw_line in snippet.splitlines():
            match = _SNIPPET_LINE_RE.match(raw_line)
            if not match:
                continue
            text = match.group(2)
            if pattern.search(text) and not _line_is_comment_only(text):
                return int(match.group(1))
    location = obj.get("body_location") if isinstance(obj.get("body_location"), dict) else None
    if location is None:
        location = obj.get("location") if isinstance(obj.get("location"), dict) else None
    if location is None:
        return None
    start = location.get("start_line")
    if start is None and isinstance(location.get("start"), dict):
        start = location["start"].get("line")
    return (start + 1) if isinstance(start, int) else None


def _remaining_timeout(default_timeout: int, deadline: float | None) -> int:
    if deadline is None:
        return default_timeout
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return 0
    return max(1, min(default_timeout, int(remaining)))


def _reference_payload(
    cwd: str,
    name_path: str,
    *,
    deadline: float | None = None,
    cache: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if cache is not None and name_path in cache:
        return cache[name_path]
    default_timeout = _env_int("SWELSP_EDIT_IMPACT_REF_TIMEOUT", 20)
    candidates = runtime._find_refs_name_path_candidates(name_path)  # noqa: SLF001 - shared normalization path
    if not candidates:
        candidates = [runtime._normalize_name_path(name_path)]  # noqa: SLF001
    for candidate in candidates:
        timeout = _remaining_timeout(default_timeout, deadline)
        if timeout <= 0:
            break
        args = ["find_referencing_symbols", "--name_path", candidate]
        with _serena_cwd(cwd):
            proc = runtime._run_serena(args, timeout=timeout)  # noqa: SLF001
        if proc.returncode != 0 or not (proc.stdout or "").strip():
            continue
        try:
            parsed = json.loads(proc.stdout)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            payload = parsed.get("references") if isinstance(parsed.get("references"), dict) else parsed
            if cache is not None:
                cache[name_path] = payload
            return payload
    if cache is not None:
        cache[name_path] = {}
    return {}


def _reference_entries(
    cwd: str,
    symbol: dict[str, Any],
    *,
    tests_only: bool | None,
    deadline: float | None = None,
    cache: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    name_path = str(symbol.get("name_path") or "")
    symbol_relative_path = str(symbol.get("relative_path") or "")
    target_leaf = _leaf(name_path)
    payload = _reference_payload(cwd, name_path, deadline=deadline, cache=cache)
    entries: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, int | None]] = set()
    for relative_path, kind_to_refs in payload.items():
        if relative_path == "__swelsp_meta__" or not isinstance(kind_to_refs, dict):
            continue
        rel = str(relative_path)
        is_test = _is_test_path(rel)
        if tests_only is not None and tests_only != is_test:
            continue
        for kind, refs in kind_to_refs.items():
            if not isinstance(refs, list):
                continue
            if str(kind).lower() == "file":
                continue
            for ref in refs:
                if not isinstance(ref, dict) or _reference_obj_is_definition(ref):
                    continue
                ref_name = str(ref.get("name_path") or ref.get("name") or "").strip()
                if not ref_name:
                    continue
                if rel == symbol_relative_path and ref_name == name_path:
                    continue
                line = _reference_line(ref, target_leaf)
                key = (rel, str(kind), ref_name, line)
                if key in seen:
                    continue
                seen.add(key)
                entries.append({
                    "relative_path": rel,
                    "kind": str(kind),
                    "name_path": ref_name,
                    "line": line,
                    "is_test": is_test,
                })
    entries.sort(key=lambda item: (item["relative_path"], item["line"] or 10**9, item["name_path"]))
    return entries


def _frontier_priority(entry: dict[str, Any], edited_path: str) -> tuple[int, str, str]:
    edited_dir = edited_path.rsplit("/", 1)[0] if "/" in edited_path else ""
    rel = str(entry.get("relative_path") or "")
    rel_dir = rel.rsplit("/", 1)[0] if "/" in rel else ""
    if edited_dir and rel_dir == edited_dir:
        priority = 0
    elif edited_dir and rel_dir.startswith(edited_dir.split("/", 1)[0]):
        priority = 1
    else:
        priority = 2
    return priority, rel, str(entry.get("name_path") or "")


def _test_reference_entries(
    cwd: str,
    symbol: dict[str, Any],
    *,
    cache: dict[str, dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    max_depth = _env_int("SWELSP_EDIT_IMPACT_TEST_BFS_DEPTH", DEFAULT_MAX_TEST_BFS_DEPTH)
    max_width = _env_int("SWELSP_EDIT_IMPACT_TEST_BFS_WIDTH", DEFAULT_MAX_TEST_BFS_WIDTH)
    max_queries = _env_int("SWELSP_EDIT_IMPACT_TEST_BFS_QUERIES", DEFAULT_MAX_TEST_BFS_QUERIES)
    wall_budget = _env_int("SWELSP_EDIT_IMPACT_TEST_BFS_WALL_SECONDS", DEFAULT_MAX_TEST_BFS_WALL_SECONDS)
    deadline = time.monotonic() + wall_budget
    edited_path = str(symbol.get("relative_path") or "")
    frontier = [dict(symbol)]
    seen: set[tuple[str, str]] = {(edited_path, str(symbol.get("name_path") or ""))}
    tests: list[dict[str, Any]] = []
    queries = 0
    stats: dict[str, Any] = {
        "depths_searched": 0,
        "queries_used": 0,
        "depth_at_first_hit": None,
        "frontier_widths": [],
        "wall_budget_s": wall_budget,
        "wall_budget_exhausted": False,
    }

    for depth in range(1, max_depth + 1):
        if not frontier or queries >= max_queries:
            break
        if time.monotonic() >= deadline:
            stats["wall_budget_exhausted"] = True
            break
        frontier = sorted(frontier, key=lambda item: _frontier_priority(item, edited_path))[:max_width]
        stats["depths_searched"] = depth
        stats["frontier_widths"].append(len(frontier))
        next_frontier: list[dict[str, Any]] = []
        for current in frontier:
            if queries >= max_queries:
                break
            if time.monotonic() >= deadline:
                stats["wall_budget_exhausted"] = True
                break
            queries += 1
            refs = _reference_entries(cwd, current, tests_only=None, deadline=deadline, cache=cache)
            for ref in refs:
                key = (str(ref.get("relative_path") or ""), str(ref.get("name_path") or ""))
                if key in seen:
                    continue
                seen.add(key)
                if ref.get("is_test"):
                    found = dict(ref)
                    found["depth"] = depth
                    if depth > 1:
                        found["via_name_path"] = current.get("name_path")
                        found["via_relative_path"] = current.get("relative_path")
                    tests.append(found)
                else:
                    next_frontier.append({
                        "relative_path": ref.get("relative_path"),
                        "name_path": ref.get("name_path"),
                        "kind": ref.get("kind"),
                    })
        if stats["wall_budget_exhausted"]:
            break
        if tests:
            stats["depth_at_first_hit"] = depth
            break
        frontier = next_frontier

    stats["queries_used"] = queries
    stats["total_test_hits"] = len(tests)
    return tests, stats


def _symbol_location(symbol: dict[str, Any]) -> str:
    rel = str(symbol.get("relative_path") or "?")
    start = symbol.get("start_line")
    end = symbol.get("end_line")
    if isinstance(start, int) and isinstance(end, int):
        return f"{rel}:L{start}-L{end}"
    return rel


def _format_ref(ref: dict[str, Any]) -> str:
    loc = ref["relative_path"]
    if isinstance(ref.get("line"), int):
        loc = f"{loc}:L{ref['line']}"
    text = f"{ref['name_path']} ({ref['kind']}) at {loc}"
    if ref.get("via_name_path"):
        text += f" via {ref['via_name_path']}"
    return text


def _read_def_suggestion(ref: dict[str, Any]) -> str:
    name = json.dumps(str(ref.get("name_path") or ""), ensure_ascii=False)
    rel = json.dumps(str(ref.get("relative_path") or ""), ensure_ascii=False)
    return f"next_tool_suggestion: read_def(name_path_pattern={name}, relative_path={rel})"


def _test_coverage_label(stats: dict[str, Any]) -> str:
    if stats.get("depth_at_first_hit") == 1:
        return "测试覆盖提示：以下测试直接引用你刚改的函数："
    return "测试覆盖提示：以下测试通过调用方间接覆盖你刚改的函数："


def _cap_text(text: str) -> str:
    if len(text) <= CONTEXT_CAP:
        return text
    return text[:CONTEXT_CAP] + f"\n[edit impact context truncated {len(text) - CONTEXT_CAP} chars]"


def _format_post_context(cwd: str, symbols: list[dict[str, Any]]) -> str:
    max_refs = _env_int("SWELSP_EDIT_IMPACT_MAX_REFS_PER_SYMBOL", DEFAULT_MAX_REFS_PER_SYMBOL)
    reference_cache: dict[str, dict[str, Any]] = {}
    lines = ["SWELSP edit impact post-check"]
    for symbol in symbols:
        lines.append(f"- {symbol.get('name_path')} ({symbol.get('kind')}) at {_symbol_location(symbol)}")
        callers = _reference_entries(cwd, symbol, tests_only=False, cache=reference_cache)
        lines.append("  - 事后提醒：你刚改的函数被以下地方调用，请检查是否需要同步修改：")
        if not callers:
            lines.append("    - 未发现非测试调用者。")
        else:
            for ref in callers[:max_refs]:
                lines.append(f"    - {_format_ref(ref)}")
                lines.append(f"      {_read_def_suggestion(ref)}")
            if len(callers) > max_refs:
                lines.append(f"    - ... {len(callers) - max_refs} more callers omitted")

        refs, stats = _test_reference_entries(cwd, symbol, cache=reference_cache)
        if not refs:
            if stats["wall_budget_exhausted"]:
                lines.append(f"  - 未在 {stats['wall_budget_s']}s 预算内通过调用关系发现相关测试。")
            else:
                lines.append("  - 未通过调用关系发现相关测试。")
            continue
        lines.append(f"  - {_test_coverage_label(stats)}")
        for ref in refs[:max_refs]:
            lines.append(f"  - {_format_ref(ref)}")
        if len(refs) > max_refs:
            lines.append(f"  - ... {len(refs) - max_refs} more tests omitted")
    return _cap_text("\n".join(lines))


def _context_output(event_name: str, text: str) -> dict[str, Any]:
    return {
        "hookSpecificOutput": {
            "hookEventName": event_name,
            "additionalContext": text,
        }
    }


def handle_event(event: dict[str, Any]) -> dict[str, Any] | None:
    event_name = _hook_event_name(event)
    if event_name != "PostToolUse":
        return None
    if _tool_name(event) not in EDIT_TOOLS:
        return None
    ops = _edit_operations(event)
    if not ops:
        return None
    cwd = _event_cwd(event)
    symbols = _symbols_for_operations(cwd, ops, phase=event_name)
    if not symbols:
        return None
    return _context_output(event_name, _format_post_context(cwd, symbols))


def main() -> int:
    try:
        event = json.loads(sys.stdin.read() or "{}")
    except Exception:
        return 0
    if not isinstance(event, dict):
        return 0
    output = handle_event(event)
    if output:
        sys.stdout.write(json.dumps(output, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
