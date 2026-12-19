"""Protocol-neutral swelsp runtime.

This module owns tool argument normalization and dispatch. Agent adapters call
`run_tool()` or the CLI entry point; they should not know Serena command shapes.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from swelsp_core.output_format import collect_json_objects as _collect_json_objects
from swelsp_core.output_format import format_find_refs_error
from swelsp_core.output_format import format_find_refs_tree as _format_find_refs_tree
from swelsp_core.output_format import format_outline_result
from swelsp_core.output_format import format_read_def_empty_result
from swelsp_core.output_format import format_read_def_fallback_note
from swelsp_core.output_format import format_read_def_grep_fallback
from swelsp_core.output_format import is_find_refs_fallback_text
from swelsp_core.output_format import symbol_range as _symbol_range
from swelsp_core.structural_fallback import structural_outline_json
from swelsp_core.structural_fallback import structural_symbols_for_file
from swelsp_core.tool_manifest import resolve_tool_name, strip_tool_prefix
from swelsp_core.tool_manifest import alias_map as _manifest_alias_map

_SRC_DIR = Path(__file__).resolve().parent.parent  # .../src
from swelsp_core.tool_paths import serena_bin

SERENA_BIN = serena_bin()

_GLOB_OR_REGEX_RE = re.compile(r"\.\*|\.\+|[*?]|\\.")
_GLOB_SPLIT_RE = re.compile(r"\.\*|\.\+|[*?]|\\.")
_LANG_KW_PREFIX_RE = re.compile(
    r"^(fn|func|function|def|type|struct|enum|class|interface|trait|impl|module|var|let|const|val)\s+",
    re.IGNORECASE,
)


# Native command builders — no minisweagent dependency. These translate
# swelsp tool names + args into the `serena-call <verb> --flag value …`
# strings the executor runs. Ported from the historical
# minisweagent.models.utils.{actions_toolcall, v14_edit_toolcall} modules so
# the swelsp surface stays byte-equivalent while the vendor dependency is
# removed from the default path (see PROPOSAL_portable_swelsp.md).
import shlex as _shlex  # noqa: E402


def _build_serena_command(tool_name: str, args: dict[str, Any]) -> str:
    if tool_name == "outline_file":
        return (
            "serena-call get_symbols_overview "
            f"--relative_path {_shlex.quote(str(args['relative_path']))} --depth 16"
        )
    if tool_name == "read_symbol":
        pat = str(args.get("name_path_pattern", ""))
        if "." in pat and "/" not in pat and not pat.startswith("."):
            pat = pat.replace(".", "/")
        cmd = f"serena-call find_symbol --name_path_pattern {_shlex.quote(pat)} --include_body"
        if args.get("relative_path"):
            cmd += f" --relative_path {_shlex.quote(str(args['relative_path']))}"
        return cmd
    if tool_name == "find_symbol_references":
        # opt48: normalize Class.method → Class/method here too (was only
        # on the find_symbol_definition path; agent's natural syntax now
        # works for find_symbol_references as well).
        np = _normalize_name_path(str(args['name_path']))
        cmd = f"serena-call find_referencing_symbols --name_path {_shlex.quote(np)}"
        if args.get("relative_path"):
            cmd += f" --relative_path {_shlex.quote(str(args['relative_path']))}"
        if args.get("keyword_filter"):
            cmd += f" --keyword_filter {_shlex.quote(str(args['keyword_filter']))}"
        return cmd
    if tool_name == "trace_analysis":
        test_cmd = args.get("test_command")
        if test_cmd:
            # Wrap in `( ... ) 2>&1` so the redirection survives even when
            # test_cmd contains its own pipes/redirects.
            return f"( {test_cmd} ) 2>&1 | serena-call analyze_trace"
        body = args.get("body")
        if body is not None:
            return f"printf '%s' {_shlex.quote(str(body))} | serena-call analyze_trace"
        return "echo 'trace_analysis: must pass test_command or body' >&2; false"
    raise ValueError(f"Unknown code-aware tool: {tool_name}")


try:
    from serena_agent.output_sanitize import sanitize_tool_output as _sanitize_tool_output  # noqa: E402
except Exception:
    _NSPKG_PTH_ERROR_RE = re.compile(
        r"Error processing line 1 of [^\r\n]*-nspkg\.pth:\s*"
        r"(?:\r?\n)+[ \t]*Traceback \(most recent call last\):.*?"
        r"[ \t]*AttributeError: 'NoneType' object has no attribute 'loader'\s*"
        r"(?:\r?\n)+Remainder of file ignored\s*",
        re.DOTALL,
    )

    def _sanitize_tool_output(text: str | None) -> str:
        if not text:
            return ""
        return re.sub(r"\n{3,}", "\n\n", _NSPKG_PTH_ERROR_RE.sub("", text))


NAV_REASONING_NAMES = {
    "outline_file",
    "read_symbol",
    "find_symbol_references",
    "trace_analysis",
}
REJECTED_PUBLIC_TOOL_NAMES = {
    "read_symbol",
    "read_symbol_definition",
    "find_symbol_references",
}


@dataclass(frozen=True)
class ToolResult:
    stdout: str = ""
    stderr: str = ""
    returncode: int = 0

    @property
    def text(self) -> str:
        stdout = _sanitize_tool_output(self.stdout)
        stderr = _sanitize_tool_output(self.stderr)
        if stderr:
            return stdout + ("\n--- stderr ---\n" if stdout else "") + stderr
        return stdout


def project_cwd() -> str:
    return os.environ.get("SERENA_CWD") or os.getcwd()


def runner_env() -> dict[str, str]:
    env = os.environ.copy()
    path_parts = [str(SERENA_BIN), env.get("PATH", "")]
    env["PATH"] = ":".join(path_parts)
    env["PYTHONNOUSERSITE"] = "1"
    return env


def _lsp_dependency_warning_prefix() -> str:
    path = Path(project_cwd()) / ".serena" / "lsp_dependency_warnings.json"
    if not path.exists():
        return ""
    try:
        parsed = json.loads(path.read_text())
    except Exception:
        return ""
    if not isinstance(parsed, list):
        return ""
    lines = ["LSP ENVIRONMENT NOTICE:"]
    for item in parsed:
        if not isinstance(item, dict):
            continue
        language = str(item.get("language") or "unknown")
        server = str(item.get("server") or "language server")
        dependency = str(item.get("dependency_label") or item.get("dependency") or "external dependency")
        message = str(item.get("message") or "").strip()
        install = str(item.get("install_suggestion") or "").strip()
        line = f"- {language}/{server}: missing {dependency}."
        if message:
            line += f" {message}"
        if install:
            line += f" Install suggestion: {install}"
        lines.append(line)
    if len(lines) == 1:
        return ""
    return "\n".join(lines) + "\n\n"


def _with_lsp_dependency_warnings(text: str) -> str:
    prefix = _lsp_dependency_warning_prefix()
    if not prefix or text.startswith(prefix):
        return text
    return prefix + text


def _relative_to_cwd(value: str) -> str:
    cwd = Path(project_cwd()).resolve()
    try:
        p = Path(value)
        if p.is_absolute():
            try:
                return str(p.resolve().relative_to(cwd))
            except Exception:
                return str(p)
        return str(p)
    except Exception:
        return value


def normalize_args(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    args = dict(args)

    file_path_in = args.get("filePath") or args.get("file_path")
    if file_path_in and not args.get("relative_path"):
        args["relative_path"] = _relative_to_cwd(str(file_path_in))

    # codex 0.130.0 occasionally converts snake_case MCP tool params to
    # camelCase when forwarding from the model — observed in V40 iter2 with
    # relativePath / namePath / fileMask. Translate back so downstream
    # symbolic dispatch (which is snake_case throughout) sees the canonical
    # names regardless of which JSON shape codex sent.
    _CAMEL_ALIASES = {
        "relativePath": "relative_path",
        "namePath": "name_path",
        "fileMask": "file_mask",
        "testCommand": "test_command",
        "allowMultiple": "allow_multiple",
    }
    for camel, snake in _CAMEL_ALIASES.items():
        if camel in args and snake not in args:
            args[snake] = args.pop(camel)

    if isinstance(args.get("relative_path"), str):
        args["relative_path"] = _relative_to_cwd(args["relative_path"])

    # replace_in_file arg-shape audit (2026-05-20, codex V40 pilot):
    # Serena's ReplaceContentTool.apply() canonical signature is
    #   apply(relative_path, needle, repl, mode, allow_multiple_occurrences=False)
    # ── i.e. needle/repl/mode are CORRECT names; the only rename is
    # allow_multiple → allow_multiple_occurrences. The old translation
    # (which converted needle→pattern, repl→replacement, allow_multiple→count)
    # caused 28 silent "TypeError: ReplaceContentTool.apply() got an
    # unexpected keyword argument 'pattern'" errors in the V40 pilot
    # because the serena tool never accepted those flags. _build_edit_command
    # (below) is the surface that needs updating to use --needle/--repl/--mode.
    if tool_name == "replace_in_file":
        if "allow_multiple_occurrences" not in args and "allow_multiple" in args:
            args["allow_multiple_occurrences"] = bool(args["allow_multiple"])

    # Canonical read_def accepts old argument spelling, but old tool names are
    # rejected at run_tool entry and are not aliases.
    if tool_name == "read_symbol" and "name_path_pattern" not in args:
        if "name_path" in args:
            args["name_path_pattern"] = args.pop("name_path")
    return args


def _resolve_project_file(relative_path: str) -> tuple[Path, str]:
    if not relative_path or "\x00" in relative_path:
        raise ValueError("unsafe or empty relative_path")
    root = Path(project_cwd()).resolve()
    candidate = Path(relative_path)
    full_path = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    try:
        rel = full_path.relative_to(root)
    except ValueError:
        raise ValueError(f"path escapes project root: {relative_path}") from None
    if not full_path.is_file():
        raise ValueError(f"path is not a file: {relative_path}")
    return full_path, rel.as_posix()


def _candidate_files(root: Path, base: Path, limit: int = 8) -> list[str]:
    search_root = base if base.is_dir() else root
    try:
        files = [
            p.resolve().relative_to(root).as_posix()
            for p in search_root.rglob("*")
            if p.is_file()
        ]
    except (OSError, ValueError):
        return []
    return sorted(files)[:limit]


def _path_validation_error(relative_path: str, *, expect_file: bool = True) -> str | None:
    if not relative_path or "\x00" in relative_path:
        return "invalid_relative_path: relative_path is empty or unsafe"
    root = Path(project_cwd()).resolve()
    candidate = Path(relative_path)
    full_path = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    try:
        rel = full_path.relative_to(root).as_posix()
    except ValueError:
        return f"path_escapes_project: relative_path={relative_path!r}"
    if not full_path.exists():
        matches = sorted(
            p.resolve().relative_to(root).as_posix()
            for p in root.rglob(candidate.name)
            if p.is_file()
        )[:8]
        suffix = ""
        if matches:
            suffix = " Candidate files: " + ", ".join(matches)
        return f"path_not_found: relative_path={relative_path!r}.{suffix}"
    if expect_file and full_path.is_dir():
        candidates = _candidate_files(root, full_path)
        suffix = ""
        if candidates:
            suffix = " Candidate files: " + ", ".join(candidates)
        return f"path_is_directory: relative_path={rel!r}; expected a source file.{suffix}"
    if expect_file and not full_path.is_file():
        return f"path_not_file: relative_path={rel!r}"
    return None


def _env_int(name: str, default: int, *, minimum: int = 1) -> int:
    try:
        value = int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default
    return max(minimum, value)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"", "0", "false", "off", "no"}


_OUTLINE_DIR_SKIP_NAMES = {
    ".git",
    "__pycache__",
    "build",
    "dist",
    "node_modules",
    "target",
    "vendor",
}


def _directory_child_rel(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.name


def _directory_file_suffix(path: Path) -> str:
    suffix = path.suffix.lower()
    return f" ({suffix})" if suffix else ""


def _outline_directory_fallback(relative_path: str) -> ToolResult | None:
    if not relative_path or "\x00" in relative_path:
        return None
    root = Path(project_cwd()).resolve()
    candidate = Path(relative_path)
    full_path = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    try:
        rel = full_path.relative_to(root).as_posix()
    except ValueError:
        return None
    if not full_path.is_dir():
        return None

    def entry_key(path: Path) -> tuple[int, str]:
        try:
            priority = 0 if path.is_dir() else 1 if path.is_file() else 2
        except OSError:
            priority = 2
        return (priority, path.name.lower())

    max_entries = _env_int("SWELSP_OUTLINE_DIR_MAX_ENTRIES", 80)
    max_files = _env_int("SWELSP_OUTLINE_DIR_MAX_FILES", max_entries)
    max_depth = _env_int("SWELSP_OUTLINE_DIR_MAX_DEPTH", 2)
    lines = [
        f"Directory overview fallback for {rel!r}:",
    ]
    emitted_entries = 0
    emitted_files = 0
    omitted_entries = 0
    omitted_files = 0
    omitted_dirs = 0
    saw_visible_entry = False

    def walk(directory: Path, *, depth: int, indent: str) -> None:
        nonlocal emitted_entries, emitted_files, omitted_dirs, omitted_entries, omitted_files, saw_visible_entry
        try:
            children = sorted(directory.iterdir(), key=entry_key)
        except OSError:
            return
        for index, child in enumerate(children):
            if emitted_entries >= max_entries:
                omitted_entries += len(children) - index
                break
            try:
                is_dir = child.is_dir()
                is_file = child.is_file()
            except OSError:
                is_dir = False
                is_file = False
            if is_dir and child.name in _OUTLINE_DIR_SKIP_NAMES:
                omitted_dirs += 1
                continue
            child_rel = _directory_child_rel(child, root)
            if is_dir:
                suffix = "/" if not child_rel.endswith("/") else ""
                lines.append(f"{indent}[dir] {child_rel}{suffix}")
                saw_visible_entry = True
                emitted_entries += 1
                if depth < max_depth:
                    walk(child, depth=depth + 1, indent=indent + "  ")
                else:
                    lines.append(f"{indent}  ... depth limit reached; call get_code_overview(relative_path={child_rel!r}) to expand")
                continue
            if is_file:
                if emitted_files >= max_files:
                    omitted_files += 1
                    continue
                lines.append(f"{indent}[file] {child_rel}{_directory_file_suffix(child)}")
                saw_visible_entry = True
                emitted_entries += 1
                emitted_files += 1
                continue
            lines.append(f"{indent}[other] {child_rel}")
            saw_visible_entry = True
            emitted_entries += 1

    walk(full_path, depth=1, indent="")
    if not saw_visible_entry:
        lines.append("(empty directory)")
    if omitted_entries > 0:
        lines.append(f"... {omitted_entries} more entries omitted")
    if omitted_files > 0:
        lines.append(f"... {omitted_files} more files omitted")
    if omitted_dirs > 0:
        lines.append(f"... {omitted_dirs} noise directories skipped")
    lines.extend(
        [
            "",
            "Next: pick one listed source file and call get_code_overview(relative_path=<source file>) "
            "or read_def(relative_path=<file>, name_path_pattern=<symbol>). "
            "Use get_code_overview(relative_path=<listed directory>) to expand listed directories.",
        ]
    )
    return ToolResult(stdout="\n".join(lines) + "\n")


# On a large Java repository (e.g. Lucene), the first jdtls index takes about
# 20 minutes, and every semantic call hits this limit meanwhile. The default
# stays at 90s; raise SWELSP_SERENA_CALL_TIMEOUT_S for large Java repositories.
def _call_timeout_default() -> int:
    try:
        return max(1, int(os.environ.get("SWELSP_SERENA_CALL_TIMEOUT_S", "90")))
    except ValueError:
        return 90


def _run_serena(args: list[str], timeout: int | None = None) -> subprocess.CompletedProcess[str]:
    """Invoke ``serena-call`` and return its CompletedProcess.

    Default timeout bumped to 90s (was 60s) — sympy's `rubi` module and a few
    other large projects need 90-200s for pyright's first project-wide index.
    On TimeoutExpired we return a synthetic CompletedProcess with a clear
    error message instead of letting the exception propagate — letting the
    exception escape causes the MCP server's state machine to break and
    Claude Code sees "MCP error -32000: Connection closed" on every
    subsequent call (opt49 root-cause investigation, 2026-05-19; affected
    sympy-16766 plus 5–6% of V100 instances).
    """
    if timeout is None:
        timeout = _call_timeout_default()
    try:
        return subprocess.run(
            ["serena-call", *args],
            cwd=project_cwd(),
            env=runner_env(),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        msg = (
            f"Semantic backend timed out after {timeout}s while running {' '.join(args[:3])}. "
            "The language server is likely still indexing a large project. "
            "Fallback: retry after indexing finishes, or use get_code_overview/read_def on known files"
            + " for this query."
        )
        return subprocess.CompletedProcess(
            args=e.cmd or ["serena-call", *args],
            returncode=124,  # standard 'timeout' exit code
            stdout="",
            stderr=msg,
        )


def _run_serena_retry(args: list[str], timeout: int | None = None,
                      retry_timeout: int | None = None) -> subprocess.CompletedProcess[str]:
    """one quick retry after a backend timeout.

    The 2.9-5% of in-run semantic calls that died on "Semantic backend
    timed out" are almost all first-touch-of-a-cold-module
    stalls; by the time the retry lands the language server has usually
    finished that module, so a short second attempt converts most of
    them into successes instead of a degraded observation."""
    if timeout is None:
        timeout = _call_timeout_default()
    if retry_timeout is None:
        retry_timeout = min(30, timeout)
    proc = _run_serena(args, timeout=timeout)
    if proc.returncode != 0 and "timed out" in ((proc.stderr or "") + (proc.stdout or "")).lower():
        proc = _run_serena(args, timeout=retry_timeout)
    return proc


def _run_rg_bounded(rg_args: list[str], cap: int = 12, timeout: int = 3) -> list[str]:
    """Bounded ripgrep over the project for fallback verification searches.
    NB: the explicit '.' search path and closed stdin are both required —
    without a path argument rg reads stdin whenever stdin is not a TTY
    (always true inside the MCP server) and silently matches nothing."""
    if timeout is None:
        timeout = _call_timeout_default()
    try:
        proc = subprocess.run(
            ["rg", "--no-heading", "-n", "--max-columns", "160",
             "--max-columns-preview", *rg_args, "."],
            cwd=project_cwd(), capture_output=True, text=True, timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if proc.returncode not in (0, 1) or not proc.stdout:
        return []
    out: list[str] = []
    for ln in proc.stdout.splitlines():
        if ln.startswith("./"):
            ln = ln[2:]
        # accept only rg-shaped `path:linenum:text` rows — anything else is
        # noise (or, in tests, a stubbed subprocess bleeding through)
        if re.match(r"^[^:\s][^:]*:\d+:", ln):
            out.append(ln[:180])
    def rank(row: str) -> tuple:
        path, line, content = row.split(":", 2)
        parts = Path(path).parts
        text = content.lstrip()
        prose = text.startswith(("#", "//", "/*", "*", "'", '"', "it(", "describe(", "test("))
        prose = prose or bool(re.search(r"""['"][^'"]*\b\w+\s*\(""", text))
        test = any(p in {"test", "tests", "__tests__", "spec", "specs"} for p in parts)
        source = bool(parts and parts[0] in {"src", "lib", "app", "include"})
        return prose, test, not source, path, int(line)
    return sorted(out, key=rank)[:cap]


