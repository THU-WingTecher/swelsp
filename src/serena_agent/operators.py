"""Trace-analysis operator (analyze_trace) on top of Serena primitives.

All other LSPRAG-style operators (get_tokens/deep_think/call_chain/analyze_code/
goto_*/read_symbol_hyperlinked/verify_patch) were removed in a dead-code
cleanup; analyze_trace stays because the CC trace hook invokes it via
`swelsp_core.cli call trace_analysis` -> `serena-call analyze_trace`.
"""
from __future__ import annotations
import logging
from pathlib import Path
from typing import Any, TYPE_CHECKING
if TYPE_CHECKING:
    from serena.agent import SerenaAgent
FUNCTION_LIKE_KINDS = {6, 9, 12}  # Method, Constructor, Function
STDLIB_MARKERS = (
    # Python
    "site-packages/",
    "dist-packages/",
    "/usr/lib/python",
    "/usr/lib64/python",
    "/.venv/",
    "/venv/",
    "/lib/python",
    # Go (added 2026-05-05 for multilingual Swelsp support)
    "/usr/local/go/src/",
    "/usr/lib/go/src/",
    "/go/src/runtime/",
    # Rust
    "/.cargo/registry/",
    "/.rustup/toolchains/",
    "/rustc/",
    # Node / JS / TS
    "/node_modules/",
    # Ruby
    "/.gem/",
    "/.rbenv/",
    "/.rvm/",
    "/lib/ruby/",
    # Java
    "/.m2/repository/",
    "/.gradle/caches/",
    # PHP — note: /vendor/ is convention but can include first-party code in
    # some PHP repos; we keep it because intelephense uses the same convention.
    "/vendor/composer/",
    # C / C++
    "/usr/include/",
    "/usr/local/include/",
)

def _project(agent: "SerenaAgent"):
    """Active project (raises if no project active)."""
    return agent.get_active_project_or_raise()

def _project_root(agent: "SerenaAgent") -> Path:
    return Path(_project(agent).project_root).resolve()

def _retriever(agent: "SerenaAgent"):
    """Construct a fresh LanguageServerSymbolRetriever for the active project."""
    from serena.symbol import LanguageServerSymbolRetriever
    return LanguageServerSymbolRetriever(_project(agent))

def _to_relative(root: Path, abs_path: str) -> str | None:
    try:
        candidate = Path(abs_path)
        if not candidate.is_absolute():
            candidate = root / candidate
        rp = candidate.resolve()
        return str(rp.relative_to(root.resolve()))
    except (ValueError, OSError):
        return None

def _resolve_target_symbol(retr, name_path: str, relative_path: str):
    """Find and return the LanguageServerSymbol matching name_path in relative_path.
    Returns (sym, error_str). If sym is None, error_str describes why.
    """
    try:
        matches = retr.find(name_path, within_relative_path=relative_path)
    except Exception as e:
        return None, f"find() failed: {e}"
    if not matches:
        return None, f"symbol {name_path!r} not found in {relative_path}"
    # Prefer exact-name-path match if multiple.
    exact = [m for m in matches if m.get_name_path() == name_path]
    if exact:
        return exact[0], None
    return matches[0], None

def _symbol_body(sym, project_root: Path) -> tuple[str, int, int]:
    """Return (body_text, body_start_line_0based, body_start_col_0based).

    Falls back to slicing the file directly if `sym.body` is None.
    """
    body = sym.body
    start = sym.body_start_position or {"line": 0, "character": 0}
    end = sym.body_end_position or start
    start_line = start.get("line", 0)
    start_col = start.get("character", 0)
    if body:
        return body, start_line, start_col
    # Fallback: slice the file.
    rel = sym.relative_path
    if rel:
        try:
            text = (project_root / rel).read_text(errors="replace").splitlines()
            sl, el = start_line, end.get("line", start_line)
            return "\n".join(text[sl: el + 1]), start_line, start_col
        except Exception:
            pass
    return "", start_line, start_col

def _find_enclosing_symbol(symbols, target_line: int, ancestors: list):
    """DFS: return (deepest_symbol, [name1, name2, ..., deepest_name]) where
    each ancestor's range contains target_line. Returns (None, []) if no
    symbol at this level contains the line."""
    best = None
    best_chain: list = []
    for sym in symbols:
        rng = sym.get("range") or sym.get("location", {}).get("range")
        if not rng:
            continue
        start = rng.get("start", {}).get("line", 0)
        end = rng.get("end", {}).get("line", start)
        if not (start <= target_line <= end):
            continue
        # This symbol contains the line — try to drill into a child
        chain = ancestors + [sym.get("name", "?")]
        children = sym.get("children") or []
        deeper, deeper_chain = _find_enclosing_symbol(children, target_line, chain)
        if deeper is not None:
            return deeper, deeper_chain
        # No deeper match: this symbol is the deepest
        return sym, chain
    return best, best_chain

def _find_enclosing_function_symbol(
    symbols, target_line: int
) -> "tuple[Any | None, list[str]]":
    """Like ``_find_enclosing_symbol`` but returns the deepest ancestor whose
    ``kind`` is function-like (Method=6, Constructor=9, Function=12).

    Used by ``_lsp_name_path_at`` when ``MSWEA_TRACE_FRAME_FUNC_KIND=1`` to
    avoid resolving frame sites to local-variable or import-line identifiers.
    Multi-language: FUNCTION_LIKE_KINDS covers the normalized kind values that
    solidlsp's 57-language-server abstraction reports for callable symbols.

    Returns ``(None, [])`` if the frame line is not inside any function-kind
    symbol (e.g. module-level code) — caller skips the frame.
    """
    best_func: "Any | None" = None
    best_chain: list = []

    def _walk(syms, acc_chain: list) -> None:
        nonlocal best_func, best_chain
        for sym in syms:
            rng = sym.get("range") or sym.get("location", {}).get("range")
            if not rng:
                continue
            start = rng.get("start", {}).get("line", 0)
            end = rng.get("end", {}).get("line", start)
            if not (start <= target_line <= end):
                continue
            chain = acc_chain + [sym.get("name", "?")]
            kind = sym.get("kind")
            if kind in FUNCTION_LIKE_KINDS:
                # Record this as the current deepest function-kind ancestor
                best_func = sym
                best_chain = chain
            # Always recurse — a child may be a deeper function-kind symbol
            _walk(sym.get("children") or [], chain)

    _walk(symbols, [])
    return best_func, best_chain

