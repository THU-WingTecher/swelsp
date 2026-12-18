"""Definitions enclosing grep/rg hits, for Claude Code and Codex PostToolUse hooks.

Parsing is local and budgeted per call by `Annotator`; no language server starts.
The hook gives the model `context` and shows the user a one-line notice.
"""
from __future__ import annotations

import re
import shlex
from pathlib import Path

from .grep import LINE_RE, Annotator, single_file_target

MAX_SYMBOLS = 30
SEARCH_PROGRAMS = {"rg", "grep", "egrep", "fgrep"}
_SEPARATORS = {"|", "||", "&&", ";"}


def _search_args(command: str) -> list[str] | None:
    """Arguments of the first grep/rg (or `git grep`) in a shell command."""
    try:
        tokens = shlex.split(command)
    except ValueError:
        return None
    for index, token in enumerate(tokens):
        name = Path(token).name
        if name in SEARCH_PROGRAMS or (name == "git" and tokens[index + 1:index + 2] == ["grep"]):
            rest = tokens[index + (2 if name == "git" else 1):]
            cut = next((i for i, t in enumerate(rest) if t in _SEPARATORS), len(rest))
            return rest[:cut]
    return None


def is_search(command: str) -> bool:
    return _search_args(command) is not None


def search_target(command: str, root: Path) -> str | None:
    """The single file a shell search was scoped to; its output omits the filename."""
    args = _search_args(command)
    return single_file_target(args, root) if args else None


def _innermost(symbols, line_no: int):
    best = None
    for sym in symbols:
        if sym.start_line <= line_no <= sym.end_line and (
                best is None or sym.end_line - sym.start_line < best.end_line - best.start_line):
            best = sym
    return best


def symbol_context(output: str, root: Path, single_file: str | None = None) -> tuple[str, int]:
    """Model context listing each distinct enclosing definition, and how many were listed."""
    hits = [(m.group(1), int(m.group(3))) for m in LINE_RE.finditer(output)]
    if not hits and single_file:
        hits = [(single_file, int(n)) for n in re.findall(r"^(\d+):", output, re.M)]
    annotator = Annotator(root)
    found: dict[tuple[str, str], tuple[int, int, list[int]]] = {}
    for raw_path, line_no in hits:
        rel = annotator.rel_for(raw_path)
        symbols = annotator._symbols(rel) if rel else None
        sym = _innermost(symbols, line_no) if symbols else None
        if sym is None:
            continue
        key = (rel, sym.name_path)
        if key not in found:
            if len(found) == MAX_SYMBOLS:
                continue
            found[key] = (sym.start_line, sym.end_line, [])
        found[key][2].append(line_no)
    if not found:
        return "", 0
    lines = ["SWELSP: definitions enclosing the search hits above (file:start-end symbol <- hit lines)"]
    for (rel, name_path), (start, end, hit_lines) in found.items():
        lines.append(f"{rel}:{start}-{end} {name_path} <- {', '.join(map(str, hit_lines))}")
    lines.append("Read one with swelsp read_def(name_path_pattern=<symbol>, relative_path=<file>).")
    return "\n".join(lines), len(found)