def _find_refs_text_scan_fallback(args: dict[str, Any], formatted: str) -> str:
    """language servers can silently under-report references — e.g.
    Eclipse JDTLS on a Maven project with <release> 7 (unsupported by the
    bundled JDK 21) resolves no java.* bindings, so every method with a
    JRE-typed parameter reports zero references; tsserver drops some
    import-based call chains. When the LS says 'no usage references', run
    one bounded word-boundary text scan for the symbol leaf and append the
    real occurrences so a silent recall gap cannot read as 'zero callers'."""
    if "no usage references" not in formatted:
        return formatted
    np = str(args.get("name_path", "")).strip().replace("::", "/").strip("/")
    np = re.sub(r"<[^>]*>", "", np).replace("impl ", "")
    segments = [s for s in np.split("/") if s]
    leaf = segments[-1] if segments else ""
    if not re.fullmatch(r"[A-Za-z_]\w{2,}", leaf):
        return formatted
    # Prefer the qualified textual form (Class.method) — for a generic leaf
    # like 'parse' the bare-word scan drowns the real call sites in
    # unrelated matches. Fall back to the word-bounded leaf only when the
    # qualified form finds nothing (e.g. unqualified imports/local calls).
    hits: list[str] = []
    scanned_for = leaf
    if len(segments) >= 2 and re.fullmatch(r"[A-Za-z_]\w{2,}", segments[-2]):
        qualified = f"{segments[-2]}.{leaf}"
        hits = _run_rg_bounded(["-F", qualified, "--max-count", "3"])
        scanned_for = qualified
    if not hits:
        # Call-shaped hits avoid English mentions such as "should handle errors".
        hits = _run_rg_bounded(["-e", rf"\b{re.escape(leaf)}\s*\(", "--max-count", "20"])
        scanned_for = leaf + "(...)"
    if not hits:
        hits = _run_rg_bounded(["-w", "-F", leaf, "--max-count", "20"])
        scanned_for = leaf
    if not hits:
        return formatted
    lines = [
        formatted.rstrip("\n"),
        "",
        f"However, a text scan finds {len(hits)} occurrence line(s) of '{scanned_for}' the language "
        "server did not report; these are text matches, not confirmed LSP references "
        "(list may include the definition, comments, or strings — "
        "read the surrounding code before relying on them):",
    ]
    lines.extend(f"  {h}" for h in hits)
    return "\n".join(lines) + "\n"


def _is_find_refs_symbol_lookup_fallback(text: str) -> bool:
    return (
        ("No symbol matching" in text and "found" in text)
        or ("Found multiple" in text and "symbols matching" in text)
    )


def _is_find_refs_target_not_found(text: str) -> bool:
    stripped = text.lstrip()
    return (
        ("No symbol matching" in text and "found" in text)
        or stripped.startswith("Reference lookup fallback: target not found")
        or "fallback_reason=reference_symbol_not_found" in text
    )