def _lsp_name_path_at(
    agent: "SerenaAgent",
    rel_path: str,
    line_1based: int,
    function_hint: str | None = None,
    func_kind: bool = False,
) -> str | None:
    """Return ``Class/method`` (or just ``method``) for the symbol containing
    ``line_1based`` in ``rel_path``, resolved via the language server.

    Multi-language: works wherever Serena's SolidLSP layer supports the
    file's language (Python/basedpyright, TypeScript/tsserver, Go/gopls,
    Java/jdtls, ...). Replaces the Python-`ast`-only ``_resolve_class_method``.

    ``function_hint`` (when given) is the function name from the traceback's
    "in <name>" line. The LSP often returns a DEEPER symbol than the
    traceback intends (a helper called at the same line). When a hint is
    provided and matches a symbol in the enclosing chain, the result is
    trimmed to that level. Falls back to the deepest if no match.

    ``func_kind=True`` (v16.1): resolve to the deepest function-kind ancestor
    (SymbolKind ∈ {Method=6, Constructor=9, Function=12}) instead of the
    deepest syntactic encloser. Use ONLY from the FRAME SYMBOLS enrichment
    block — NOT from the main TRACE FRAMES table loop — to avoid corrupting
    the trace table for frames in non-function scopes.

    Returns None if the LSP call fails or no symbol contains the line.
    """
    try:
        retr = _retriever(agent)
        ls = retr.get_language_server(rel_path)
        doc_symbols = ls.request_document_symbols(rel_path)
        root_symbols = doc_symbols.root_symbols
    except Exception:
        return None
    target_line = max(0, line_1based - 1)  # LSP is 0-based
    # MSWEA_TRACE_FRAME_FUNC_KIND=1 (v16.1): resolve to function-kind ancestor
    # (Method/Constructor/Function, SymbolKind ∈ {6,9,12}) instead of the
    # deepest syntactic encloser. Prevents local-variable / import-line
    # identifiers from masquerading as FRAME SYMBOLS payload sites.
    # IMPORTANT: this flag must only be set when called from the FRAME SYMBOLS
    # enrichment block — NOT from the main TRACE FRAMES table loop. Callers
    # that build the trace table should pass func_kind=False (the default).
    if func_kind:
        enclosing, name_chain = _find_enclosing_function_symbol(root_symbols, target_line)
    else:
        enclosing, name_chain = _find_enclosing_symbol(root_symbols, target_line, [])
    if enclosing is None or not name_chain:
        return None
    # If the traceback hinted at a function name, trim the chain to the
    # deepest ancestor whose name matches.
    if function_hint:
        for i in range(len(name_chain) - 1, -1, -1):
            if name_chain[i] == function_hint:
                return "/".join(name_chain[: i + 1])
    return "/".join(name_chain)
import ast as _ast  # local alias to avoid colliding with anything below
import os as _os
import re as _re
import time as _time
_TRACE_FRAME_RE = _re.compile(r'^\s*File "([^"]+)", line (\d+), in (\S+)\s*$')
_PATH_LINE_RE = _re.compile(
    r'(?:^|[\s"\'`(\[<])'
    # Path: any non-space/quote/bracket sequence ending in a known source
    # extension. Forbids '<' / '>' to skip synthetic frames like `<string>`.
    r'([^\s"\'`(\)\[\]<>|]+?\.'
    r'(?:py|pyx|pyi|js|jsx|ts|tsx|mjs|cjs|java|kt|go|rs|rb|php|c|cc|cpp|cxx|h|hpp|hh|swift|dart|scala))'
    r':(\d+)'
    # Lookahead: the extracted path:line must be followed by a separator.
    # Allows `path:line:col`, `path:line) `, `path:line\n`, etc.
    r'(?=[\s:,)\]>]|$)'
)

def _extract_in_package_path_line_pairs(
    text: str, project_root: Path
) -> list[tuple[str, int]]:
    """Return unique in-package ``(path, line)`` pairs extracted from runner
    output, in order of first appearance.

    LSP-layer scope (multi-language): path matching is by source-file
    extension only; symbol resolution belongs to the LSP via
    ``_lsp_name_path_at``. This complements the format-specific parsers
    above without depending on any single language's traceback shape.
    """
    pairs: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for m in _PATH_LINE_RE.finditer(text):
        path = _normalize_trace_path(m.group(1), project_root)
        if path is None:
            continue
        line = int(m.group(2))
        key = (path, line)
        if key in seen:
            continue
        seen.add(key)
        pairs.append(key)
    return pairs

