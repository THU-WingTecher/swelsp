"""Harness-independent symbol annotation for grep/rg observations.

Shared text and JSON rendering use Annotator's per-call budget. GrepHook
preserves mini-swe-agent's per-instance cache, container path mapping and single-file
format. These existing arm policies deliberately remain distinct.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
import shlex

from swelsp_core.structural_fallback import structural_symbols_for_file

SRC_EXTS = (".py", ".go", ".rs", ".java", ".php", ".js", ".jsx", ".ts",
            ".tsx", ".rb", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs",
            ".kt", ".scala", ".swift")
LINE_RE = re.compile(r"^(\S[^:\n]*?)(:)(\d+)(:)", re.M)
# Per-call budget: a grep that hits dozens of files must not parse every file to annotate it.
MAX_NEW_FILES = int(os.environ.get("SWELSP_ENRICH_MAX_FILES")
                    or os.environ.get("SWELSP_OC_ENRICH_MAX_FILES", "10"))


class Annotator:
    """Map (path, line) to the innermost enclosing symbol, within the budget."""

    def __init__(self, root: Path):
        self.root = root
        self._cache: dict[str, object] = {}
        self._budget = MAX_NEW_FILES
        self.hits = 0

    def rel_for(self, raw_path: str) -> str | None:
        p = raw_path.strip()
        if p.startswith("./"):
            p = p[2:]
        if p.startswith(str(self.root)):
            p = p[len(str(self.root)):].lstrip("/")
        elif p.startswith("/"):
            return None
        if not p.endswith(SRC_EXTS):
            return None
        return p if (self.root / p).is_file() else None

    def _symbols(self, rel: str):
        if rel in self._cache:
            return self._cache[rel]
        if self._budget <= 0:
            return None
        self._budget -= 1
        try:
            syms = structural_symbols_for_file(rel, self.root / rel) or None
        except Exception:
            syms = None
        self._cache[rel] = syms
        return syms

    @staticmethod
    def _innermost(syms, line_no: int) -> str | None:
        best = None
        for sym in syms:
            start = getattr(sym, "start_line", None)
            end = getattr(sym, "end_line", None)
            if start is None or end is None or not (start <= line_no <= end):
                continue
            if best is None or (end - start) < (best[1] - best[0]):
                best = (start, end, getattr(sym, "name_path", ""))
        return best[2] if best and best[2] else None

    def name_path(self, raw_path: str, line_no: int) -> str | None:
        rel = self.rel_for(raw_path)
        if rel is None:
            return None
        syms = self._symbols(rel)
        if not syms:
            return None
        found = self._innermost(syms, line_no)
        if found:
            self.hits += 1
        return found


def annotate_text(text: str, root: Path) -> str:
    """`path:line:content` -> `path:line::name_path:content` (mini-swe-agent format)."""
    ann = Annotator(root)

    def repl(m: re.Match) -> str:
        name_path = ann.name_path(m.group(1), int(m.group(3)))
        if not name_path:
            return m.group(0)
        return f"{m.group(1)}:{m.group(3)}::{name_path}:"

    out = LINE_RE.sub(repl, text)
    return out if ann.hits else text


def annotate_rg_json(text: str, root: Path) -> str:
    """Append `    ::name_path` to the rendered line of each match event.

    OpenCode parses this event stream, so its structure must stay intact. The
    annotation goes in `data.lines.text`, which OpenCode passes to the model as
    opaque content.
    """
    ann = Annotator(root)
    out_lines = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            out_lines.append(line)
            continue
        try:
            evt = json.loads(stripped)
        except Exception:
            out_lines.append(line)
            continue
        try:
            if evt.get("type") == "match":
                data = evt["data"]
                path = (data.get("path") or {}).get("text") or ""
                line_no = data.get("line_number")
                body = (data.get("lines") or {}).get("text")
                if path and line_no and isinstance(body, str):
                    name_path = ann.name_path(path, int(line_no))
                    if name_path:
                        data["lines"]["text"] = body.rstrip("\n") + f"    ::{name_path}\n"
                        out_lines.append(json.dumps(evt))
                        continue
        except Exception:
            pass
        out_lines.append(line)
    return "\n".join(out_lines) + ("\n" if text.endswith("\n") else "")


_GREP_CMD_RE = re.compile(r"(?:^|[|;&\s])(?:grep|rg)\s")


class GrepHook:
    """Search annotation with per-instance caching and per-call budget (mini-swe-agent policy)."""
    _MAX_NEW_FILES = 10

    def __init__(self, worktree):
        self._worktree = Path(worktree)
        self._sym_cache = {}

    def _rel_for(self, raw_path: str) -> str | None:
        p = raw_path.strip()
        if p.startswith("./"):
            p = p[2:]
        if p.startswith("/testbed/"):
            p = p[len("/testbed/"):]
        elif p.startswith(str(self._worktree)):
            p = p[len(str(self._worktree)):].lstrip("/")
        elif p.startswith("/"):
            return None
        if not p.endswith(SRC_EXTS):
            return None
        return p if (self._worktree / p).is_file() else None

    def _symbols_for(self, rel: str, budget: list) -> list | None:
        if rel in self._sym_cache:
            return self._sym_cache[rel]
        if budget[0] <= 0:
            return None  # over per-observation lookup budget; not cached
        budget[0] -= 1
        syms = None
        try:
            from swelsp_core.structural_fallback import structural_symbols_for_file
            syms = structural_symbols_for_file(rel, self._worktree / rel) or None
        except Exception:
            syms = None
        self._sym_cache[rel] = syms
        return syms

    _innermost = staticmethod(Annotator._innermost)

    @staticmethod
    def _single_file_target(command: str) -> str | None:
        """grep on ONE file prints no filename, so hook
        lines look like '42:content'. Extract that single file target from
        the command so those lines can still be annotated (and get their
        filename back)."""
        try:
            tokens = shlex.split(command.replace("&&", " ").replace("||", " ").replace(";", " "))
        except ValueError:
            return None
        try:
            gi = max(i for i, t in enumerate(tokens) if t in ("grep", "rg", "egrep", "fgrep"))
        except ValueError:
            return None
        args = tokens[gi + 1:]
        if any(a.startswith("-") and ("r" in a[1:] or "l" in a[1:]) for a in args if a.startswith("-") and not a.startswith("--")):
            return None
        paths = [a for a in args if not a.startswith("-") and a.endswith(SRC_EXTS)]
        # first non-option arg is the pattern; a single trailing source path
        # means single-file mode (grep omits the filename prefix)
        return paths[-1] if len(paths) == 1 else None

    def apply(self, command: str, output: str) -> str:
        if not _GREP_CMD_RE.search(" " + command):
            return output
        if not output:
            return output
        budget = [self._MAX_NEW_FILES]
        annotated = 0

        def annotate(raw_path, line_no):
            rel = self._rel_for(raw_path)
            if rel is None:
                return None
            syms = self._symbols_for(rel, budget)
            if not syms:
                return None
            return self._innermost(syms, line_no)

        def repl(m):
            nonlocal annotated
            name_path = annotate(m.group(1), int(m.group(3)))
            if not name_path:
                return m.group(0)
            annotated += 1
            return f"{m.group(1)}:{m.group(3)}::{name_path}:"

        new_output = LINE_RE.sub(repl, output)

        single = self._single_file_target(command)
        if single is not None and new_output == output:
            def repl_single(m):
                nonlocal annotated
                name_path = annotate(single, int(m.group(1)))
                if not name_path:
                    return m.group(0)
                annotated += 1
                return f"{single}:{m.group(1)}::{name_path}:"
            new_output = re.sub(r"^(\d+):", repl_single, output, flags=re.M)

        return new_output if annotated else output


_FLAG_WITH_VALUE = {"-e", "-f", "--glob", "-g", "--regexp", "--file", "--type", "-t"}


def single_file_target(rest: list[str], root: Path) -> str | None:
    """The one file a search was scoped to, when output carries no `path:` prefix.

    grep/rg print `line:content` (no filename) whenever exactly one file is
    searched, so the `path:line:` annotator never matches. The path has to
    come from argv, not from the output.
    """
    cand: list[str] = []
    skip = False
    for i, tok in enumerate(rest):
        if skip:
            skip = False
            continue
        if tok in _FLAG_WITH_VALUE:
            skip = True
            continue
        if tok.startswith("-") or tok == "--":
            continue
        cand.append(tok)
    # first non-flag is the pattern; the rest are paths
    paths = [c for c in cand[1:]] if len(cand) > 1 else []
    if len(paths) != 1:
        return None
    p = paths[0]
    full = p if os.path.isabs(p) else os.path.join(str(root), p)
    return p if os.path.isfile(full) else None


def annotate_search(output: str, root: Path, arguments: list[str]) -> str:
    """Annotate a search result, preserving JSON and single-file text shapes."""
    if "--json" in arguments:
        output = annotate_rg_json(output, root)
    else:
        target = single_file_target(arguments, root)
        if target and not re.search(r"^[^\s:]+:\d+:", output, re.M):
            # re-attach the filename so the shared annotator can match,
            # then strip it again so the model sees its original shape
            prefixed = re.sub(r"^(\d+:)", target + r":\1", output, flags=re.M)
            ann = annotate_text(prefixed, root)
            output = re.sub(r"^" + re.escape(target) + r":(\d+:)", r"\1",
                         ann, flags=re.M)
        else:
            output = annotate_text(output, root)
    return output