def _is_find_refs_v2_fallback(text: str) -> bool:
    return is_find_refs_fallback_text(text)


def _flatten_outline_names(outline: Any) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []

    def walk(kind: str, parent: str, value: Any) -> None:
        if isinstance(value, str):
            name_path = f"{parent}/{value}" if parent else value
            out.append((name_path, kind))
            return
        if isinstance(value, list):
            for item in value:
                walk(kind, parent, item)
            return
        if isinstance(value, dict):
            if isinstance(value.get("name"), str):
                name_path = f"{parent}/{value['name']}" if parent else value["name"]
                out.append((name_path, kind))
                for child_kind, children in (value.get("children") or {}).items():
                    walk(str(child_kind), name_path, children)
                return
            for key, nested in value.items():
                if isinstance(nested, dict):
                    name_path = f"{parent}/{key}" if parent else key
                    out.append((name_path, kind))
                    for nested_kind, nested_value in nested.items():
                        walk(str(nested_kind), name_path, nested_value)
                elif isinstance(nested, list):
                    walk(str(key), parent, nested)
                elif isinstance(nested, str):
                    walk(str(key), parent, nested)

    if isinstance(outline, dict):
        for top_kind, value in outline.items():
            walk(str(top_kind), "", value)
    elif isinstance(outline, list):
        for item in outline:
            walk("", "", item)

    seen: set[tuple[str, str]] = set()
    deduped: list[tuple[str, str]] = []
    for name_path, kind in out:
        key = (name_path, kind)
        if name_path and key not in seen:
            seen.add(key)
            deduped.append(key)
    return deduped


def _outline_output_is_large(text: str) -> bool:
    return (
        len(text) > _env_int("SWELSP_OUTLINE_COMPACT_MAX_CHARS", 12000)
        or text.count("\n") + 1 > _env_int("SWELSP_OUTLINE_COMPACT_MAX_LINES", 160)
    )


def _format_compact_outline_result(relative_path: str, data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    entries = _flatten_outline_names(data)
    classes = [(name_path, kind) for name_path, kind in entries if kind.lower() == "class"]
    max_symbols = _env_int("SWELSP_OUTLINE_COMPACT_MAX_SYMBOLS", 80)
    shown = classes[:max_symbols]
    lines = [
        f"Symbols in {relative_path} (compact view; original outline too large):",
    ]
    if shown:
        for name_path, _kind in shown:
            lines.append(f"Class: {name_path}")
        omitted_classes = len(classes) - len(shown)
        if omitted_classes > 0:
            lines.append(f"... {omitted_classes} more classes omitted")
    else:
        lines.append("No Class symbols found in compact view.")
    omitted_non_classes = max(0, len(entries) - len(classes))
    if omitted_non_classes:
        lines.append(f"Omitted {omitted_non_classes} non-class symbols.")
    lines.extend(
        [
            "",
            "Next: pick one listed Class and call read_def(relative_path=<file>, name_path_pattern=<Class>) "
            "to inspect its body/methods; use "
            + ""
            + "read_def(name_path_pattern=<pattern>) "
            "to narrow to a specific function before read_def.",
            "If you need callers/usages/impact for a listed symbol, call find_refs(name_path=<symbol>).",
        ]
    )
    return "\n".join(lines) + "\n"


def _maybe_compact_outline_result(relative_path: str, data: Any, formatted: str) -> str:
    if not _outline_output_is_large(formatted):
        return formatted
    compact = _format_compact_outline_result(relative_path, data)
    return compact if compact is not None else formatted


def _preprocess_read_def_pattern(pattern: str) -> tuple[str, bool, bool, bool]:
    pat = pattern.strip()
    was_glob_stripped = False
    was_keyword_stripped = False
    use_substring_matching = False

    match = _LANG_KW_PREFIX_RE.match(pat)
    if match:
        keyword = match.group(1).lower()
        if not (keyword == "impl" and "/" in pat):
            was_keyword_stripped = True
            pat = pat[match.end():].strip()
            if " " in pat:
                pat = pat.split()[0]

    if "::" in pat:
        pat = pat.replace("::", "/")

    if _GLOB_OR_REGEX_RE.search(pat):
        was_glob_stripped = True
        if "/" in pat:
            clean = re.sub(r"\.\*|\.\+|[*?]", "", pat).replace("\\", "").strip("/")
        else:
            tokens = [token.strip("/.") for token in _GLOB_SPLIT_RE.split(pat) if token.strip("/.")]
            clean = max(tokens, key=len) if tokens else ""
        if clean and len(clean) > 2:
            pat = clean
            use_substring_matching = True

    if "." in pat and "/" not in pat and not pat.startswith("."):
        pat = pat.replace(".", "/")

    return pat, was_glob_stripped, was_keyword_stripped, use_substring_matching


def _strip_symbol_generics(value: str) -> str:
    return re.sub(r"<[^<>/]*>", "", value)


def _canonical_candidate_name_path(value: str) -> str:
    out = _strip_symbol_generics(value).replace("::", "/").replace("$", "")
    if out.startswith("impl "):
        out = out[len("impl "):]
        if " for " in out and "/" in out:
            before_leaf, leaf = out.rsplit("/", 1)
            out = before_leaf.rsplit(" for ", 1)[-1] + "/" + leaf
    return re.sub(r"/+", "/", out).strip("/")


def _candidate_match_score(pattern: str, candidate: str) -> int:
    pat = _canonical_candidate_name_path(pattern)
    cand = _canonical_candidate_name_path(candidate)
    if not pat or not cand:
        return 0
    if cand == pat:
        return 100
    if cand.endswith("/" + pat):
        return 90
    if pat.endswith("/" + cand):
        return 80
    pat_parts = pat.split("/")
    cand_parts = cand.split("/")
    if len(pat_parts) >= 2 and len(cand_parts) >= 2 and pat_parts[-2:] == cand_parts[-2:]:
        return 70
    if len(pat_parts) == 2 and pat_parts[0] == "class" and pat_parts[1] == cand_parts[-1]:
        return 65
    if pat_parts[-1] == cand_parts[-1] and len(pat_parts[-1]) > 2:
        return 40
    return 0


def _read_def_outline_candidates(relative_path: str) -> list[tuple[str, str]]:
    proc = _run_serena(
        ["get_symbols_overview", "--relative_path", relative_path, "--depth", "2"],
        timeout=60,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return []
    try:
        outline = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return []
    return _flatten_outline_names(outline)


def _candidate_fallback_patterns(pattern: str, relative_path: str | None) -> list[str]:
    if not relative_path:
        return []
    if relative_path.endswith(".go") and "/" in pattern:
        return []
    ranked: list[tuple[int, str]] = []
    for name_path, _kind in _read_def_outline_candidates(relative_path):
        score = _candidate_match_score(pattern, name_path)
        if score > 0:
            ranked.append((score, name_path))
    ranked.sort(key=lambda item: (-item[0], len(item[1]), item[1]))
    out: list[str] = []
    seen: set[str] = set()
    for _score, name_path in ranked[:5]:
        if name_path not in seen:
            seen.add(name_path)
            out.append(name_path)
    return out


def _read_def_text_fallback_patterns(raw_pattern: str, normalized_pattern: str) -> list[str]:
    values: list[str] = []
    for item in (normalized_pattern, raw_pattern):
        item = item.strip()
        if item and item not in values:
            values.append(item)
        canonical = _canonical_candidate_name_path(item)
        if canonical and canonical not in values:
            values.append(canonical)
        leaf = canonical.rsplit("/", 1)[-1] if canonical else item.rsplit("/", 1)[-1]
        if leaf and leaf not in values:
            values.append(leaf)
        if "|" in item:
            for part in item.split("|"):
                part = part.strip()
                if part and part not in values:
                    values.append(part)
    return [value for value in values if value and value != "*" and len(value) > 1]




def _read_symbol_empty_message(
    pattern: str,
    relative_path: str | None,
    *,
    was_glob_stripped: bool = False,
    was_keyword_stripped: bool = False,
) -> str:
    if not relative_path:
        return format_read_def_empty_result(
            pattern,
            relative_path,
            was_glob_stripped=was_glob_stripped,
            was_keyword_stripped=was_keyword_stripped,
        )

    proc = _run_serena(
        ["get_symbols_overview", "--relative_path", relative_path, "--depth", "2"],
        timeout=60,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return format_read_def_empty_result(
            pattern,
            relative_path,
            None,
            was_glob_stripped=was_glob_stripped,
            was_keyword_stripped=was_keyword_stripped,
        )
    try:
        outline = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return format_read_def_empty_result(
            pattern,
            relative_path,
            None,
            was_glob_stripped=was_glob_stripped,
            was_keyword_stripped=was_keyword_stripped,
        )
    candidates = _flatten_outline_names(outline)
    return format_read_def_empty_result(
        pattern,
        relative_path,
        candidates,
        was_glob_stripped=was_glob_stripped,
        was_keyword_stripped=was_keyword_stripped,
    )


def _language_leaf_fallback(pattern: str, relative_path: str | None) -> str | None:
    """Return a symbol leaf for language-specific path formats Serena misses.

    Rust-analyzer returns impl-block method paths like
    "impl Trait for Type/method", while agents sometimes reconstruct them from
    overview labels. If the exact path misses, the method leaf is the useful
    fallback Serena can search.
    """
    if not relative_path or "/" not in pattern:
        return None
    leaf = pattern.rsplit("/", 1)[-1]
    if not leaf:
        return None
    if relative_path.endswith(".rs") and pattern.startswith("impl ") and leaf != "impl":
        return leaf
    return None


def _structural_outline_fallback_json(relative_path: str) -> str | None:
    try:
        file_path, _ = _resolve_project_file(relative_path)
    except Exception:
        return None
    return structural_outline_json(relative_path, file_path)


def _outline_has_callable(data: Any) -> bool:
    if isinstance(data, dict):
        if any(kind in data for kind in ("Method", "Function", "AsyncMethod", "AsyncFunction")):
            return True
        return any(_outline_has_callable(value) for value in data.values())
    if isinstance(data, list):
        return any(_outline_has_callable(item) for item in data)
    return False


def _outline_is_shallow(data: Any) -> bool:
    """True when the LSP outline has no callable children at any depth."""
    if not isinstance(data, dict) or not data:
        return False
    return not _outline_has_callable(data)


def _source_looks_like_it_has_definitions(relative_path: str) -> bool:
    try:
        file_path, _ = _resolve_project_file(relative_path)
        if structural_symbols_for_file(relative_path, file_path):
            return True
        text = file_path.read_text(errors="replace")
    except Exception:
        return False
    patterns = (
        r"^\s*class\s+\w+",
        r"^\s*(async\s+)?def\s+\w+",
        r"^\s*function\s+\w+",
        r"^\s*func\s+\w+",
        r"^\s*(public|private|protected)\s+.*\w+\s*\(",
    )
    return any(re.search(pattern, text, flags=re.MULTILINE) for pattern in patterns)


def _shape_outline_empty_result(relative_path: str, stdout: str) -> str:
    try:
        data = json.loads(stdout) if stdout.strip() else None
    except json.JSONDecodeError:
        data = None
    if data in ({}, []) or _outline_is_shallow(data):
        fallback = _structural_outline_fallback_json(relative_path)
        if fallback:
            try:
                fallback_data = json.loads(fallback) if fallback.strip() else None
            except json.JSONDecodeError:
                fallback_data = None
            # with tree-sitter walkers now covering most languages,
            # the AST fallback could REPLACE a valid but callable-less LS
            # outline (e.g. a rust structs/enums-only file) with a poorer
            # view. Only take over a merely-shallow outline when the AST
            # actually recovered a callable; an empty LS outline still
            # accepts any fallback.
            fallback_improves = data in ({}, []) or (
                isinstance(fallback_data, dict) and _outline_has_callable(fallback_data)
            )
            if fallback_improves:
                formatted = format_outline_result(
                    relative_path,
                    fallback,
                    source_has_definitions=True,
                )
                shaped = _maybe_compact_outline_result(relative_path, fallback_data, formatted)
                return shaped + "Note: AST-based overview fallback was used because the language server returned no usable symbols.\n"
    formatted = format_outline_result(
        relative_path,
        stdout,
        source_has_definitions=_source_looks_like_it_has_definitions(relative_path),
    )
    return _maybe_compact_outline_result(relative_path, data, formatted)


def _overlaps(symbol_start_0: int, symbol_end_0: int, start_line: int, end_line: int) -> bool:
    wanted_start_0 = start_line - 1
    wanted_end_0 = end_line - 1
    return symbol_start_0 <= wanted_end_0 and symbol_end_0 >= wanted_start_0


def _normalize_name_path(name_path: str) -> str:
    """Translate common qualified forms to Serena's ``Class/method`` form.
    Ruby/C++-style ``A::B`` and Ruby ``Class#method`` become ``A/B``.
    Dotted ``Class.method`` forms also become slash paths, including mixed
    ``A::B.method`` queries.
    Originally added on the find_symbol_definition path (opt30); opt48 extends
    the same normalization to read_symbol_definition and find_symbol_references — the
    agent's natural ``Class.method`` syntax now works on all three.
    """
    if not isinstance(name_path, str):
        return name_path
    normalized = name_path.replace("::", "/").replace("#", "/")
    if "." in normalized and not normalized.startswith("."):
        normalized = normalized.replace(".", "/")
    leading_match = re.match(r"^/+", normalized)
    leading = leading_match.group(0) if leading_match else ""
    rest = normalized[len(leading):]
    return leading + re.sub(r"/+", "/", rest).rstrip("/")


def _find_refs_name_path_candidates(name_path: str) -> list[str]:
    normalized = _normalize_name_path(name_path)
    candidates = [normalized] if normalized else []
    if not any(separator in str(name_path) for separator in ("::", "#", ".")):
        return candidates
    parts = [part for part in normalized.split("/") if part]
    for width in range(len(parts) - 1, 1, -1):
        candidate = "/".join(parts[-width:])
        if candidate not in candidates:
            candidates.append(candidate)
    return candidates


def _retry_find_refs_ruby_suffix(args: dict[str, Any]) -> subprocess.CompletedProcess[str] | None:
    candidates = _find_refs_name_path_candidates(str(args.get("name_path") or ""))
    if len(candidates) <= 1:
        return None
    keyword_filter = args.get("keyword_filter")
    for candidate in candidates[1:]:
        cmd_args = ["find_referencing_symbols", "--name_path", candidate]
        if keyword_filter:
            cmd_args += ["--keyword_filter", str(keyword_filter)]
        timeout = _env_int("SWELSP_FIND_REFS_SUFFIX_RETRY_TIMEOUT", 90, minimum=1)
        proc = _run_serena(cmd_args, timeout=timeout)
        fallback_source = proc.stderr or proc.stdout
        if proc.returncode == 0 and not _is_find_refs_target_not_found(fallback_source):
            return proc
    return None


def _read_symbol_raw(relative_path: str, name_path: str) -> str:
    """Return the raw source body of a named symbol — same lines that
    symbols_in_range inlines. Byte-equivalent to the hook's inline body, by
    construction: both paths resolve the file, query find_symbol, take
    body_location, and slice the file at those line numbers.
    """
    name_path = _normalize_name_path(name_path)
    file_path, rel = _resolve_project_file(relative_path)
    proc = _run_serena(
        ["find_symbol", "--name_path_pattern", name_path, "--relative_path", rel],
        timeout=60,
    )
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        detail = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"find_symbol failed for {name_path}: {detail}")
    try:
        found = json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"find_symbol returned non-JSON: {e}")

    target: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] = []
    for obj in _collect_json_objects(found):
        if obj.get("name_path") == name_path:
            target = obj
            break
        if isinstance(obj.get("name_path"), str):
            candidates.append(obj)
    # Fallback: leaf match. Some serena outputs key the symbol under just its
    # leaf name even when the request used the full Class/leaf path.
    if target is None and candidates:
        leaf = name_path.rsplit("/", 1)[-1]
        for obj in candidates:
            if obj.get("name_path", "").rsplit("/", 1)[-1] == leaf:
                target = obj
                break
    if target is None:
        # opt48: include a "did you mean" hint listing the symbol names
        # Serena did return for this file (if any). When Serena returned
        # nothing, point the agent at outline_file instead of leaving them
        # to guess again. Pre-opt48 V40 case study: astropy-13398 burned 4
        # read_symbol calls in a row on hallucinated transform names before
        # falling back to outline_file. With this hint, recovery is 1 turn.
        cand_names = []
        seen = set()
        for obj in candidates:
            np = obj.get("name_path")
            if isinstance(np, str) and np and np not in seen:
                seen.add(np)
                cand_names.append(np)
        if cand_names:
            sample = cand_names[:8]
            more = f" (+{len(cand_names) - len(sample)} more)" if len(cand_names) > len(sample) else ""
            hint = (
                f". Did you mean one of: {', '.join(sample)}{more}? "
                f"Call get_code_overview on this file for the full symbol list."
            )
        else:
            hint = (
                f". This file has no symbol named {name_path!r}. "
                f"Call get_code_overview(relative_path={rel!r}) to see what's defined."
            )
        raise RuntimeError(f"name_path {name_path!r} not found in {rel}{hint}")

    rng = _symbol_range(target)
    if rng is None:
        raise RuntimeError(f"no body_location for {name_path!r}")
    s0, e0 = rng
    lines = file_path.read_text(errors="replace").splitlines()
    if s0 < 0 or e0 >= len(lines):
        raise RuntimeError(f"body_location {s0}-{e0} out of file range for {rel}")
    # Format with line numbers matching Claude Code's Read tool exactly:
    # "<line_no>\t<content>\n" per line. Right-aligned to the max line number
    # in the symbol body. Preserves original indentation. Agent can use these
    # line numbers with sed -n / Read / Edit downstream.
    body = lines[s0 : e0 + 1]
    max_line = s0 + len(body)
    pad = len(str(max_line))
    numbered = [f"{str(s0 + 1 + i).rjust(pad)}\t{ln}" for i, ln in enumerate(body)]
    return "\n".join(numbered)