def _normalize_trace_path(path: str, project_root: Path) -> str | None:
    """Return an in-package path for runner output, or ``None``.

    Some build tools run from a subdirectory and print paths such as
    ``../../extmod/foo.c:64``. The hook usually knows the project root, not the
    transient shell cwd inside `cd subdir && make`, so a direct project-root
    resolution would falsely classify the frame as out-of-package. As a bounded
    fallback, strip leading ``./`` / ``../`` components only when the stripped
    path actually exists under the project root.
    """
    if _is_in_package(path, project_root):
        return path

    candidate = Path(path)
    if candidate.is_absolute():
        return None

    parts = list(candidate.parts)
    changed = False
    while parts and parts[0] in {".", ".."}:
        parts.pop(0)
        changed = True
    if not changed or not parts:
        return None

    stripped = Path(*parts)
    if not (project_root / stripped).exists():
        return None
    stripped_s = str(stripped)
    return stripped_s if _is_in_package(stripped_s, project_root) else None
_FAILURE_MARKER_RE = _re.compile(
    r'\b(?:raise|throw|throws|assert\w*|panic!?|fail|expect)\b'
    r'|\b\w*(?:Error|Exception|Failure|Failed)\b'
    r'|\.fail\(|\.expect\('
)

def _line_looks_like_failure_site(file_path: str, line_no: int) -> bool:
    """Heuristic gate: does the source line contain raise/throw/assert/etc?

    Multi-language by construction (markers cover the major dynamic+typed
    language families). Reads only the target line — bounded I/O. Returns
    False on any read failure (gate fails closed → frame is suppressed when
    we cannot inspect it).
    """
    try:
        with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
            for i, line in enumerate(f, 1):
                if i == line_no:
                    return bool(_FAILURE_MARKER_RE.search(line))
                if i > line_no:
                    break
    except Exception:
        pass
    return False
_EXC_NAMES = (
    "Error", "Exception", "Warning", "Interrupt", "Exit",
    "StopIteration", "GeneratorExit",
)
_TRACE_EXC_RE = _re.compile(
    r"^([A-Za-z_][\w.]*(?:" + "|".join(_EXC_NAMES) + r"))(?:: (.*))?$"
)

def _parse_python_traceback(text: str) -> tuple[list[dict[str, Any]], str]:
    """Parse a string containing Python traceback frames.

    Returns ``(frames, exception_line)`` where:
      - ``frames`` is a list of ``{"file": str, "line": int, "symbol": str,
        "snippet": str}`` in execution order (caller first, deepest last).
      - ``exception_line`` is the raw exception line (e.g. ``ValueError: foo``)
        or ``""`` if no exception line was found.

    The parser tolerates pytest noise (assertion rewrite headers, captured
    output, multiple traceback chains). On chained exceptions it returns the
    LAST chain (the one closest to the failure marker).
    """
    lines = text.splitlines()
    all_chains: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    exception = ""

    i = 0
    while i < len(lines):
        m = _TRACE_FRAME_RE.match(lines[i])
        if m:
            file_path = m.group(1)
            line_no = int(m.group(2))
            symbol = m.group(3)
            snippet = ""
            if i + 1 < len(lines):
                nxt = lines[i + 1].strip()
                if nxt and not _TRACE_FRAME_RE.match(lines[i + 1]):
                    snippet = nxt
            current.append({
                "file": file_path,
                "line": line_no,
                "symbol": symbol,
                "snippet": snippet,
            })
            i += 2 if snippet else 1
            continue
        # Detect chain breaks ("During handling of the above exception ..." /
        # "The above exception was the direct cause ...").
        s = lines[i].strip()
        if (("the above exception" in s.lower() and "another exception" in s.lower())
                or ("the above exception" in s.lower() and "direct cause" in s.lower())):
            if current:
                all_chains.append(current)
                current = []
        # Detect exception line — we keep updating; the LAST one we see wins.
        if not lines[i].startswith(" "):
            m_exc = _TRACE_EXC_RE.match(s)
            if m_exc and current:
                # Grab the actual exception line from the input (preserves message)
                exception = s
        i += 1

    if current:
        all_chains.append(current)
    frames = all_chains[-1] if all_chains else []
    return frames, exception
_TRACE_RE_JAVA = _re.compile(
    r"^\s*at\s+(?:[\w.$-]+/)?([\w.$<>]+)\(([^:)]+\.java):(\d+)\)\s*$"
)
_TRACE_RE_JS = _re.compile(
    r"^\s*at\s+(?:([\w.$<>\[\] ]+?)\s+\()?([^()\s]+\.(?:js|jsx|ts|tsx|mjs|cjs)):(\d+)(?::\d+)?\)?\s*$"
)
_TRACE_RE_GO_FILE = _re.compile(
    r"^\s+([^\s:]+\.go):(\d+)\b"
)
_TRACE_RE_RUST_FN = _re.compile(r"^\s*\d+:\s+(\S+)\s*$")
_TRACE_RE_RUST_AT = _re.compile(r"^\s+at\s+(\S+\.rs):(\d+)(?::\d+)?\s*$")
_TRACE_RE_RUST_PANIC_AT = _re.compile(
    r"^thread '[^']+'(?: \([^)]*\))? panicked at "
    r"(?:'[^']*',\s*)?(\S+\.rs):(\d+)(?::\d+)?[:\s]*$"
)
_TRACE_RE_RUBY = _re.compile(
    r"^\s*(\S+\.rb):(\d+):in\s+[`'\"]([^'\"`]+)[`'\"]\s*$"
)
_TRACE_RE_PHP = _re.compile(
    r"^(?:#\d+\s+)?(\S+\.php)\((\d+)\)(?::\s*(.+))?\s*$"
)
_TRACE_RE_CXX = _re.compile(
    r"^\s*(?:#\d+\s+0x[0-9a-fA-F]+\s+in\s+(\S+)\s+)?"
    r"(\S+\.(?:c|cc|cpp|cxx|h|hpp|hh)):(\d+)(?::\d+)?\b"
)
_TRACE_RE_CXX_LINKER = _re.compile(
    r"^(\S+\.(?:c|cc|cpp|cxx|h|hpp|hh)):\(.+\):\s+undefined reference\b"
)