def symbols_in_range(relative_path: str, start_line: int, end_line: int) -> dict[str, Any]:
    start_line = int(start_line)
    end_line = int(end_line)
    if start_line < 1 or end_line < start_line:
        raise ValueError(f"invalid range: {start_line}-{end_line}")

    file_path, rel = _resolve_project_file(relative_path)
    lines = file_path.read_text(errors="replace").splitlines()

    outline_proc = _run_serena(
        ["get_symbols_overview", "--relative_path", rel, "--depth", "16"],
        timeout=60,
    )
    if outline_proc.returncode != 0:
        detail = (outline_proc.stderr or outline_proc.stdout or "").strip()
        raise RuntimeError(f"outline_file failed for {rel}: {detail}")
    outline_text = (outline_proc.stdout or "").strip()
    try:
        outline_json = json.loads(outline_text) if outline_text else {}
    except json.JSONDecodeError:
        outline_json = {}

    selected: list[dict[str, Any]] = []
    for name_path, outline_kind in _flatten_outline_names(outline_json):
        if outline_kind in {"File", "Module"}:
            continue
        find_proc = _run_serena(
            [
                "find_symbol",
                "--name_path_pattern",
                name_path,
                "--relative_path",
                rel,
            ],
            timeout=60,
        )
        if find_proc.returncode != 0 or not (find_proc.stdout or "").strip():
            continue
        try:
            found_json = json.loads(find_proc.stdout)
        except json.JSONDecodeError:
            continue
        for obj in _collect_json_objects(found_json):
            found_name = obj.get("name_path") or obj.get("name") or name_path
            if not isinstance(found_name, str) or not found_name:
                continue
            found_kind = str(obj.get("kind") or outline_kind or "")
            if found_kind in {"File", "Module"}:
                continue
            rng = _symbol_range(obj)
            if rng is None:
                continue
            sym_start_0, sym_end_0 = rng
            if not _overlaps(sym_start_0, sym_end_0, start_line, end_line):
                continue
            # Match Claude Code's Read tool format: "<line_no>\t<content>\n"
            # per line. Byte-equivalent to what _read_symbol_raw returns for
            # the same name_path. Agent gets real line anchors for downstream
            # sed/Edit usage.
            sym_lines = lines[sym_start_0: sym_end_0 + 1]
            pad = len(str(sym_end_0 + 1))
            source = "\n".join(
                f"{str(sym_start_0 + 1 + i).rjust(pad)}\t{ln}"
                for i, ln in enumerate(sym_lines)
            )
            entry = {
                "name_path": found_name,
                "kind": found_kind,
                "start_line": sym_start_0 + 1,
                "end_line": sym_end_0 + 1,
                "source": source,
            }
            # carry the language server's own signature (LSP
            # DocumentSymbol.detail) when the bridge provided it.
            detail = obj.get("detail")
            if isinstance(detail, str) and detail.strip():
                entry["detail"] = detail.strip()
            selected.append(entry)

    selected.sort(key=lambda s: (
        s["start_line"],
        s["end_line"] - s["start_line"],
        s["name_path"],
    ))
    deduped: list[dict[str, Any]] = []
    seen_symbols: set[tuple[str, str, int, int]] = set()
    for symbol in selected:
        key = (
            symbol["name_path"],
            symbol["kind"],
            symbol["start_line"],
            symbol["end_line"],
        )
        if key in seen_symbols:
            continue
        seen_symbols.add(key)
        deduped.append(symbol)

    return {
        "relative_path": rel,
        "start_line": start_line,
        "end_line": end_line,
        "outline": outline_text,
        "symbols": deduped,
    }