def _parse_multilang_traceback(text: str) -> tuple[list[dict[str, Any]], str]:
    """Try the 8 non-Python stack-trace formats and return unified frames.

    Returns ``(frames, exception_line)``. Falls back to ``""`` exception when
    none of the formats reveals an explicit one (most non-Python runners
    don't print a "<ExceptionClass>: <msg>" terminator like Python does).

    The parser does NOT distinguish languages downstream — it returns one
    flat frame list. ``analyze_trace``'s in-package filter handles
    language-agnostic stdlib filtering (via the extended STDLIB_MARKERS).
    """
    lines = text.splitlines()
    frames: list[dict[str, Any]] = []
    exception_line = ""

    # First pass: easy single-line matchers (Java, JS, Ruby, PHP, C/C++).
    cxx_linker_symbol = ""
    for line in lines:
        m_linker_fn = _re.match(r"^/usr/bin/ld: .+: in function [`'](.+)[`']:", line)
        if m_linker_fn:
            cxx_linker_symbol = m_linker_fn.group(1)
            continue
        m = _TRACE_RE_JAVA.match(line)
        if m:
            frames.append({"file": m.group(2), "line": int(m.group(3)),
                           "symbol": m.group(1).rsplit(".", 1)[-1],
                           "snippet": ""})
            continue
        m = _TRACE_RE_JS.match(line)
        if m:
            frames.append({"file": m.group(2), "line": int(m.group(3)),
                           "symbol": (m.group(1) or "<anonymous>").strip(),
                           "snippet": ""})
            continue
        m = _TRACE_RE_RUST_PANIC_AT.match(line)
        if m:
            frames.append({"file": m.group(1), "line": int(m.group(2)),
                           "symbol": "", "snippet": ""})
            continue
        m = _TRACE_RE_RUBY.match(line)
        if m:
            frames.append({"file": m.group(1), "line": int(m.group(2)),
                           "symbol": m.group(3), "snippet": ""})
            continue
        m = _TRACE_RE_PHP.match(line)
        if m:
            frames.append({"file": m.group(1), "line": int(m.group(2)),
                           "symbol": (m.group(3) or "").strip(),
                           "snippet": ""})
            continue
        m = _TRACE_RE_CXX.match(line)
        if m:
            frames.append({"file": m.group(2), "line": int(m.group(3)),
                           "symbol": m.group(1) or "",
                           "snippet": ""})
            continue
        m = _TRACE_RE_CXX_LINKER.match(line)
        if m:
            frames.append({"file": m.group(1), "line": 1,
                           "symbol": cxx_linker_symbol, "snippet": ""})
            continue

    # Second pass: two-line formats (Go file/fn, Rust fn/at).
    i = 0
    while i < len(lines):
        m = _TRACE_RE_GO_FILE.match(lines[i])
        if m:
            # The previous line typically holds "package.Func(args)".
            fn = ""
            if i > 0:
                prev = lines[i - 1].strip()
                # Strip trailing "(...)"
                if "(" in prev:
                    prev = prev[: prev.index("(")]
                fn = prev.rsplit(".", 1)[-1] if "." in prev else prev
            frames.append({"file": m.group(1), "line": int(m.group(2)),
                           "symbol": fn, "snippet": ""})
            i += 1
            continue
        m = _TRACE_RE_RUST_FN.match(lines[i])
        if m and i + 1 < len(lines):
            m2 = _TRACE_RE_RUST_AT.match(lines[i + 1])
            if m2:
                frames.append({"file": m2.group(1), "line": int(m2.group(2)),
                               "symbol": m.group(1).rsplit("::", 1)[-1],
                               "snippet": ""})
                i += 2
                continue
        i += 1

    # Try to surface a leading exception line — language-specific heuristics.
    for line in lines:
        s = line.strip()
        if not s:
            continue
        # Java: "Exception in thread \"main\" java.lang.NullPointerException: ..."
        if s.startswith("Exception in thread"):
            exception_line = s
            break
        # JS: "TypeError: Cannot read properties of undefined ..."
        if _re.match(r"^[A-Z]\w+(Error|Exception|Warning):", s):
            exception_line = s
            break
        # Go: "panic: <msg>"
        if s.startswith("panic:"):
            exception_line = s
            break
        # Rust: "thread '...' panicked at '<msg>', src/lib.rs:42:13"
        if "panicked at" in s:
            exception_line = s
            break
        # PHP: "PHP Fatal error: ..." / "Fatal error: ..."
        if s.startswith(("PHP Fatal error", "Fatal error")):
            exception_line = s
            break
        # Ruby: "<class>: <msg> (RuntimeError)" — stop at first parenthesized
        if _re.search(r"\([A-Z]\w+(?:Error|Exception)\)\s*$", s):
            exception_line = s
            break

    return frames, exception_line

def _parse_traceback(text: str) -> tuple[list[dict[str, Any]], str]:
    """Unified entry point — try Python first (cheap, exact), then multi-lang.

    Returns ``(frames, exception_line)``. Frames returned as the same dict
    shape regardless of source language.
    """
    frames, exc = _parse_python_traceback(text)
    if frames:
        return frames, exc
    return _parse_multilang_traceback(text)
_COLLECTION_ERROR_PATTERNS = (
    # (label, regex). Order matters — the first match wins so we surface
    # the most actionable error first.
    ("import error",
     _re.compile(r"^(ModuleNotFoundError|ImportError)\s*:.*$", _re.MULTILINE)),
    ("pytest config",
     _re.compile(r"^pytest\.PytestConfigWarning\s*:.*$", _re.MULTILINE)),
    ("import-path mismatch",
     _re.compile(r"_pytest\.pathlib\.ImportPathMismatchError\s*:.*$", _re.MULTILINE)),
    ("conftest import",
     _re.compile(r"^ImportError while loading conftest.*$", _re.MULTILINE)),
    ("collection error",
     _re.compile(r"^_pytest\.config\.exceptions\.UsageError\s*:.*$", _re.MULTILINE)),
    ("syntax error",
     _re.compile(r"^SyntaxError\s*:.*$", _re.MULTILINE)),
)

def _extract_collection_error(body: str) -> str:
    """Scan a pytest stdout+stderr blob for the most actionable underlying
    error when all frames came back as stdlib/site-packages noise. Returns
    an empty string if no recognizable pattern matched. Caps output to the
    first ~6 matched lines so diagnostics stay tight.
    """
    if not body:
        return ""
    hits: list[str] = []
    for label, pat in _COLLECTION_ERROR_PATTERNS:
        for m in pat.finditer(body):
            line = m.group(0).strip()
            if line and line not in hits:
                hits.append(f"  [{label}] {line}")
            if len(hits) >= 6:
                break
        if len(hits) >= 6:
            break
    return "\n".join(hits)

def _is_in_package(file_path: str, project_root: Path) -> bool:
    """A frame is in-package iff its file lives under ``project_root`` AND not
    under any stdlib / site-packages marker.

    Handles both absolute paths (e.g. ``/tmp/work/src/x.py``) and relative
    paths (e.g. ``tests/x.py``, emitted by pytest) — relative paths are
    joined to ``project_root`` before resolution, NOT to the bridge's cwd
    (which is wherever the pilot ran from, not the worktree).
    """
    # Synthetic frame sources are never in-package, regardless of source
    # language. Python emits `<string>` (from `python -c`), `<frozen ...>`
    # (frozen modules), `<unknown>` (anonymous functions in some traces);
    # JS V8 emits `<anonymous>`, etc. None of these correspond to real
    # source files in any project, so they cannot be in-package by
    # construction. Without this guard, joining `project_root / "<string>"`
    # resolves to a fake subpath that incorrectly looks in-package.
    if file_path.startswith("<") and file_path.endswith(">"):
        return False
    if any(m in file_path for m in STDLIB_MARKERS):
        return False
    try:
        candidate = Path(file_path)
        if not candidate.is_absolute():
            candidate = project_root / candidate
        p = candidate.resolve()
        root = project_root.resolve()
        if root == p:
            return False
        return root in p.parents
    except Exception:
        return False

def _resolve_class_method(file_path: str, line: int, function_name: str) -> str:
    """Return ``Class/method`` if ``function_name`` at ``line`` is inside a
    class scope. Else return ``function_name`` unchanged."""
    try:
        src = Path(file_path).read_text()
        tree = _ast.parse(src)
    except Exception:
        return function_name
    for node in _ast.walk(tree):
        if not isinstance(node, _ast.ClassDef):
            continue
        cls_start = node.lineno
        cls_end = max(
            (getattr(n, "end_lineno", None) or getattr(n, "lineno", cls_start))
            for n in _ast.walk(node)
        )
        if not (cls_start <= line <= cls_end):
            continue
        for child in node.body:
            if isinstance(child, (_ast.FunctionDef, _ast.AsyncFunctionDef)) \
                    and child.name == function_name:
                fn_start = child.lineno
                fn_end = getattr(child, "end_lineno", None) or fn_start
                if fn_start <= line <= fn_end:
                    return f"{node.name}/{function_name}"
    return function_name

def _extract_test_source_via_lsp(
    agent: "SerenaAgent",
    file_path: str,
    line: int,
    function_name: str,
    project_root: Path,
    max_lines: int = 80,
) -> str | None:
    """Fetch the function's body via the LSP backend (Serena's find_symbol).

    This is the preferred path: same mechanism that ``analyze_code`` uses
    to read symbol bodies, so the source is the LSP-resolved canonical
    body (handles overloads, decorators, indent normalisation consistently).
    Returns None if the symbol can't be resolved.
    """
    rel = _to_relative(project_root, file_path) or file_path
    # v10: prefer LSP-resolved name_path. ast walk is fallback only.
    name_path = _lsp_name_path_at(agent, rel, line, function_hint=function_name) \
                or _resolve_class_method(file_path, line, function_name)
    try:
        retr = _retriever(agent)
        sym, _err = _resolve_target_symbol(retr, name_path, rel)
    except Exception:
        return None
    if sym is None:
        # Try with bare function name (without Class/ prefix) — class-scope
        # resolution can mismatch when the failing test is parametrize'd
        # via decorators that insert wrapper functions.
        bare_fn = function_name
        if bare_fn != name_path:
            try:
                sym, _err = _resolve_target_symbol(retr, bare_fn, rel)
            except Exception:
                return None
        if sym is None:
            return None
    try:
        body, _start, _end = _symbol_body(sym, project_root)
    except Exception:
        return None
    body_lines = body.splitlines()
    if len(body_lines) > max_lines:
        body_lines = body_lines[:max_lines] + [
            f"  ... ({len(body.splitlines()) - max_lines} more lines elided)"
        ]
    return "\n".join(body_lines)

def _rel_to_module(rel_path: str) -> str:
    """Convert a relative path like ``pylint/lint/pylinter.py`` to dotted
    module form ``pylint.lint.pylinter`` for the FRAME SYMBOLS ``fqn`` line."""
    p = rel_path.replace("\\", "/").lstrip("/")
    for ext in (".py", ".pyi", ".pyx"):
        if p.endswith(ext):
            p = p[: -len(ext)]
            break
    return p.replace("/", ".")