def outline_file_enriched(relative_path: str) -> str:
    """Outline + inline bodies for short symbols.

    Format mirrors a directory tree. For each Class/Function/Method:
      - Symbols whose body is ≤ SWELSP_OUTLINE_INLINE_THRESHOLD lines
        (default 30) get their cat-n-style body inlined directly under
        the tree entry. The body lines match Claude Code's `Read` output
        format ("<line_no>\\t<content>") so downstream sed/Edit anchors
        work without translation.
      - Symbols above the threshold show only the line range and a
        suggestion to fetch the body with paged Read(file, offset, limit).
      - When a parent (e.g. Class) has children inside the window, the
        parent's body is NOT inlined — the union would just be the
        children's bodies again.

    Total inline budget is SWELSP_OUTLINE_INLINE_BUDGET chars (default
    12_000) — past that, remaining short symbols downgrade to a range
    pointer. Keeps the response bounded for huge files.

    Designed to address the "outline-then-paged-Read" micro-turn pattern
    observed on cat-opt v40: one outline_file call now gives the agent
    the body of most short methods in a single turn.
    """
    threshold = int(os.environ.get("SWELSP_OUTLINE_INLINE_THRESHOLD", "30"))
    budget = int(os.environ.get("SWELSP_OUTLINE_INLINE_BUDGET", "12000"))

    file_path, rel = _resolve_project_file(relative_path)
    file_lines = file_path.read_text(errors="replace").splitlines()
    n_lines = len(file_lines)

    payload = symbols_in_range(rel, 1, max(n_lines, 1))
    symbols: list[dict[str, Any]] = payload.get("symbols") or []

    structural = {"Class", "Function", "Method", "AsyncFunction", "AsyncMethod"}
    rows: list[dict[str, Any]] = []
    for s in symbols:
        kind = str(s.get("kind") or "")
        if kind not in structural:
            continue
        np = str(s.get("name_path") or "")
        if not np:
            continue
        rows.append({
            "name_path": np,
            "kind": kind,
            "start_line": int(s.get("start_line") or 0),
            "end_line": int(s.get("end_line") or s.get("start_line") or 0),
            "source": str(s.get("source") or ""),
            "depth": max(0, np.count("/")),
            "leaf": np.rsplit("/", 1)[-1],
            "parent": np.rsplit("/", 1)[0] if "/" in np else "",
        })
    rows.sort(key=lambda r: (r["start_line"], r["end_line"] - r["start_line"]))

    if not rows:
        return f"{rel} ({n_lines} lines): (no Class/Function/Method symbols found — module-level code)"

    name_to_idx = {r["name_path"]: i for i, r in enumerate(rows)}
    has_overlapping_child = {
        r["name_path"]: any(
            o["name_path"].startswith(r["name_path"] + "/")
            for o in rows if o is not r
        )
        for r in rows
    }

    def is_last_sibling(idx: int) -> bool:
        r = rows[idx]
        for j in range(idx + 1, len(rows)):
            if rows[j]["depth"] < r["depth"]:
                return True
            if rows[j]["depth"] == r["depth"] and rows[j]["parent"] == r["parent"]:
                return False
        return True

    def prefix_for(idx: int) -> str:
        r = rows[idx]
        if r["depth"] == 0:
            return ""
        segs = r["name_path"].split("/")
        out = ""
        for k in range(r["depth"] - 1):
            anc_name = "/".join(segs[: k + 1])
            anc_idx = name_to_idx.get(anc_name)
            anc_last = True if anc_idx is None else is_last_sibling(anc_idx)
            out += "    " if anc_last else "│   "
        out += "└── " if is_last_sibling(idx) else "├── "
        return out

    inline_indent = "      "
    remaining_budget = budget
    out_lines: list[str] = [f"{rel} ({n_lines} lines)"]
    for i, r in enumerate(rows):
        span = r["end_line"] - r["start_line"] + 1
        head = f"{prefix_for(i)}{r['kind']} {r['leaf']}  L{r['start_line']}-{r['end_line']} ({span} lines)"
        # Parents with overlapping children: never inline parent body — it
        # would duplicate the children. Same rule as the read-swelsp hook.
        inline_eligible = (
            r["source"]
            and span <= threshold
            and not has_overlapping_child.get(r["name_path"], False)
        )
        if not inline_eligible:
            if span > threshold:
                head += f"  [body large; Read(file, offset={r['start_line']}, limit={span})]"
            out_lines.append(head)
            continue
        body_text = r["source"].rstrip("\n")
        body_indented = "\n".join(f"{inline_indent}{ln}" for ln in body_text.split("\n"))
        body_chars = len(body_indented) + 1
        if body_chars > remaining_budget:
            head += f"  [inline budget exhausted; Read(file, offset={r['start_line']}, limit={span})]"
            out_lines.append(head)
            continue
        remaining_budget -= body_chars
        out_lines.append(head)
        out_lines.append(body_indented)
    return "\n".join(out_lines)