def _frame_refs_lines(
    agent: "SerenaAgent",
    name_path: str,
    rel_path: str,
    top_n: int = 5,
) -> list[str]:
    """Return the ``refs:`` lines for a frame block. A stable failure marker
    lets the runner count partial failures while retaining frame bodies.

    Reuses Serena's built-in ``find_referencing_symbols`` tool — the same
    backend the (now-pruned) v16-3 ``analyze_code`` CALLERS section used.
    Output JSON shape:
        { "<file>": { "<symbol_kind>": [ {"name_path": "...",
                       "body_location": {"start_line": N, ...}}, ... ] }, ... }
    """
    try:
        fr_tool = agent.get_tool_by_name("find_referencing_symbols")
        fr_out = fr_tool.apply_ex(name_path=name_path, relative_path=rel_path)
    except Exception:
        return ["  refs:     (refs query unavailable) [trace_refs_failed]"]
    import json as _json
    try:
        fr_data = (
            _json.loads(fr_out)
            if fr_out and fr_out.strip().startswith("{")
            else None
        )
    except Exception:
        fr_data = None
    if isinstance(fr_out, str) and fr_out.startswith("Reference lookup fallback:"):
        return [f"  refs:     {fr_out.splitlines()[0]}"]
    if not isinstance(fr_data, dict):
        return ["  refs:     (refs query unavailable) [trace_refs_failed]"]
    callers: list[str] = []
    for caller_file, kind_to_syms in fr_data.items():
        if not isinstance(kind_to_syms, dict):
            continue
        for _kind, sym_list in kind_to_syms.items():
            if not isinstance(sym_list, list):
                continue
            for sym_entry in sym_list:
                if not isinstance(sym_entry, dict):
                    continue
                loc = sym_entry.get("body_location") or {}
                ln = loc.get("start_line")
                ref_name = sym_entry.get("name_path", "?")
                if ln is not None:
                    callers.append(f"{caller_file}:{ln + 1} {ref_name}")
    n = len(callers)
    if n == 0:
        return ["  refs:     0 callers"]
    shown = callers[:top_n]
    out_lines = [
        f"  refs:     {n} caller{'s' if n != 1 else ''} (top {len(shown)} shown):"
    ]
    for c in shown:
        out_lines.append(f"      {c}")
    if n > top_n:
        out_lines.append(f"      ... ({n - top_n} more)")
    return out_lines

def _build_frame_symbol_block(
    agent: "SerenaAgent",
    rel_path: str,
    name_path: str,
    frame_line: int,
    project_root: Path,
    body_max_lines: int = 30,
    with_refs: bool = False,
    refs_top_n: int = 5,
    anchor_only: bool = False,
) -> str | None:
    """Render a single frame's structural-context block: fqn + clipped body
    + siblings [+ refs when ``with_refs``]. Returns None on resolution
    failure (caller skips the frame; the trace table itself is preserved).

    ``anchor_only=True`` (v16.2): emit fqn + refs only — skip body and
    siblings. Used when the func-kind walk found no function ancestor but
    MSWEA_TRACE_FRAME_ANCHOR_ONLY_NON_FUNC=1 is set; the class-level fqn
    is still a useful navigation anchor for contract-blind cases even when
    the body would be a 1-2 line attribute assignment.

    Body is fetched via the same path ``_extract_test_source_via_lsp`` uses
    so output is consistent with the existing FAILING TEST SOURCE section.
    Siblings come from the same ``request_document_symbols`` call
    ``_lsp_name_path_at`` already issued upstream (re-issued here to avoid
    coupling that helper's private return shape).
    """
    try:
        retr = _retriever(agent)
    except Exception:
        return None

    # v16.2 anchor-only: emit fqn + refs only — skip body/siblings entirely.
    # The class-level fqn is a useful navigation anchor even when the resolved
    # symbol is a class attribute (body would be 1-2 lines of noise).
    if anchor_only:
        fqn = _rel_to_module(rel_path) + "." + name_path.replace("/", ".")
        lines = [
            f"[{rel_path}:{frame_line} — {name_path}]",
            f"  fqn:      {fqn}  (non-function site — fqn and refs only)",
        ]
        if with_refs:
            refs_lines = _frame_refs_lines(agent, name_path, rel_path, refs_top_n)
            if refs_lines:
                lines.extend(refs_lines)
        return "\n".join(lines)

    sym, _err = _resolve_target_symbol(retr, name_path, rel_path)
    if sym is None:
        bare = name_path.rsplit("/", 1)[-1]
        if bare != name_path:
            sym, _err = _resolve_target_symbol(retr, bare, rel_path)
    if sym is None:
        return None
    try:
        body, _start, _col = _symbol_body(sym, project_root)
    except Exception:
        return None
    body_lines = body.splitlines()
    if len(body_lines) > body_max_lines:
        elided = len(body_lines) - body_max_lines
        body_lines = body_lines[:body_max_lines] + [
            f"  ... ({elided} more lines elided)"
        ]

    sibling_names: list[str] = []
    try:
        ls = retr.get_language_server(rel_path)
        doc_symbols = ls.request_document_symbols(rel_path)
        roots = doc_symbols.root_symbols
        target_line0 = max(0, frame_line - 1)
        enclosing, name_chain = _find_enclosing_symbol(roots, target_line0, [])
        if enclosing is not None and name_chain:
            if len(name_chain) == 1:
                parent_children = list(roots)
            else:
                parent_children = list(roots)
                for nm in name_chain[:-1]:
                    nxt = next(
                        (s for s in parent_children if s.get("name") == nm),
                        None,
                    )
                    if nxt is None:
                        parent_children = []
                        break
                    parent_children = nxt.get("children") or []
            self_name = name_chain[-1]
            for s in parent_children:
                nm = s.get("name", "")
                if nm and nm != self_name:
                    sibling_names.append(nm)
    except Exception:
        pass

    fqn = _rel_to_module(rel_path) + "." + name_path.replace("/", ".")
    lines = [
        f"[{rel_path}:{frame_line} — {name_path}]",
        f"  fqn:      {fqn}",
        "  body:",
    ]
    for bl in body_lines:
        lines.append(f"      {bl}")
    if sibling_names:
        shown_sibs = sibling_names[:8]
        extra = len(sibling_names) - len(shown_sibs)
        sib_line = f"  siblings: {', '.join(shown_sibs)}"
        if extra > 0:
            sib_line += f" (+ {extra} more)"
        lines.append(sib_line)

    if with_refs:
        refs_lines = _frame_refs_lines(agent, name_path, rel_path, refs_top_n)
        if refs_lines:
            lines.extend(refs_lines)
    return "\n".join(lines)