def _iter5_file_read(args: dict[str, Any]) -> ToolResult | None:
    iter5_active = (
        os.environ.get("SWELSP_VARIANT", "").startswith("iter5")
        or os.environ.get("SWELSP_VARIANT", "").startswith("iter6")
    )
    if not iter5_active or args.get("name_path"):
        return None
    rel = args.get("relative_path", "")
    if not rel:
        return None
    import shlex as _shlex
    outline_cmd = f"serena-call get_symbols_overview --relative_path {_shlex.quote(str(rel))}"
    cat_cmd = f"sed -n '1,800p' {_shlex.quote(str(rel))}"
    cmd_str = (
        f"echo '--- file outline ---' && {outline_cmd} ; "
        f"echo '--- file content (first 800 lines) ---' && {cat_cmd}"
    )
    try:
        r = subprocess.run(
            cmd_str,
            shell=True,
            cwd=project_cwd(),
            env=runner_env(),
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        return ToolResult(stderr=f"swelsp: timeout on iter5 file-read {rel}", returncode=124)
    # F2: same stderr gating as the general dispatch path below.
    return ToolResult(
        stdout=_sanitize_tool_output(r.stdout),
        stderr=_sanitize_tool_output(r.stderr) if r.returncode != 0 else "",
        returncode=r.returncode,
    )


def build_command(tool_name: str, args: dict[str, Any]) -> str:
    tool_name, args = _canonical_tool_name_and_args(tool_name, args)
    args = normalize_args(tool_name, args)
    if tool_name in NAV_REASONING_NAMES:
        cmd_str = _build_serena_command(tool_name, args)
    else:
        raise ValueError(f"unknown tool {tool_name!r}")
    return cmd_str


# Structural kinds shown by the default GCO tree view. Everything else
# (Property/Constant/Variable/Field and the extractor's <unknown> leftovers
# from closure-heavy files) is noise at overview level — that flat
# "Constant: node, node, node, ..." pile on files like babel-parser's
# expression.js was the bug that motivated this view.
_OUTLINE_TREE_KINDS = {
    "Class", "Interface", "Enum", "Struct", "Record", "Trait", "Object",
    "Function", "Method", "Constructor", "AsyncFunction", "AsyncMethod",
}


def _outline_tree_symbols_fast(rel: str, timeout: int = 90) -> list[dict[str, Any]] | None:
    """Collect {name_path, kind, start_line, end_line} for a file via one GSO
    plus one deep find_symbol per top-level symbol. Returns None on any
    failure so the caller can fall back to symbols_in_range."""
    outline_proc = _run_serena(
        ["get_symbols_overview", "--relative_path", rel, "--depth", "16"],
        timeout=timeout,
    )
    if outline_proc.returncode != 0:
        return None
    try:
        outline_json = json.loads((outline_proc.stdout or "").strip() or "{}")
    except json.JSONDecodeError:
        return None
    top_level: list[str] = []
    seen_top: set[str] = set()
    for name_path, kind in _flatten_outline_names(outline_json):
        if kind in {"File", "Module"}:
            continue
        top = name_path.split("/", 1)[0]
        if top and top not in seen_top:
            seen_top.add(top)
            top_level.append(top)
    if not top_level:
        return None
    out: list[dict[str, Any]] = []
    for top in top_level:
        find_proc = _run_serena(
            ["find_symbol", "--name_path_pattern", top,
             "--relative_path", rel, "--depth", "16"],
            timeout=timeout,
        )
        if find_proc.returncode != 0 or not (find_proc.stdout or "").strip():
            return None
        try:
            found_json = json.loads(find_proc.stdout)
        except json.JSONDecodeError:
            return None

        # Deep find_symbol nests children as {"<Kind>": [ {name,
        # body_location, children: {...}}, ... ]} — the kind lives on the
        # GROUP KEY, not on the child object. Walk the tree carrying the
        # inherited kind and building slash name_paths.
        def _walk(obj: dict[str, Any], kind: str, parent_path: str) -> None:
            name = obj.get("name_path") or obj.get("name")
            if not isinstance(name, str) or not name:
                return
            np = f"{parent_path}/{name}" if parent_path and "/" not in name else name
            k = str(obj.get("kind") or kind or "")
            rng = _symbol_range(obj)
            if rng is not None and k not in {"File", "Module"}:
                entry = {
                    "name_path": np,
                    "kind": k,
                    "start_line": rng[0] + 1,
                    "end_line": rng[1] + 1,
                }
                # LSP DocumentSymbol.detail signature passthrough.
                detail = obj.get("detail")
                if isinstance(detail, str) and detail.strip():
                    entry["detail"] = detail.strip()
                out.append(entry)
            children = obj.get("children")
            if isinstance(children, dict):
                for child_kind, child_list in children.items():
                    if not isinstance(child_list, list):
                        continue
                    for child in child_list:
                        if isinstance(child, dict):
                            _walk(child, str(child_kind), np)

        roots = found_json if isinstance(found_json, list) else [found_json]
        for root in roots:
            if isinstance(root, dict):
                _walk(root, "", "")
    if not out:
        return None
    deduped: list[dict[str, Any]] = []
    seen: set[tuple[str, str, int, int]] = set()
    for s in out:
        key = (s["name_path"], s["kind"], s["start_line"], s["end_line"])
        if key not in seen:
            seen.add(key)
            deduped.append(s)
    return deduped


_CLASS_OUTLINE_KINDS = {"Class", "Struct"}


def _class_outline_rows(rel: str, sl: int, el: int) -> tuple[list[dict[str, Any]], int] | None:
    """Structural members of the class/struct spanning [sl, el] in `rel`, plus
    the count of non-structural symbols dropped — for read_def's large-class
    outline degradation.

    Reuses the same bridge path overview uses, so it behaves
    identically on the host and inside a docker container. Returns None when
    the language server cannot outline the file or the class has no members
    — the caller then keeps the full body rather than losing information.
    """
    try:
        rows = _outline_tree_symbols_fast(
            rel, timeout=int(os.environ.get("SWELSP_READ_DEF_CLASS_OUTLINE_TIMEOUT", "60")))
    except Exception:
        return None
    if not rows:
        return None
    members = []
    non_structural = 0
    for r in rows:
        if not isinstance(r.get("start_line"), int):
            continue
        if not (sl <= r["start_line"] <= el):
            continue
        if r["start_line"] == sl and r.get("end_line") == el:
            continue  # the class itself
        # Same filter GCO applies: locals/properties/constants would bury the
        # member list (laravel's ValidationValidatorTest outlines 1231 rows /
        # 132K chars unfiltered — bigger than the context it was meant to save).
        if str(r.get("kind") or "") not in _OUTLINE_TREE_KINDS:
            non_structural += 1
            continue
        members.append(r)
    if not members:
        return None
    members.sort(key=lambda r: (r["start_line"], str(r.get("name_path") or "")))
    return members, non_structural


def outline_file_tree(relative_path: str) -> str | None:
    """Default GCO rendering: tree of Class/Method/Function with line ranges.

    Reuses symbols_in_range (same precise line anchors as the enriched view
    and the edit hook) but inlines NO bodies. Non-structural symbols are
    dropped and reported as a single omitted-count line. Returns None when
    the file has no structural symbols — caller falls back to the legacy
    serena-outline / AST-fallback chain, which handles module-level files.
    """
    max_symbols = int(os.environ.get("SWELSP_OUTLINE_TREE_MAX_SYMBOLS", "200"))
    file_path, rel = _resolve_project_file(relative_path)
    raw_lines = file_path.read_text(errors="replace").splitlines()
    n_lines = len(raw_lines)

    # Fast path: one GSO for top-level names, then ONE deep find_symbol per
    # top-level symbol (children ride along with their own ranges in the
    # nested JSON). On closure-heavy files this is ~2 bridge calls instead
    # of the N+1 per-leaf loop symbols_in_range does (measured 14s -> <1s
    # warm on babel-parser expression.ts, 130+ symbols).
    symbols = _outline_tree_symbols_fast(rel)
    if symbols is None:
        payload = symbols_in_range(rel, 1, max(n_lines, 1))
        symbols = payload.get("symbols") or []

    rows: list[dict[str, Any]] = []
    omitted_other = 0
    for s in symbols:
        kind = str(s.get("kind") or "")
        np = str(s.get("name_path") or "")
        if not np:
            continue
        if kind not in _OUTLINE_TREE_KINDS:
            omitted_other += 1
            continue
        rows.append({
            "name_path": np,
            "kind": kind,
            "start_line": int(s.get("start_line") or 0),
            "end_line": int(s.get("end_line") or s.get("start_line") or 0),
            "depth": max(0, np.count("/")),
            "leaf": np.rsplit("/", 1)[-1],
            "parent": np.rsplit("/", 1)[0] if "/" in np else "",
            "detail": s.get("detail") or "",
        })
    if not rows:
        return None
    rows.sort(key=lambda r: (r["start_line"], r["end_line"] - r["start_line"]))

    name_to_idx = {r["name_path"]: i for i, r in enumerate(rows)}

    def is_last_sibling(idx: int) -> bool:
        r = rows[idx]
        for j in range(idx + 1, len(rows)):
            if rows[j]["depth"] < r["depth"]:
                return True
            if rows[j]["depth"] == r["depth"] and rows[j]["parent"] == r["parent"]:
                return False
        return True

    def prefix_for(idx: int) -> str:
        r = rows[idx]
        if r["depth"] == 0:
            return ""
        segs = r["name_path"].split("/")
        out = ""
        for k in range(r["depth"] - 1):
            anc_name = "/".join(segs[: k + 1])
            anc_idx = name_to_idx.get(anc_name)
            anc_last = True if anc_idx is None else is_last_sibling(anc_idx)
            out += "    " if anc_last else "│   "
        out += "└── " if is_last_sibling(idx) else "├── "
        return out

    out_lines = [f"Symbols in {rel} ({n_lines} lines):"]
    shown = rows[:max_symbols]
    for i, r in enumerate(shown):
        span = r["end_line"] - r["start_line"] + 1
        out_lines.append(
            f"{prefix_for(i)}{r['kind']} {r['leaf']}  L{r['start_line']}-{r['end_line']} ({span} lines)"
        )
    if len(rows) > max_symbols:
        out_lines.append(f"... {len(rows) - max_symbols} more symbols omitted")
    if omitted_other:
        out_lines.append(
            f"({omitted_other} non-structural symbols omitted: variables/constants/properties)"
        )
    out_lines.append("")
    out_lines.append(
        "Next: call read_def(relative_path=%s, name_path_pattern=<symbol>) for the symbol body."
        % rel
    )
    out_lines.append(
        "If you need callers/usages/impact for a listed symbol, call find_refs(name_path=<symbol>)."
    )
    return "\n".join(out_lines) + "\n"


_CANONICAL_TO_BACKEND_TOOL = {
    "get_code_overview": "outline_file",
    "read_def": "read_symbol",
    "find_refs": "find_symbol_references",
    "trace_analysis": "trace_analysis",
}

_TOOL_NAME_ALIAS = {
    alias: _CANONICAL_TO_BACKEND_TOOL.get(canonical, canonical)
    for alias, canonical in _manifest_alias_map().items()
}


def _canonical_tool_name_and_args(tool_name: str, args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    args = dict(args)
    canonical = resolve_tool_name(tool_name)
    if canonical == "trace_callers":
        args.setdefault("direction", "incoming")
    elif canonical == "trace_callees":
        args.setdefault("direction", "outgoing")
    return _CANONICAL_TO_BACKEND_TOOL.get(canonical, canonical), args


_BATCH_KEY_FOR_TOOL = {
    "read_symbol": "name_path_pattern",
    "find_symbol_references": "name_path",
}
_BATCH_MAX_TARGETS = int(os.environ.get("SWELSP_BATCH_MAX_TARGETS", "8"))


def _batch_targets_from_value(value: Any, *, split_pipe: bool) -> list[str] | None:
    """Return >1 batch targets, or None for the single-query path."""
    if isinstance(value, (list, tuple)):
        parts = [str(v).strip() for v in value if str(v).strip()]
        if len(parts) == 1:
            return None  # single-element list == plain string query
        return parts if parts else None
    if split_pipe and isinstance(value, str) and "|" in value:
        parts = [p.strip() for p in value.split("|") if p.strip()]
        if len(parts) > 1:
            return parts
    return None


def _dispatch_batch(tool_name: str, args: dict[str, Any]) -> ToolResult | None:
    """Batch fan-out for read_def / find_refs.

    Approved truncation interplay rules:
    - names-only threshold judged PER SECTION, never on the merged total;
    - one inlined body per section (deep reads are follow-up single calls);
    - show_all is ignored for batched calls.
    """
    if args.get("_batch_member"):
        return None
    key = _BATCH_KEY_FOR_TOOL.get(tool_name)
    if key is None:
        return None
    # Pipe strings batch for ALL fan-out tools —
    # DeepSeek function calling never emits array arguments (anyOf ignored),
    # so 'A|B' is the model-agnostic batch syntax.
    targets = _batch_targets_from_value(args.get(key), split_pipe=True)
    if not targets:
        # normalize single-element list to its string
        v = args.get(key)
        if isinstance(v, (list, tuple)) and len([x for x in v if str(x).strip()]) == 1:
            args[key] = str([x for x in v if str(x).strip()][0])
        return None
    dropped = ""
    if len(targets) > _BATCH_MAX_TARGETS:
        dropped = (f"\n(batch capped at {_BATCH_MAX_TARGETS} targets; "
                   f"{len(targets) - _BATCH_MAX_TARGETS} dropped — issue another call for them)")
        targets = targets[:_BATCH_MAX_TARGETS]
    sections: list[str] = []
    any_ok = False
    show_all_note = ""
    if str(args.get("show_all", "")).strip().lower() in ("1", "true", "yes", "on"):
        show_all_note = "(show_all is ignored for batched calls — call singly for full depth)\n"
    public_name = {"read_symbol": "read_def",
                   "find_symbol_references": "find_refs"}[tool_name]
    total_budget = int(os.environ.get("SWELSP_READ_DEF_INLINE_TOTAL_BUDGET", "16000"))
    per_section_budget = max(2000, total_budget // len(targets))
    for target in targets:
        sub_args = {k: v for k, v in args.items() if k != "show_all"}
        sub_args[key] = target
        sub_args["_batch_member"] = True
        sub_args["_batch_body_budget"] = per_section_budget
        result = run_tool(public_name, sub_args)
        any_ok = any_ok or result.returncode == 0
        text = (result.stdout or "").strip() or (result.stderr or "").strip() or "(no output)"
        sections.append(f"=== {target} ===\n{text}")
    joined = show_all_note + "\n\n".join(sections) + dropped
    return ToolResult(stdout=joined + "\n", returncode=0 if any_ok else 1)


def run_tool(tool_name: str, args: dict[str, Any]) -> ToolResult:
    requested_name = strip_tool_prefix(tool_name)
    if requested_name in REJECTED_PUBLIC_TOOL_NAMES:
        return ToolResult(
            stderr=(
                f"swelsp: unknown tool {requested_name!r}; "
                "use 'read_def' or 'find_refs' instead"
            ),
            returncode=2,
        )
    requested_canonical = resolve_tool_name(tool_name)
    tool_name, args = _canonical_tool_name_and_args(tool_name, args)
    args = normalize_args(tool_name, args)

    # read_def / find_refs lists fan out into per-target
    # sub-queries whose outputs are joined as sections. A read_def pattern
    # STRING containing '|' is treated as a batch too — the old
    # preprocessor silently kept only the longest token of such input.
    batch_result = _dispatch_batch(tool_name, args)
    if batch_result is not None:
        return batch_result

    # cat-opt revision A: when SWELSP_OUTLINE_INLINE=1, outline_file returns
    # a tree with inline bodies for short symbols (default ≤30 lines, total
    # budget 12K chars). Closes the micro-turn pattern where the agent had
    # to issue a paged Read for every symbol in the outline.
    if tool_name == "outline_file" and os.environ.get("SWELSP_OUTLINE_INLINE", "").strip() in ("1", "true", "on", "yes"):
        rel = args.get("relative_path")
        if not isinstance(rel, str) or not rel:
            return ToolResult(stderr="get_code_overview: missing relative_path", returncode=2)
        directory_result = _outline_directory_fallback(rel)
        if directory_result is not None:
            return directory_result
        path_error = _path_validation_error(rel, expect_file=True)
        if path_error:
            return ToolResult(stderr=f"get_code_overview: {path_error}", returncode=2)
        try:
            text = outline_file_enriched(rel)
        except Exception as e:
            return ToolResult(
                stderr=f"swelsp: outline_file_enriched failed: {_sanitize_tool_output(str(e))}",
                returncode=1,
            )
        return ToolResult(stdout=text + ("\n" if not text.endswith("\n") else ""))

    if tool_name == "symbols_in_range":
        try:
            result = symbols_in_range(
                str(args["relative_path"]),
                int(args["start_line"]),
                int(args["end_line"]),
            )
        except KeyError as e:
            return ToolResult(stderr=f"swelsp: missing required arg {e} for {tool_name}", returncode=2)
        except Exception as e:
            return ToolResult(
                stderr=f"swelsp: symbols_in_range failed: {_sanitize_tool_output(str(e))}",
                returncode=1,
            )
        return ToolResult(stdout=json.dumps(result, ensure_ascii=False) + "\n")

    if tool_name == "read_symbol" and requested_canonical == "read_def":
        raw_pat = str(args.get("name_path_pattern", "")).strip()
        if not raw_pat:
            return ToolResult(stderr="read_def: missing name_path_pattern", returncode=2)
        pat, was_glob_stripped, was_keyword_stripped, use_substring_matching = _preprocess_read_def_pattern(raw_pat)
        if args.get("relative_path"):
            path_error = _path_validation_error(str(args["relative_path"]), expect_file=False)
            if path_error:
                return ToolResult(stderr=f"read_def: {path_error}", returncode=2)
        original_pat = raw_pat
        fallback_note = ""
        # Two-stage query: bodies are always sliced locally from the
        # file text, so serena never needs to ship them. A names-only query
        # is tiny even for hundreds of matches, which removes the serena-side
        # max_answer_chars rejection that used to kill broad glob patterns.
        cmd_args = ["find_symbol", "--name_path_pattern", pat,
                    "--max_answer_chars", "200000"]
        if use_substring_matching:
            cmd_args += ["--substring_matching"]
        if args.get("relative_path"):
            cmd_args += ["--relative_path", str(args["relative_path"])]
        proc = _run_serena_retry(cmd_args, timeout=90)
        if proc.returncode != 0:
            return ToolResult(
                stderr=_sanitize_tool_output(proc.stderr or "read_def failed"),
                returncode=proc.returncode,
            )
        try:
            found = json.loads(proc.stdout) if proc.stdout.strip() else []
        except json.JSONDecodeError:
            return ToolResult(stderr=f"read_def non-JSON: {proc.stdout[:200]}", returncode=1)
        _REAL_IMPL_KINDS = {"Class", "Method", "Function", "Constructor",
                            "AsyncFunction", "AsyncMethod", "Struct",
                            "Interface", "Enum"}
        KIND_RANK = {"Class": 0, "Method": 1, "Function": 2, "Property": 3,
                     "Constant": 4, "Variable": 5}
        def collect_matches(payload: Any) -> list[dict[str, Any]]:
            collected: list[dict[str, Any]] = []
            for obj in _collect_json_objects(payload):
                np = obj.get("name_path")
                if not isinstance(np, str) or not np:
                    continue
                rng = _symbol_range(obj)
                body_lines = (rng[1] - rng[0] + 1) if rng else 0
                kind = str(obj.get("kind") or obj.get("symbol_kind") or "?")
                collected.append({
                    "rel": obj.get("relative_path") or args.get("relative_path") or "?",
                    "np": np,
                    "kind": kind,
                    "sl": (rng[0] + 1) if rng else None,
                    "el": (rng[1] + 1) if rng else None,
                    "n": body_lines,
                })
            return collected

        matches = collect_matches(found)
        if not matches:
            fallback_patterns = []
            fallback_pat = _language_leaf_fallback(pat, args.get("relative_path"))
            if fallback_pat:
                fallback_patterns.append(fallback_pat)
            else:
                fallback_patterns.extend(_candidate_fallback_patterns(pat, args.get("relative_path")))
            seen_fallback_patterns: set[str] = {pat}
            for fallback_pat in fallback_patterns:
                if not fallback_pat or fallback_pat in seen_fallback_patterns:
                    continue
                seen_fallback_patterns.add(fallback_pat)
                retry_args = ["find_symbol", "--name_path_pattern", fallback_pat, "--include_body"]
                if use_substring_matching:
                    retry_args += ["--substring_matching", "--max_answer_chars", "20000"]
                if args.get("relative_path"):
                    retry_args += ["--relative_path", str(args["relative_path"])]
                retry = _run_serena_retry(retry_args, timeout=90)
                if retry.returncode == 0:
                    try:
                        retry_found = json.loads(retry.stdout) if retry.stdout.strip() else []
                    except json.JSONDecodeError:
                        retry_found = []
                    retry_matches = collect_matches(retry_found)
                    if retry_matches:
                        pat = fallback_pat
                        matches = retry_matches
                        fallback_note = format_read_def_fallback_note(original_pat, fallback_pat)
                        break
        matches.sort(key=lambda m: (KIND_RANK.get(m["kind"], 9), -m["n"]))
        if not matches:
            rel = args.get("relative_path")
            if rel:
                for fallback_text_pattern in _read_def_text_fallback_patterns(raw_pat, pat):
                    grep_args = [
                        "search_for_pattern",
                        "--substring_pattern",
                        fallback_text_pattern,
                        "--relative_path",
                        str(rel),
                        "--restrict_search_to_code_files",
                    ]
                    grep_proc = _run_serena(grep_args, timeout=30)
                    if grep_proc.returncode == 0 and grep_proc.stdout.strip():
                        grep_text = format_read_def_grep_fallback(fallback_text_pattern, str(rel), grep_proc.stdout)
                        if grep_text:
                            return ToolResult(stdout=_with_lsp_dependency_warnings(grep_text))
            if not matches:
                return ToolResult(
                    stdout=_with_lsp_dependency_warnings(_read_symbol_empty_message(
                        pat,
                        rel,
                        was_glob_stripped=was_glob_stripped,
                        was_keyword_stripped=was_keyword_stripped,
                    ))
                )
        # opt34: cap find_symbol_definition output at top N matches. Reduces
        # the per-call body size (which gets re-read on every subsequent
        # turn via cache_read). Top-N preserves the most useful matches
        # because we already sort by kind preference + body-line desc.
        total = len(matches)
        # over-threshold fuzzy matches degrade to a names-only list
        # instead of being cut to 8 / rejected. show_all=true bypasses every
        # cap and returns all matches with bodies.
        show_all = str(args.get("show_all", "")).strip().lower() in ("1", "true", "yes", "on")
        NAME_LIST_THRESHOLD = int(os.environ.get("SWELSP_READ_DEF_NAME_LIST_THRESHOLD", "8"))
        NAME_LIST_MAX = int(os.environ.get("SWELSP_READ_DEF_NAME_LIST_MAX", "50"))
        # dedup identical entries (same symbol reported twice by the LS)
        _seen_ndx: set[tuple] = set()
        _dd = []
        for m in matches:
            k = (m["rel"], m["np"], m["sl"], m["el"])
            if k not in _seen_ndx:
                _seen_ndx.add(k)
                _dd.append(m)
        matches = _dd
        total = len(matches)
        if not show_all and total > NAME_LIST_THRESHOLD:
            lines = [
                f'Definitions for "{pat}": {total} matches — too many to include '
                "bodies, so only the matched names are listed:"
            ]
            if fallback_note:
                lines.append(fallback_note)
            head_width = min(70, max(len(m["rel"]) + len(m["np"]) + 2 for m in matches[:NAME_LIST_MAX]))
            for m in matches[:NAME_LIST_MAX]:
                head = f'{m["rel"]}::{m["np"]}'
                if m["sl"] is not None:
                    loc = f'L{m["sl"]}-{m["el"]} ({m["n"]} line{"s" if m["n"]!=1 else ""})'
                else:
                    loc = '(no location)'
                lines.append(f'  {head:<{head_width+1}} {m["kind"]:<10} {loc}')
            if total > NAME_LIST_MAX:
                lines.append(f'  ... {total - NAME_LIST_MAX} more matches omitted')
            lines.extend([
                "",
                "Next, pick one of:",
                "  1. re-run read_def with show_all=true to get every match with its body;",
                "  2. call read_def(name_path_pattern=<one exact name_path from the list "
                "above>) for the definitions you need — each listed name matches as-is;",
                "  3. re-run with a narrower name_path_pattern.",
            ])
            return ToolResult(stdout=_with_lsp_dependency_warnings("\n".join(lines) + "\n"))
        MAX_OUT = total if show_all else 8
        if len(matches) > MAX_OUT:
            matches = matches[:MAX_OUT]
        # Inline-body candidate selection (fixes a confirmed defect):
        # prefer a real implementation (callable/class kind, body > 1 line)
        # over 1-line Property/Constant/docblock stubs (PHPDoc @method
        # annotation stubs sorted first on carbon *floorYear* and got inlined
        # as if they were the implementation). The chosen match is promoted
        # to the TOP of the header list so the inlined body always belongs
        # to the first header shown (previously they could disagree).
        def _inline_pref(m: dict[str, Any]) -> int:
            real = m["kind"] in _REAL_IMPL_KINDS
            multiline = (m["n"] or 0) > 1
            if real and multiline:
                return 0
            if real:
                return 1
            if multiline:
                return 2
            return 3

        if len(matches) > 1:
            best_i = min(range(len(matches)), key=lambda i: (_inline_pref(matches[i]), i))
            if best_i != 0:
                matches.insert(0, matches.pop(best_i))
        # Output slim: a single match needs no separate menu row plus
        # "Body of ..." header repeating the same file::symbol/kind/lines —
        # one merged line carries it all and the body follows directly.
        single_match_merged = total == 1
        if single_match_merged:
            m0 = matches[0]
            if m0["sl"] is not None:
                loc = f'L{m0["sl"]}-{m0["el"]}'
            else:
                loc = '(no location)'
            lines = [f'Definitions for "{pat}" (1 match): {m0["rel"]}::{m0["np"]}  {m0["kind"]}  {loc}']
            if fallback_note:
                lines.append(fallback_note)
        else:
            lines = [f'Definitions for "{pat}" ({total} match{"es" if total!=1 else ""}{"; top " + str(MAX_OUT) + " shown" if total > MAX_OUT else ""}):']
            if fallback_note:
                lines.append(fallback_note)
            head_width = max(len(m["rel"]) + len(m["np"]) + 2 for m in matches)
            # opt39 reverted: per-match 3-line snippets dropped adoption (20%→11%)
            # and raised cost (\$11.35→\$11.96) on V100. The added context didn't
            # pay back enough in skipped read_symbol calls. opt36's plain
            # location+kind+lineRange format remains canonical.
            for m in matches:
                head = f'{m["rel"]}::{m["np"]}'
                if m["sl"] is not None:
                    loc = f'L{m["sl"]}-{m["el"]} ({m["n"]} line{"s" if m["n"]!=1 else ""})'
                else:
                    loc = '(no location)'
                lines.append(f'  {head:<{head_width+1}} {m["kind"]:<10} {loc}')
        # opt41: when query resolves to a single match with a body small
        # enough to be self-sufficient, inline the body so the call
        # substitutes for a follow-up Read. Multi-match returns stay
        # header-only — agent should pick one before reading. Differs from
        # opt39 (reverted): full body of top match, not per-match 3-line
        # snippets; only triggers on single-match (no prefix bloat on
        # multi-match returns where agent uses the headers to disambiguate).
        # 2026-05-21: relax single-match constraint. Always inline the body
        # of the FIRST (best-sorted) match if it has line info and body
        # ≤ INLINE_BODY_MAX_LINES — this lets the grep substitute hook get
        # the body in one round-trip instead of round-tripping via read_symbol
        # (which has been failing due to read_symbol_hyperlinked / bridge
        # interactions). Multi-match returns still show the header list of
        # all candidates so the agent can disambiguate.
        _env_limit = os.environ.get("SWELSP_INLINE_BODY_MAX_LINES")
        INLINE_BODY_MAX_LINES = int(_env_limit) if _env_limit else None
        # Inline is usefulness-gated but NOT
        # limited to one definition. Every real-implementation match
        # (callable/class kind, body > 1 line) gets its body inlined, in
        # header order, within a total character budget; 1-line stubs are
        # never inlined beyond the first match's stub note. The first match
        # keeps the legacy guarantee: it is always inlined (with a stub note
        # when it is a stub) so single-match behavior is unchanged.
        INLINE_TOTAL_BUDGET = int(os.environ.get("SWELSP_READ_DEF_INLINE_TOTAL_BUDGET", "16000"))
        # Large Class/Struct -> outline degradation.
        # Threshold is measured on the RENDERED body size (source chars plus
        # the line-number gutter), the same unit the inline budget uses.
        CLASS_OUTLINE_ENABLED = os.environ.get(
            "SWELSP_READ_DEF_CLASS_OUTLINE", "1").strip().lower() not in {"0", "false", "no", "off"}
        CLASS_OUTLINE_MIN_CHARS = int(os.environ.get("SWELSP_READ_DEF_CLASS_OUTLINE_MIN_CHARS", "10000"))
        # Same row cap GCO uses (SWELSP_OUTLINE_TREE_MAX_SYMBOLS): a 9.5K-line
        # test class outlines to 600+ members, which would re-create the flood
        # the degradation exists to prevent.
        CLASS_OUTLINE_MAX_SYMBOLS = int(os.environ.get("SWELSP_READ_DEF_CLASS_OUTLINE_MAX_SYMBOLS", "200"))
        if show_all:
            # Update (supersedes the earlier unlimited rule):
            # show_all still surfaces EVERY match — all headers are always
            # listed — but inlined bodies stop at a finite budget so one
            # broad query cannot flood the context (axios-4738:
            # read_def('*timeout*', show_all=true) inlined 31 bodies for
            # 26K chars). Matches past the budget keep their header line
            # and the bodies-omitted note points at exact re-reads.
            INLINE_TOTAL_BUDGET = int(os.environ.get("SWELSP_READ_DEF_SHOW_ALL_BUDGET", "20000"))
        remaining_budget = INLINE_TOTAL_BUDGET
        bodies_omitted = 0
        # Batched sections share the
        # inline budget instead of a hard one-body cap — each section gets
        # total_budget/N, so small bodies all fit while big ones truncate
        # to the usual omitted-bodies note. Deep reads stay single calls.
        batch_member = bool(args.get("_batch_member"))
        if batch_member:
            try:
                remaining_budget = min(remaining_budget, int(args.get("_batch_body_budget") or remaining_budget))
            except (TypeError, ValueError):
                pass
        for mi, m in enumerate(matches):
            is_real = m["kind"] in _REAL_IMPL_KINDS and (m["n"] or 0) > 1
            if mi > 0 and not is_real and not show_all:
                continue
            if not (m["n"] and m["sl"]):
                continue
            if INLINE_BODY_MAX_LINES is not None and m["n"] > INLINE_BODY_MAX_LINES:
                continue
            try:
                file_path, _ = _resolve_project_file(m["rel"])
                file_lines = file_path.read_text(errors="replace").splitlines()
                sl, el = m["sl"], m["el"]
                body_segment = file_lines[sl - 1 : el]
                if not body_segment:
                    continue
                body_chars = sum(len(ln) for ln in body_segment) + 8 * len(body_segment)
                # A Class/Struct whose rendered body
                # exceeds the threshold degrades to its member outline plus an
                # escalation hint, so the model sees the structure first and
                # decides whether it needs the whole body. show_all=true and
                # batched sections keep the existing behavior (batch sections
                # already share a per-section budget).
                if (
                    mi == 0
                    and not show_all
                    and not batch_member
                    and CLASS_OUTLINE_ENABLED
                    and m["kind"] in _CLASS_OUTLINE_KINDS
                    and body_chars > CLASS_OUTLINE_MIN_CHARS
                ):
                    outline = _class_outline_rows(m["rel"], sl, el)
                    if outline:
                        members, non_structural = outline
                        shown = members[:CLASS_OUTLINE_MAX_SYMBOLS]
                        name_width = min(70, max(len(str(r.get("name_path") or "")) for r in shown))
                        lines.append("")
                        lines.append(f'Outline of {m["np"]} (L{sl}-{el}, {m["n"]} lines):')
                        for r in shown:
                            r_end = r.get("end_line") or r["start_line"]
                            r_n = r_end - r["start_line"] + 1
                            lines.append(
                                f'  {str(r.get("name_path") or ""):<{name_width + 1}} '
                                f'{str(r.get("kind") or ""):<10} '
                                f'L{r["start_line"]}-{r_end} ({r_n} line{"s" if r_n != 1 else ""})'
                            )
                        if len(members) > CLASS_OUTLINE_MAX_SYMBOLS:
                            lines.append(
                                f'  ... {len(members) - CLASS_OUTLINE_MAX_SYMBOLS} more members omitted '
                                "(narrow with read_def(name_path_pattern=\"Class/member\"))"
                            )
                        if non_structural:
                            lines.append(
                                f"  ({non_structural} non-structural symbols omitted: "
                                "variables/constants/properties)"
                            )
                        lines.append("")
                        lines.append(
                            "This class is large (>10K chars). Showing outline only. "
                            "Use read_def on specific methods from this outline instead "
                            "of reading the entire class. Only pass show_all=true if you "
                            "truly need every method body at once."
                        )
                        continue
                if mi > 0 and body_chars > remaining_budget:
                    bodies_omitted += 1
                    continue
                remaining_budget -= body_chars
                if single_match_merged and mi == 0:
                    # merged header above already names file::symbol/kind/lines
                    pass
                else:
                    lines.append("")
                    lines.append(f'Body of {m["np"]} (L{sl}-{el}):')
                for i, src_line in enumerate(body_segment):
                    lines.append(f'{sl + i:>5}\t{src_line}')
                if not is_real:
                    lines.append(
                        f'Note: this match is a {m["n"]}-line {m["kind"]} '
                        "declaration/annotation stub, not necessarily the "
                        "implementation. If the behavior is dynamic (e.g. "
                        "__call/@method magic), use "
                        + "find_refs"
                        + " to locate the real implementation."
                    )
            except (OSError, UnicodeDecodeError, ValueError):
                continue
        if bodies_omitted:
            lines.append("")
            lines.append(
                f"({bodies_omitted} more implementation bodies omitted by budget — "
                "call read_def with the exact name_path to read each.)"
            )
        if len(matches) > 1 and all((m["n"] or 0) <= 1 for m in matches):
            lines.append(
                "All shown matches are 1-line declaration/annotation stubs — "
                "no implementation body was found among them."
            )
        return ToolResult(stdout=_with_lsp_dependency_warnings("\n".join(lines) + "\n"))

    if tool_name == "outline_file":
        rel = args.get("relative_path")
        if not isinstance(rel, str) or not rel:
            return ToolResult(stderr="get_code_overview: missing relative_path", returncode=2)
        directory_result = _outline_directory_fallback(rel)
        if directory_result is not None:
            return directory_result
        path_error = _path_validation_error(rel, expect_file=True)
        if path_error:
            return ToolResult(stderr=f"get_code_overview: {path_error}", returncode=2)
        # Default tree view (Class/Method/Function + line ranges). Opt out with
        # SWELSP_OUTLINE_TREE=0 to get the legacy kind-grouped outline. Falls
        # through to the legacy path when the file has no structural symbols
        # (module-level scripts, data files) or the tree pass fails — the
        # legacy chain owns AST fallback and empty-result guidance.
        if os.environ.get("SWELSP_OUTLINE_TREE", "1").strip().lower() not in ("0", "false", "off", "no"):
            try:
                tree_text = outline_file_tree(rel)
            except Exception:
                # Tree pass is best-effort; the legacy chain below is the
                # fallback of record (AST fallback, empty-result guidance).
                tree_text = None
            if tree_text:
                return ToolResult(stdout=_with_lsp_dependency_warnings(tree_text))

    try:
        cmd_str = build_command(tool_name, args)
    except KeyError as e:
        return ToolResult(stderr=f"swelsp: missing required arg {e} for {tool_name}", returncode=2)
    except Exception as e:
        return ToolResult(stderr=f"swelsp: {e}", returncode=2)

    try:
        r = subprocess.run(
            cmd_str,
            shell=True,
            cwd=project_cwd(),
            env=runner_env(),
            capture_output=True,
            text=True,
            timeout=float(os.environ.get("SWELSP_SEMANTIC_BUDGET_S", "150")) + 20,
        )
    except subprocess.TimeoutExpired:
        timeout_msg = (
            f"Semantic tool timed out while running {requested_canonical}. "
            "Fallback: retry after indexing finishes, or use get_code_overview/read_def on known files"
            + " for this query."
        )
        if tool_name == "find_symbol_references":
            return ToolResult(stderr=format_find_refs_error(args, timeout_msg), returncode=124)
        return ToolResult(stderr=timeout_msg, returncode=124)
    # Gate stderr forwarding on
    # returncode != 0. On success the bridge's stderr almost always
    # carries irrelevant boot noise (the matplotlib nspkg.pth processing
    # traceback being the worst offender) which then gets concatenated
    # into the same blob downstream consumers parse as the tool output.
    # Suppress on success; preserve on real failures.
    stdout = _sanitize_tool_output(r.stdout)
    stderr = _sanitize_tool_output(r.stderr) if r.returncode != 0 else ""
    if tool_name == "find_symbol_references":
        fallback_source = stderr or stdout
        if _is_find_refs_target_not_found(fallback_source):
            retry = _retry_find_refs_ruby_suffix(args)
            if retry is not None:
                stdout = _sanitize_tool_output(retry.stdout)
                stderr = _sanitize_tool_output(retry.stderr) if retry.returncode != 0 else ""
                r = retry
                fallback_source = stderr or stdout
        if r.returncode != 0 or fallback_source.lstrip().startswith(("Error executing tool:", "Error: ")):
            return ToolResult(stderr=format_find_refs_error(args, fallback_source), returncode=r.returncode or 1)
        if _is_find_refs_v2_fallback(stdout):
            if "no usage references" in stdout.lower():
                from .analysis_scope import bridge_note
                note = bridge_note()
                text = _find_refs_text_scan_fallback(args, format_find_refs_error(args, stdout))
                return ToolResult(stdout=text + ("\n" + note if note else ""))
            return ToolResult(stderr=format_find_refs_error(args, stdout), returncode=1)
    if tool_name == "outline_file" and r.returncode == 0:
        stdout = _shape_outline_empty_result(str(args.get("relative_path", "")), stdout)
    if tool_name == "find_symbol_references" and r.returncode == 0:
        if not _is_find_refs_v2_fallback(stdout):
            stdout = _format_find_refs_tree(args, stdout)
        from .analysis_scope import bridge_note
        note = bridge_note()
        if note:
            stdout += "\n" + note
    if tool_name == "find_symbol_references" and r.returncode != 0:
        stderr = format_find_refs_error(args, stderr or stdout)
    return ToolResult(
        stdout=_with_lsp_dependency_warnings(stdout) if r.returncode == 0 else stdout,
        stderr=stderr,
        returncode=r.returncode,
    )


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1:
        print("usage: swelsp_runner.py <tool_name>  (args JSON on stdin)", file=sys.stderr)
        return 2
    raw = sys.stdin.read()
    try:
        args = json.loads(raw) if raw.strip() else {}
    except Exception as e:
        print(f"swelsp: bad JSON args: {e}", file=sys.stderr)
        return 2
    result = run_tool(argv[0], args)
    sys.stdout.write(_sanitize_tool_output(result.stdout))
    if result.stderr:
        sys.stderr.write(_sanitize_tool_output(result.stderr))
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