def analyze_trace(agent: "SerenaAgent", body: str | None = None) -> str:
    """Parse a test runner's output (pytest / python -m / unittest) and
    return a frame table the agent can plug into ``analyze_code``.

    Input: ``body`` is the test runner's stdout+stderr (typically piped from
    ``pytest <id> -xvs --tb=long 2>&1 | serena-call analyze_trace``).

    Output: an ``EXCEPTION`` line + a ``TRACE FRAMES`` table listing each
    in-package frame with its ``Class/method`` name and source path. The
    agent plugs any of those names into ``analyze_code --name_path X
    --relative_path Y`` to inspect the symbol's body.

    No frame registry is maintained — frames are emitted with their raw
    name + path, mirroring the design of v3+ (no Sn machinery).
    """
    if not body:
        return (
            "ERROR: analyze_trace requires the test runner's output.\n"
            "Pipe pytest stdout+stderr in via stdin, e.g.:\n"
            "  python -m pytest tests/test_x.py::test_y -xvs --tb=long 2>&1 \\\n"
            "    | serena-call analyze_trace"
        )

    project_root = _project_root(agent)
    # 2026-05-05: try Python parser first (regression-safe), then 8-language
    # multi-lang parser (Java/JS/TS/Go/Rust/Ruby/PHP/C/C++) for SWE-bench
    # Multilingual support. See _parse_multilang_traceback for the format set.
    frames, exception = _parse_traceback(body)
    in_pkg = [f for f in frames if _is_in_package(f["file"], project_root)]

    # 2026-05-08: union with the language-agnostic <path>:<line> scanner —
    # picks up frames in formats the language-specific parsers miss
    # (e.g. pytest's `<file>:<line>:` form, gtest assertions, Java logged-
    # exception lines), without adding more format-specific regex. Symbol
    # names are deferred to LSP via `_lsp_name_path_at` (multi-language).
    # Per EXPERIMENTATION_PRINCIPLES.md §1: scope = LSP layer.
    seen_keys = {(f["file"], f["line"]) for f in in_pkg}
    for path, line in _extract_in_package_path_line_pairs(body, project_root):
        if (path, line) in seen_keys:
            continue
        seen_keys.add((path, line))
        in_pkg.append({"file": path, "line": line, "symbol": "", "snippet": ""})

    if not in_pkg:
        if frames:
            raw = "\n".join(
                f"  {f['file']}:{f['line']}    in {f['symbol']}" for f in frames
            )
            # P9 fix: when all frames are stdlib / site-packages, the test
            # almost certainly failed during pytest collection (config parse,
            # plugin load, conftest import) rather than inside the test
            # itself. Surface the underlying ModuleNotFoundError/ImportError/
            # collection-error message so the agent sees the actionable
            # cause rather than the misleading "no in-package frames" head.
            diag = _extract_collection_error(body)
            hint = ""
            if diag:
                hint = (
                    "\n\nCOLLECTION ERROR DETECTED — pytest failed during setup, "
                    "not in the test itself:\n"
                    f"{diag}\n\n"
                    "Common fixes:\n"
                    "  - `pip install -e . --break-system-packages` in the worktree to install the testbed package\n"
                    "  - Ensure the failing test ID is correct (try `pytest --collect-only <test_path>` to verify)\n"
                    "  - For ImportPathMismatchError, use `python -m pytest` from the worktree root"
                )
            return (
                "Found a traceback but no in-package frames (all stdlib / "
                "site-packages).\n\n"
                "Raw traceback frames:\n" + raw + hint
            )
        head = body[:1500].rstrip()
        return (
            "No traceback found in input (tried Python + 8 multi-lang formats "
            "+ language-agnostic path:line scan).\n\n"
            "If the test passed (no traceback to analyze), pick a different "
            "test or run with verbose mode (e.g. `-xvs --tb=long` for pytest, "
            "`-v` for go test, `--nocapture` for cargo test) so the traceback "
            "is surfaced.\n\n"
            f"First {min(len(body), 1500)} chars of input:\n{head}"
        )

    out: list[str] = []
    out.append(f"EXCEPTION: {exception}" if exception else "EXCEPTION: (not parsed)")
    out.append("")
    out.append(f"TRACE FRAMES (in-package, deepest first — {len(in_pkg)} total):")
    # in-package frames are in execution order (caller→callee). Deepest is last.
    for f in reversed(in_pkg):
        rel = _to_relative(project_root, f["file"]) or f["file"]
        # v10: prefer LSP-resolved name_path (multi-language), with the
        # traceback's `in <func>` hint to pick the right level when the
        # LSP returns a deeper-nested symbol. Fall back to ast-based
        # _resolve_class_method only if LSP returns nothing.
        name_path = _lsp_name_path_at(agent, rel, f["line"], function_hint=f["symbol"]) \
                    or _resolve_class_method(f["file"], f["line"], f["symbol"])
        out.append(f"  {rel}:{f['line']}    {name_path}")
        if f["snippet"]:
            out.append(f"       {f['snippet']}")

    # v6: surface the failing test's source body so the agent can see WHAT
    # the test is exercising — not just where it crashed. Critical for
    # broaden-the-except-clause cases (astroid-1866) and overshoot-prevention
    # (sqlfluff-1733): a developer would always read the test before patching.
    # The "test frame" is the shallowest in-package frame whose file path
    # contains a "test" segment.
    test_frame = None
    for f in in_pkg:
        path_segments = Path(f["file"]).parts
        if any("test" in seg.lower() for seg in path_segments):
            test_frame = f
            break
    if test_frame is not None:
        test_src = _extract_test_source_via_lsp(
            agent,
            test_frame["file"],
            test_frame["line"],
            test_frame["symbol"],
            project_root,
        )
        if test_src:
            test_rel = _to_relative(project_root, test_frame["file"]) or test_frame["file"]
            out.append("")
            out.append(f"FAILING TEST SOURCE ({test_rel}, function {test_frame['symbol']}):")
            out.append(test_src)

    # FRAME SYMBOLS enrichment (te / ter, gated). Re-routes the post-
    # trace_analysis read_symbol / grep-symbol motion (53% of follow-ups in
    # v15-r baseline) into the tool surface (P8). Body clipped to 30 lines
    # per frame; siblings capped at 8; refs at top-5 (ter only). A 5s wall
    # budget covers the whole enrichment loop — on overrun the remaining
    # frames are skipped and the trace table itself is never blocked.
    if _os.getenv("MSWEA_TRACE_FRAME_SYMBOLS") == "1":
        seen_keys: set[tuple[str, int]] = set()
        if test_frame is not None:
            # Test frame is already shown verbatim above — skip duplication.
            seen_keys.add((test_frame["file"], test_frame["line"]))
        with_refs = _os.getenv("MSWEA_TRACE_FRAME_REFS") == "1"
        # gating mode: "0"/unset=off, "1"=deepest exempt, "2"=strict (all frames gated)
        _gating_val = _os.getenv("MSWEA_TRACE_FRAME_GATING", "0")
        gating = _gating_val in ("1", "2")
        gating_strict = _gating_val == "2"
        try:
            refs_top_n = max(1, int(_os.getenv("MSWEA_TRACE_FRAME_REFS_TOPN", "5")))
        except ValueError:
            refs_top_n = 5
        deadline = _time.monotonic() + 5.0
        enriched_blocks: list[str] = []
        # Track number of frames that have been considered for emission (post
        # seen_keys / test-frame dedup). The first such frame is the "deepest
        # non-test in-package frame" — under gating it always fires. Later
        # frames must pass the failure-marker gate. Using a counter (rather
        # than raw enumerate idx) keeps the semantics correct when the
        # deepest reversed entry is the already-rendered test frame.
        considered = 0
        for f in list(reversed(in_pkg))[:3]:
            if _time.monotonic() >= deadline:
                enriched_blocks.append(
                    "  (further frame enrichment skipped — 5s time budget exceeded)"
                )
                break
            key = (f["file"], f["line"])
            if key in seen_keys:
                continue
            seen_keys.add(key)
            # Signal-quality gate (MSWEA_TRACE_FRAME_GATING=1): the first
            # non-test in-package frame considered always fires (it is the
            # failure site by stack-trace convention); outer frames fire only
            # when the source line carries a failure marker. Addresses Case 4
            # precision problem from V16_CASE_STUDIES (deprecation-warning
            # frames resolving to local-var symbols add noise without signal).
            # mode 1: deepest exempt; outer frames need failure marker
            # mode 2: ALL frames need failure marker (strict)
            needs_gate = gating and (gating_strict or considered > 0)
            if needs_gate and not _line_looks_like_failure_site(f["file"], f["line"]):
                considered += 1
                continue
            considered += 1
            rel = _to_relative(project_root, f["file"]) or f["file"]
            # func_kind=True: resolve to function-kind ancestor, not local var.
            # Scoped to FRAME SYMBOLS only — main TRACE FRAMES table uses default.
            use_func_kind = _os.getenv("MSWEA_TRACE_FRAME_FUNC_KIND") == "1"
            use_anchor_only = _os.getenv("MSWEA_TRACE_FRAME_ANCHOR_ONLY_NON_FUNC") == "1"
            name_path = _lsp_name_path_at(
                agent, rel, f["line"], function_hint=f["symbol"],
                func_kind=use_func_kind,
            )
            # v16.2: when func-kind walk returns None (no function ancestor),
            # fall back to non-function resolution to get the class/attribute
            # anchor. Emit fqn + refs only (anchor_only=True) — no body noise.
            anchor_only = False
            if not name_path and use_func_kind and use_anchor_only:
                name_path = _lsp_name_path_at(
                    agent, rel, f["line"], function_hint=f["symbol"],
                    func_kind=False,
                )
                anchor_only = name_path is not None
            if not name_path:
                continue
            block = _build_frame_symbol_block(
                agent, rel, name_path, f["line"], project_root,
                with_refs=with_refs, refs_top_n=refs_top_n,
                anchor_only=anchor_only,
            )
            if block:
                enriched_blocks.append(block)
        if enriched_blocks:
            out.append("")
            out.append(
                "FRAME SYMBOLS (deepest in-package frames, structural context):"
            )
            out.append("")
            out.extend(enriched_blocks)

    out.append("")
    out.append("To inspect any frame's symbol, call:")
    out.append("  read_def(relative_path=<file>, name_path_pattern=<Class>/<method>)")
    out.append("  find_symbol(name_path_pattern=<Class>/<method>, relative_path=<file>)")
    out.append("  get_code_overview(relative_path=<file>)")
    return "\n".join(out)
