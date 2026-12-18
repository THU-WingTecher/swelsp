"""Long-lived per-task bridge process.

Spawned once per SWE-bench task by the pilot runner. Keeps a SerenaAgent alive,
exposes its tools over a Unix socket so the ReAct agent's shell commands (via
``serena-call``) can invoke them without paying Serena's ~1-2 s startup cost
per invocation.

Protocol (one JSON request per connection, one JSON response):

    request:  {"tool": "<tool_name>", "args": {...}}
    response: {"ok": true, "output": "<tool_output_str>"}
              OR {"ok": false, "error": "<error_str>", "traceback": "..."}

Lifecycle is managed by ``scripts/pilot_swebench_serena.py`` — the bridge
itself exits when it receives SIGTERM or a ``{"tool": "__shutdown__"}`` message.

Usage:

    python -m serena_agent.bridge <project_path> <socket_path>
"""
from __future__ import annotations

import json
import errno
import fcntl
import stat
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

log = logging.getLogger("serena_bridge")


# Curated set of Serena tools exposed for the pilot. Read-only plus the three
# symbol-level editing primitives Serena is best known for. We deliberately
# exclude line-level editing (delete_lines / insert_at_line / replace_lines)
# so the agent must go through the symbol-aware editors — that's the whole
# point of "serena-full".
READ_TOOLS = {
    "get_symbols_overview",
    "find_symbol",
    "find_referencing_symbols",
    "search_for_pattern",
    "read_file",
    "list_dir",
    "find_file",
}
EDIT_TOOLS = {
    "replace_symbol_body",
    "insert_after_symbol",
    "insert_before_symbol",
    "create_text_file",
    # v14-edit: file-level structured find/replace (sed -i analogue, but with
    # multi-match guard). Wrapped as `replace_in_file` in the v14-edit tool surface.
    "replace_content",
}
# Out-of-tree operators dispatched via the operators module rather than
# agent.get_tool_by_name. Only analyze_trace survives the dead-code
# cleanup: the CC trace hook drives it via `serena-call analyze_trace`.
OPERATOR_TOOLS = {
    # v5: pure parser of test runner output -> in-package frame table.
    # Takes the test output via stdin (mapped to ``body`` by the shim).
    "analyze_trace",
}
ALLOWED_TOOLS = READ_TOOLS | EDIT_TOOLS | OPERATOR_TOOLS


def _verify_serena_fork():
    """Fail fast if the bridge loaded upstream serena instead of the fork."""
    import inspect
    from serena.tools.symbol_tools import FindReferencingSymbolsTool
    sig = inspect.signature(FindReferencingSymbolsTool.apply)
    required = [p.name for p in sig.parameters.values()
                if p.default is inspect.Parameter.empty and p.name != "self"]
    if "relative_path" in required:
        src = inspect.getfile(FindReferencingSymbolsTool)
        raise RuntimeError(
            f"Bridge loaded upstream serena (requires relative_path) instead of "
            f"serena-fork. Loaded from: {src}. "
            f"Check that vendor/serena-fork submodule is initialized and "
            f"PYTHONPATH includes the fork. sys.path={sys.path}"
        )
    log.info("serena-fork verified: FindReferencingSymbolsTool loaded from %s",
             inspect.getfile(FindReferencingSymbolsTool))


def _build_agent(project_path: str):
    """Import Serena and construct a SerenaAgent pinned to project_path."""
    from serena.agent import SerenaAgent
    from serena.config.context_mode import SerenaAgentContext
    from serena.config.serena_config import SerenaConfig

    from swelsp_core.analysis_scope import prepare
    scope_env, scope_note = prepare(Path(project_path))
    os.environ.update(scope_env)
    cfg = SerenaConfig(web_dashboard=False)
    # this bare-constructed config never reads the global
    # ~/.serena/serena_config.yml, so ls_specific_settings set there
    # (e.g. java -> gradle_java_home, needed because Buildship cannot run
    # lucene's Gradle 7.6 on the host's Java 21) silently never reached
    # the language servers. Inject them via env: JSON in
    # SERENA_LS_SPECIFIC_SETTINGS, e.g.
    #   {"java": {"gradle_java_home": "/path/to/jdk-17"}}
    _raw_ls_settings = os.environ.get("SERENA_LS_SPECIFIC_SETTINGS", "").strip()
    if _raw_ls_settings:
        try:
            _parsed = json.loads(_raw_ls_settings)
            if isinstance(_parsed, dict):
                cfg.ls_specific_settings = _parsed
        except (ValueError, TypeError):
            print(
                f"[bridge] ignoring unparseable SERENA_LS_SPECIFIC_SETTINGS: "
                f"{_raw_ls_settings[:200]!r}",
                file=sys.stderr,
            )
    elif "SERENA_LS_SPECIFIC_SETTINGS" not in os.environ:
        # the JDK-17 gradle sync default used to live only in the
        # miniswe harness, so opencode-launched bridges synced lucene's
        # Gradle 7.6 build on the bundled JRE 21 and failed every time
        # (ProjectStatus stays WARNING, project-ready never fires,
        # documentSymbols stay empty). Default it here so every harness
        # gets it; opt out by exporting SERENA_LS_SPECIFIC_SETTINGS={}.
        _jdk17 = os.environ.get("SWELSP_JDK17_HOME", "/path/to/jdk-17")
        if os.path.isdir(_jdk17):
            cfg.ls_specific_settings = {"java": {"gradle_java_home": _jdk17}}
            log.info("Defaulted ls_specific_settings to gradle_java_home=%s", _jdk17)
    # large monorepos (lucene under workers=10) need more than the
    # default 240s to start jdtls + import — a startup request timing out
    # marks the whole LS manager failed, and every later tool call errors
    # with "language server manager is not initialized" (lucene-12626 empty
    # patch). Give the server side patience; client-side snappiness is
    # preserved by swelsp's own per-call timeouts (serena-call 60s).
    try:
        cfg.tool_timeout = float(os.environ.get("SERENA_TOOL_TIMEOUT", "900"))
    except ValueError:
        cfg.tool_timeout = 900.0
    _verify_serena_fork()
    agent = SerenaAgent(
        project=project_path,
        serena_config=cfg,
        context=SerenaAgentContext.load_default(),
    )
    agent.swelsp_analysis_scope = scope_note
    return agent


# v15-edit-2: bridge-side error enrichment.
#
# When SERENA_FAIL_PAYLOAD=current_body, failed replace_symbol_body /
# replace_content calls are augmented with candidate symbol names + line
# ranges (or matching pattern locations) so the agent can recover without
# blindly retrying. See docs/edit-module/V15_EDIT_2_PLAN.md.
_FAIL_PAYLOAD_MODE = os.getenv("SERENA_FAIL_PAYLOAD", "").strip()


# v15-combined-verify: post-edit test verification.
#
# When SERENA_VERIFY_AFTER_EDIT=1 is set, every successful
# replace_symbol_body / replace_content call appends a POST_EDIT_TEST section
# to its response: the result of running the failing test against the new code.
# Implements the proposal in
# docs/combined-module/V15_COMBINED_VERIFY_PLAN.md.
#
# Per-instance test invocation comes from SERENA_TEST_CMD — a complete shell
# command string (e.g. `./tests/runtests.py --verbosity 1 --settings=test_sqlite
# --parallel 1 timezones.tests.NewDatabaseTests.test_query_convert_timezones`).
# The pilot script (pilot_swebench_serena.py) builds this from SWE-bench's
# MAP_REPO_VERSION_TO_SPECS[repo][version]['test_cmd'] + the formatted test id.
# Bridge runs it via `bash -lc` from the worktree cwd.
#
# Older interface kept for backward compat: if SERENA_TEST_CMD is missing but
# SERENA_FAIL_TO_PASS is set, falls back to `python -m pytest <id>`.
#
# Scope flag (per EXPERIMENTATION_PRINCIPLES §1 "Scope: general-purpose,
# multi-language"): test_cmd-driven invocation supports any test runner the
# repo specifies. SWE-bench Verified is Python-only; multi-language extension
# would extend the per-repo specs map.
_VERIFY_AFTER_EDIT = os.getenv("SERENA_VERIFY_AFTER_EDIT", "").strip() == "1"
_TEST_CMD = os.getenv("SERENA_TEST_CMD", "").strip()
_FAIL_TO_PASS = os.getenv("SERENA_FAIL_TO_PASS", "").strip()

# v15-combined-verify-lsp: discover the verification target via LSP rather
# than reading FAIL_TO_PASS from benchmark metadata. Implements
# docs/combined-module/V15_COMBINED_VERIFY_LSP_PLAN.md.
#
# When SERENA_VERIFY_USE_LSP=1 (combined with SERENA_VERIFY_AFTER_EDIT=1),
# every successful edit triggers:
#   1. find_referencing_symbols(name_path) on the edited symbol
#   2. filter referencing files to test paths (heuristic — see _is_test_path)
#   3. take up to _LSP_MAX_TESTS tests, ordered by relevance
#   4. run each via SERENA_TEST_CMD_TEMPLATE.format(test_id=<id>)
#   5. aggregate results into POST_EDIT_TEST_REFS section
# If discovery returns no referencing tests, falls back to the FAIL_TO_PASS
# path (current verify mechanism).
_VERIFY_USE_LSP = os.getenv("SERENA_VERIFY_USE_LSP", "").strip() == "1"
_TEST_CMD_TEMPLATE = os.getenv("SERENA_TEST_CMD_TEMPLATE", "").strip()
_REPO_HINT = os.getenv("SERENA_REPO", "").strip()  # e.g. "django/django"
_LSP_MAX_TESTS = int(os.getenv("SERENA_LSP_MAX_TESTS", "3"))
_LSP_TOTAL_TIMEOUT_S = float(os.getenv("SERENA_LSP_TOTAL_TIMEOUT_S", "90"))
_LSP_PER_TEST_TIMEOUT_S = float(os.getenv("SERENA_LSP_PER_TEST_TIMEOUT_S", "30"))

# v15-combined-verify-lsp-bfs: multi-hop reverse-BFS test discovery.
# Reverses the FAIL_TO_PASS dependency by walking the call graph upward
# from the edited symbol until we hit a test file, then runs those tests.
# See docs/combined-module/V15_COMBINED_VERIFY_LSP_BFS_PLAN.md.
_VERIFY_USE_LSP_BFS = os.getenv("SERENA_VERIFY_USE_LSP_BFS", "").strip() == "1"
_LSP_BFS_MAX_DEPTH = int(os.getenv("SERENA_LSP_BFS_MAX_DEPTH", "3"))
_LSP_BFS_MAX_WIDTH = int(os.getenv("SERENA_LSP_BFS_MAX_WIDTH", "15"))
# Total LSP queries per edit (across all depths); bounds wall time.
_LSP_BFS_MAX_QUERIES = int(os.getenv("SERENA_LSP_BFS_MAX_QUERIES", "45"))
# Max tests to actually run from the discovered set.
_LSP_BFS_MAX_TESTS_RUN = int(os.getenv("SERENA_LSP_BFS_MAX_TESTS_RUN", "3"))
# Per-edit BFS log file (for offline analysis). One JSON object per edit.
_LSP_BFS_LOG = os.getenv("SERENA_LSP_BFS_LOG", "").strip()

# v15-combined-hyperlink-v3: tool-side realization of v2's pre-edit
# sliding-window scan prescription. When SERENA_POST_EDIT_CONTEXT=1 is set,
# every successful replace_symbol_body / replace_content call appends a
# POST_EDIT_CONTEXT section showing ±30 lines of surrounding code from the
# git diff of the edit. The agent gets the structural-verification artifact
# automatically — no prompt prescription needed. See V15_COMBINED_HYPERLINK_REPORT.md
# §6.7 for v2's prompt-side mechanism this baking into the tool generalizes.
_POST_EDIT_CONTEXT = os.getenv("SERENA_POST_EDIT_CONTEXT", "").strip() == "1"
# Number of context lines on each side of the edit (in the diff sense — git's
# default is 3; v2's prescription said ±30; we match that).
_POST_EDIT_CONTEXT_LINES = int(os.getenv("SERENA_POST_EDIT_CONTEXT_LINES", "30"))
_TEST_PYTHON = os.getenv(
    "SERENA_TEST_PYTHON", sys.executable
)
_TEST_TIMEOUT_S = float(os.getenv("SERENA_TEST_TIMEOUT_S", "60"))
# outline-opt: compact outline_file output — filter to navigable kinds + plain
# text instead of JSON. Saves ~20-60% of per-call context for files with
# Variable/Constant/TypeAlias entries the agent never calls read_symbol on.
_COMPACT_OUTLINE = os.getenv("SERENA_COMPACT_OUTLINE", "").strip() == "1"
# Set by main() once project path is resolved. None ⇒ verify hook no-ops.
_BRIDGE_PROJECT_PATH: str | None = None
def _run_post_edit_context(args: dict) -> str:
    """Build a POST_EDIT_CONTEXT text chunk showing ±N lines of git-diff context
    around the edit site. Returns '' when the hook is unconfigured or the diff
    can't be obtained.

    The chunk format is a unified diff with N lines of context, prefixed with
    a header naming the file. The agent sees both the change and the
    surrounding code in one observation — the structural verification artifact
    that v2's prompt prescription elicited via `bash sed -n`, now automatic.
    """
    if not (_POST_EDIT_CONTEXT and _BRIDGE_PROJECT_PATH):
        return ""
    rel_path = args.get("relative_path") or ""
    if not rel_path:
        return ""
    try:
        rc = subprocess.run(
            ["git", "diff", f"-U{_POST_EDIT_CONTEXT_LINES}", "--", rel_path],
            cwd=_BRIDGE_PROJECT_PATH,
            capture_output=True, text=True, timeout=10,
        )
    except subprocess.TimeoutExpired:
        return f"\n\nPOST_EDIT_CONTEXT: {rel_path}\n(diff timed out)\n"
    except Exception as exc:
        return f"\n\nPOST_EDIT_CONTEXT: {rel_path}\nDETAIL: {exc!s}\n"
    diff_out = rc.stdout or ""
    if not diff_out.strip():
        # No diff (rare — edit was applied but git sees no change). Skip.
        return ""
    # Cap at 8 KB to bound observation size on huge edits.
    cap = 8000
    if len(diff_out) > cap:
        diff_out = diff_out[:cap] + f"\n... (truncated; {len(diff_out) - cap} chars elided)\n"
    return f"\n\nPOST_EDIT_CONTEXT: {rel_path}\n{diff_out}\n"


# ---------------------------------------------------------------------------
# v15-combined-verify-lsp helpers — LSP-driven test discovery.
# ---------------------------------------------------------------------------

_TEST_PATH_HINTS = (
    "/test/", "/tests/", "/testing/", "/spec/",
    "_test.py", "_test.go",
    ".test.js", ".test.ts", ".spec.ts", ".spec.js",
)


def _is_test_path(path: str) -> bool:
    """Heuristic: matches common test-file patterns across ecosystems."""
    if not path:
        return False
    p = path.replace("\\", "/")
    leaf = p.rsplit("/", 1)[-1]
    if leaf.startswith("test_"):
        return True
    # Match leading directory segments like "tests/" or "test/" too.
    if p.startswith("tests/") or p.startswith("test/") or p.startswith("testing/") or p.startswith("spec/"):
        return True
    return any(h in p for h in _TEST_PATH_HINTS)


def _lsp_test_id(repo: str, file_path: str, ref_name_path: str) -> str:
    """Build a test runner ID from an LSP referencing-symbol entry."""
    if repo == "django/django":
        # Convert file path to dotted module: tests/timezones/tests.py → timezones.tests
        path = file_path
        if path.startswith("tests/"):
            path = path[len("tests/"):]
        mod = path.rsplit(".", 1)[0].replace("/", ".")
        suffix = ref_name_path.replace("/", ".")
        return f"{mod}.{suffix}"
    # Default: pytest-style — file_path::Class::method
    suffix = ref_name_path.replace("/", "::")
    return f"{file_path}::{suffix}"


def _discover_referencing_tests(agent, args: dict) -> list:
    """Call find_referencing_symbols and return a list of (file, name_path)
    pairs for test-file references, capped at _LSP_MAX_TESTS.
    """
    name_path = args.get("name_path") or args.get("symbol_name") or ""
    relative_path = args.get("relative_path") or args.get("file") or ""
    if not (name_path and relative_path):
        return []
    try:
        tool = agent.get_tool_by_name("find_referencing_symbols")
        result = tool.apply_ex(name_path=name_path)
    except Exception:
        return []
    # Parse the JSON envelope. apply_ex returns a string; the format is
    # {"<file>": {"<kind>": [{"name_path": ..., ...}, ...], ...}, ...}
    try:
        data = json.loads(result) if result and result.strip().startswith("{") else {}
    except Exception:
        return []
    if not isinstance(data, dict):
        return []
    candidates: list = []
    for f, kinds in data.items():
        if not _is_test_path(f) or not isinstance(kinds, dict):
            continue
        for _kind, refs in kinds.items():
            if not isinstance(refs, list):
                continue
            for r in refs:
                rnp = r.get("name_path") if isinstance(r, dict) else None
                if rnp:
                    candidates.append((f, rnp))
    # De-dup while preserving order; cap to _LSP_MAX_TESTS.
    seen = set()
    out: list = []
    for f, rnp in candidates:
        key = (f, rnp)
        if key in seen:
            continue
        seen.add(key)
        out.append(key)
        if len(out) >= _LSP_MAX_TESTS:
            break
    return out


def _run_one_test(test_cmd: str) -> tuple:
    """Run a test command and return (outcome, tail). Outcome is one of
    PASSED|FAILED|ERROR|TIMEOUT."""
    try:
        rc = subprocess.run(
            ["bash", "-lc", test_cmd], cwd=_BRIDGE_PROJECT_PATH,
            capture_output=True, text=True, timeout=_LSP_PER_TEST_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return ("TIMEOUT", f"(timed out after {_LSP_PER_TEST_TIMEOUT_S:.0f}s)")
    except Exception as exc:
        return ("ERROR", f"DETAIL: {exc!s}")
    if rc.returncode == 0:
        outcome = "PASSED"
    elif rc.returncode == 1:
        outcome = "FAILED"
    else:
        outcome = "ERROR"
    combined = (rc.stdout or "") + (rc.stderr or "")
    lines = combined.splitlines()
    tail = "\n".join(lines[-50:]) if lines else "(no output)"
    return (outcome, tail)


# ---------------------------------------------------------------------------
# v15-combined-verify-lsp-bfs: multi-hop reverse-BFS test discovery
# ---------------------------------------------------------------------------


def _frontier_priority(file_path: str, edited_file: str) -> int:
    """Lower is better. Same-package > sibling-package > distant.
    Used to prune the BFS frontier when it exceeds _LSP_BFS_MAX_WIDTH.
    """
    ef = (edited_file or "").rsplit("/", 1)[0]
    pf = (file_path or "").rsplit("/", 1)[0]
    if ef == pf: return 0          # same dir
    if ef and pf.startswith(ef.split("/", 1)[0]):
        return 1                   # same top-level package
    return 2                       # external


def _bfs_query_refs(agent, name_path: str, relative_path: str) -> dict:
    """Single LSP find_referencing_symbols call. Returns parsed dict or {}."""
    try:
        tool = agent.get_tool_by_name("find_referencing_symbols")
        result = tool.apply_ex(name_path=name_path)
        if isinstance(result, str) and result.strip().startswith("{"):
            return json.loads(result)
    except Exception:
        pass
    return {}


def _discover_referencing_tests_bfs(agent, edited_name_path: str, edited_file: str
                                     ) -> tuple[list, dict]:
    """Multi-hop reverse-BFS. Returns (test_refs, stats).

    test_refs: list of (file, name_path) test references, capped at _LSP_BFS_MAX_TESTS_RUN.
    stats: {"depths_searched", "queries_used", "depth_at_first_hit", "frontier_widths",
            "total_test_hits", "fallback_to_package": bool}.
    Stops at the first depth that yields ≥1 test hit and returns up to
    _LSP_BFS_MAX_TESTS_RUN tests from that depth.
    """
    seen: set = set()
    seen.add((edited_name_path, edited_file))
    frontier: list = [(edited_name_path, edited_file)]
    queries_used = 0
    stats = {
        "depths_searched": 0,
        "queries_used": 0,
        "depth_at_first_hit": None,
        "frontier_widths": [],
        "total_test_hits": 0,
        "edited": (edited_name_path, edited_file),
    }
    test_refs: list = []
    for depth in range(1, _LSP_BFS_MAX_DEPTH + 1):
        if not frontier:
            break
        # Width prune: keep at most _LSP_BFS_MAX_WIDTH most-relevant.
        if len(frontier) > _LSP_BFS_MAX_WIDTH:
            frontier.sort(key=lambda x: _frontier_priority(x[1], edited_file))
            frontier = frontier[:_LSP_BFS_MAX_WIDTH]
        stats["depths_searched"] = depth
        stats["frontier_widths"].append(len(frontier))
        next_frontier: list = []
        for sym_name, sym_file in frontier:
            if queries_used >= _LSP_BFS_MAX_QUERIES:
                break
            queries_used += 1
            data = _bfs_query_refs(agent, sym_name, sym_file)
            for f, kinds in (data or {}).items():
                if not isinstance(kinds, dict):
                    continue
                for _kind, refs in kinds.items():
                    if not isinstance(refs, list):
                        continue
                    for r in refs:
                        rnp = r.get("name_path") if isinstance(r, dict) else None
                        if not rnp:
                            continue
                        key = (rnp, f)
                        if key in seen:
                            continue
                        seen.add(key)
                        if _is_test_path(f):
                            test_refs.append((f, rnp))
                        else:
                            next_frontier.append((rnp, f))
        if test_refs:
            stats["depth_at_first_hit"] = depth
            stats["total_test_hits"] = len(test_refs)
            break
        frontier = next_frontier
        if queries_used >= _LSP_BFS_MAX_QUERIES:
            break
    stats["queries_used"] = queries_used
    return test_refs[:_LSP_BFS_MAX_TESTS_RUN], stats


def _package_test_fallback(edited_file: str) -> list:
    """Cheap fallback: list test files in the same package's tests directory.
    Returns up to _LSP_BFS_MAX_TESTS_RUN (file, '') tuples — empty name_path
    means run the whole file.
    """
    if not (edited_file and _BRIDGE_PROJECT_PATH):
        return []
    # Walk up from edited_file's dir until we find a sibling tests/ dir.
    parts = edited_file.replace("\\", "/").split("/")
    out: list = []
    for cut in range(len(parts), 0, -1):
        prefix = "/".join(parts[:cut])
        candidate_dirs = [
            f"{prefix}/tests" if cut < len(parts) else None,
            f"{prefix}/test" if cut < len(parts) else None,
        ]
        for cd in candidate_dirs:
            if not cd:
                continue
            abs_cd = f"{_BRIDGE_PROJECT_PATH}/{cd}"
            if not os.path.isdir(abs_cd):
                continue
            try:
                for fname in sorted(os.listdir(abs_cd)):
                    if not (fname.startswith("test_") and fname.endswith(".py")):
                        continue
                    out.append((f"{cd}/{fname}", ""))
                    if len(out) >= _LSP_BFS_MAX_TESTS_RUN:
                        return out
            except Exception:
                pass
        if out:
            return out
    return out


def _bfs_log_record(record: dict) -> None:
    """Append a JSON line to _LSP_BFS_LOG (best-effort)."""
    if not _LSP_BFS_LOG:
        return
    try:
        with open(_LSP_BFS_LOG, "a") as f:
            f.write(json.dumps(record, default=str) + "\n")
    except Exception:
        pass


def _run_post_edit_test_lsp_bfs(agent, args: dict) -> str:
    """Multi-hop LSP-driven verify. Replaces FAIL_TO_PASS-driven verify with
    BFS-discovered tests."""
    if not (_VERIFY_AFTER_EDIT and _VERIFY_USE_LSP_BFS and _BRIDGE_PROJECT_PATH
            and _TEST_CMD_TEMPLATE):
        return ""
    edited_name = args.get("name_path") or args.get("symbol_name") or ""
    edited_file = args.get("relative_path") or args.get("file") or ""
    if not (edited_name and edited_file):
        return ""
    refs, stats = _discover_referencing_tests_bfs(agent, edited_name, edited_file)
    fallback_used = False
    if not refs:
        # Exhausted budget without finding any test ref → package-test fallback.
        refs = _package_test_fallback(edited_file)
        fallback_used = True
        stats["fallback_to_package"] = True
    else:
        stats["fallback_to_package"] = False
    if not refs:
        _bfs_log_record({**stats, "outcome": "no_tests_found"})
        return (
            f"\n\nPOST_EDIT_TEST_BFS: 0 tests discovered (depth={stats['depths_searched']}, "
            f"queries={stats['queries_used']}, fallback_attempted=True)\n"
            f"RESULT: NO_TESTS_FOUND\n"
        )
    deadline = time.monotonic() + _LSP_TOTAL_TIMEOUT_S
    results: list = []
    first_failed_tail = ""
    for f, rnp in refs:
        if time.monotonic() > deadline:
            break
        # When name_path is empty (package-test fallback), run the whole file.
        if rnp:
            test_id = _lsp_test_id(_REPO_HINT, f, rnp)
        else:
            # Fall back to file-level invocation; for django this means running
            # the module's tests; for pytest-style, just the file path.
            if _REPO_HINT == "django/django":
                # tests/<sub>/<file>.py → <sub>.<file>
                tp = f
                if tp.startswith("tests/"):
                    tp = tp[len("tests/"):]
                test_id = tp.rsplit(".", 1)[0].replace("/", ".")
            else:
                test_id = f
        cmd = _TEST_CMD_TEMPLATE.replace("{test_id}", test_id)
        outcome, tail = _run_one_test(cmd)
        results.append({"id": test_id, "outcome": outcome, "tail": tail})
        if outcome == "FAILED" and not first_failed_tail:
            first_failed_tail = tail
    if any(r["outcome"] == "FAILED" for r in results):
        overall = "FAILED"
    elif all(r["outcome"] == "PASSED" for r in results):
        overall = "PASSED"
    elif any(r["outcome"] == "PASSED" for r in results):
        overall = "PASSED_WITH_ERRORS"
    else:
        overall = "ERROR"
    _bfs_log_record({
        **stats,
        "outcome": overall,
        "tests_run": len(results),
        "test_ids": [r["id"] for r in results],
    })
    summary_lines = [
        f"\n\nPOST_EDIT_TEST_BFS: discovered {stats['total_test_hits']} test refs "
        f"(depth_at_first_hit={stats['depth_at_first_hit']}, "
        f"queries={stats['queries_used']}, fallback={fallback_used})",
        f"  ran {len(results)} tests:",
    ]
    for r in results:
        summary_lines.append(f"    - {r['id']}  → {r['outcome']}")
    summary_lines.append(f"RESULT: {overall}")
    if first_failed_tail:
        summary_lines.append(f"OUTPUT_TAIL (first failing):\n{first_failed_tail}")
    return "\n".join(summary_lines) + "\n"


def _run_post_edit_test_lsp(agent, args: dict) -> str:
    """LSP-driven verify: discover referencing tests, run them, aggregate."""
    if not (_VERIFY_AFTER_EDIT and _VERIFY_USE_LSP and _BRIDGE_PROJECT_PATH
            and _TEST_CMD_TEMPLATE):
        return ""
    refs = _discover_referencing_tests(agent, args)
    if not refs:
        # No test references discovered — fall back to FAIL_TO_PASS path.
        if _TEST_CMD or _FAIL_TO_PASS:
            return _run_post_edit_test()
        return (
            f"\n\nPOST_EDIT_TEST_REFS: 0 referencing tests found via LSP\n"
            f"RESULT: NO_TESTS_FOUND\n"
        )
    deadline = time.monotonic() + _LSP_TOTAL_TIMEOUT_S
    results: list = []
    first_failed_tail = ""
    for f, rnp in refs:
        if time.monotonic() > deadline:
            break
        test_id = _lsp_test_id(_REPO_HINT, f, rnp)
        cmd = _TEST_CMD_TEMPLATE.replace("{test_id}", test_id)
        outcome, tail = _run_one_test(cmd)
        results.append({"id": test_id, "outcome": outcome, "tail": tail})
        if outcome == "FAILED" and not first_failed_tail:
            first_failed_tail = tail
    if any(r["outcome"] == "FAILED" for r in results):
        overall = "FAILED"
    elif all(r["outcome"] == "PASSED" for r in results):
        overall = "PASSED"
    elif any(r["outcome"] == "PASSED" for r in results):
        # Mix of PASSED + ERROR/TIMEOUT
        overall = "PASSED_WITH_ERRORS"
    else:
        overall = "ERROR"
    summary_lines = [
        f"\n\nPOST_EDIT_TEST_REFS: {len(results)} referencing tests (LSP-discovered)",
    ]
    for r in results:
        summary_lines.append(f"  - {r['id']}  → {r['outcome']}")
    summary_lines.append(f"RESULT: {overall}")
    if first_failed_tail:
        summary_lines.append(f"OUTPUT_TAIL (first failing):\n{first_failed_tail}")
    return "\n".join(summary_lines) + "\n"


def _run_post_edit_test() -> str:
    """Run the failing test in the worktree and return a POST_EDIT_TEST text
    chunk to append to the edit's response. Returns '' when the hook is not
    configured or the test command is missing.
    """
    if not (_VERIFY_AFTER_EDIT and _BRIDGE_PROJECT_PATH):
        return ""
    label = _FAIL_TO_PASS or "(unspecified)"
    if _TEST_CMD:
        # Run the full per-repo command via bash for shell features (env-var
        # prefixes, &&, etc.). PATH is inherited so .venv/bin/python resolves.
        shell_cmd = _TEST_CMD
        argv: list = ["bash", "-lc", shell_cmd]
    elif _FAIL_TO_PASS:
        # Fallback: pytest invocation.
        argv = [_TEST_PYTHON, "-m", "pytest", _FAIL_TO_PASS,
                "-xvs", "--tb=short", "--no-header",
                "-p", "no:cacheprovider"]
    else:
        return ""
    try:
        rc = subprocess.run(
            argv, cwd=_BRIDGE_PROJECT_PATH,
            capture_output=True, text=True, timeout=_TEST_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        return (
            f"\n\nPOST_EDIT_TEST: {label}\n"
            f"RESULT: TIMEOUT\n"
            f"OUTPUT_TAIL:\n(timed out after {_TEST_TIMEOUT_S:.0f}s)\n"
        )
    except Exception as exc:  # broad: never let verify break the edit response
        return (
            f"\n\nPOST_EDIT_TEST: {label}\n"
            f"RESULT: ERROR\n"
            f"DETAIL: {exc!s}\n"
        )
    # Exit-code mapping:
    #   0 → PASSED (all tests pass)
    #   1 → FAILED (a test failed) — pytest convention
    # For non-pytest runners (django runtests.py, sympy bin/test) any non-zero
    # exit is mapped to FAILED. We can't always distinguish "1 failure" from
    # "5 collection errors" without runner-specific parsing; the agent reads
    # OUTPUT_TAIL to tell.
    if rc.returncode == 0:
        outcome = "PASSED"
    elif rc.returncode == 1:
        outcome = "FAILED"
    else:
        outcome = "ERROR"
    combined = (rc.stdout or "") + (rc.stderr or "")
    lines = combined.splitlines()
    tail = "\n".join(lines[-80:]) if lines else "(no output)"
    return (
        f"\n\nPOST_EDIT_TEST: {label}\n"
        f"RESULT: {outcome}\n"
        f"OUTPUT_TAIL:\n{tail}\n"
    )


def _last_name_segment(name_path: str) -> str:
    """Extract the last segment of a Serena name_path (e.g. 'Foo/bar' -> 'bar')."""
    if not name_path:
        return ""
    return name_path.rsplit("/", 1)[-1].split("[")[0]


def _safe_run(callable_):
    """Run a function, swallow all exceptions, return None on failure."""
    try:
        return callable_()
    except Exception:
        return None


def _candidates_for_replace_symbol_body(agent, args: dict) -> str:
    """Build a recovery hint text for failed ``replace_symbol_body`` calls.

    Returns a multi-line string listing up to 3 candidate symbols with their
    name_path and line range. Empty string if no useful candidates found.
    """
    name_path = args.get("name_path") or ""
    relative_path = args.get("relative_path") or ""
    last = _last_name_segment(name_path)
    if not last or not relative_path:
        return ""

    # Try fuzzy find_symbol with the last segment + substring matching;
    # that catches the common typo cases ('Foo/bar' vs 'Foo/_bar').
    find_tool = _safe_run(lambda: agent.get_tool_by_name("find_symbol"))
    if find_tool is None:
        return ""

    raw = _safe_run(
        lambda: find_tool.apply_ex(
            name_path_pattern=last,
            relative_path=relative_path,
            substring_matching=True,
            max_matches=8,
            include_body=False,
        )
    )
    candidates = _parse_candidates_from_find_symbol(raw)

    if not candidates:
        # Fallback: top-level overview when the file exists but no name match.
        # Rank by similarity to the requested last_name_segment so the
        # candidate list is useful for typo recovery (otherwise we'd just
        # return the file's first 3 top-level symbols, which is noise).
        overview_tool = _safe_run(lambda: agent.get_tool_by_name("get_symbols_overview"))
        if overview_tool is not None:
            raw_ov = _safe_run(
                lambda: overview_tool.apply_ex(relative_path=relative_path, depth=0)
            )
            cands = _parse_candidates_from_overview(raw_ov)
            if cands:
                from difflib import SequenceMatcher

                def _score(c):
                    name = c.get("name_path") or ""
                    base = SequenceMatcher(None, last.lower(), name.lower()).ratio()
                    if last and (last.lower() in name.lower() or name.lower() in last.lower()):
                        base += 0.2
                    return -base

                cands.sort(key=_score)
                # Cheap: one follow-up find_symbol on the top-3 to attach
                # line ranges. Each call is local to the file and warm-cached.
                for c in cands[:3]:
                    nm = c.get("name_path") or ""
                    if not nm:
                        continue
                    raw_fs = _safe_run(
                        lambda nm=nm: find_tool.apply_ex(
                            name_path_pattern=nm,
                            relative_path=relative_path,
                            substring_matching=False,
                            max_matches=1,
                            include_body=False,
                        )
                    )
                    parsed = _parse_candidates_from_find_symbol(raw_fs)
                    if parsed:
                        c["line_start"] = parsed[0].get("line_start")
                        c["line_end"] = parsed[0].get("line_end")
                candidates = cands

    if not candidates:
        return ""

    lines = ["Candidates in {0}:".format(relative_path)]
    for c in candidates[:3]:
        np = c.get("name_path") or c.get("name") or "?"
        ls = c.get("line_start")
        le = c.get("line_end")
        if ls is not None and le is not None:
            lines.append(f"  - {np} (lines {ls}-{le})")
        else:
            lines.append(f"  - {np}")
    lines.append("Read one with: sed -n 'START,ENDp' FILE  # then retry edit_symbol")
    return "\n".join(lines)


def _parse_candidates_from_find_symbol(raw: str | None) -> list[dict]:
    """Extract a list of {name_path, line_start, line_end} from a find_symbol JSON output."""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except Exception:
        return []
    out: list[dict] = []

    def _harvest(obj):
        if isinstance(obj, list):
            for item in obj:
                _harvest(item)
        elif isinstance(obj, dict):
            np = obj.get("name_path")
            body_loc = obj.get("body_location") or {}
            ls = body_loc.get("start_line") if isinstance(body_loc, dict) else None
            le = body_loc.get("end_line") if isinstance(body_loc, dict) else None
            # The JSON output may be 0-indexed; convert to 1-indexed for sed.
            if isinstance(ls, int):
                ls = ls + 1
            if isinstance(le, int):
                le = le + 1
            if np:
                out.append({"name_path": np, "line_start": ls, "line_end": le})
            # Recurse into nested groupings (find_symbol groups by kind).
            for v in obj.values():
                if isinstance(v, (list, dict)) and v is not body_loc:
                    _harvest(v)

    _harvest(data)
    # Dedupe preserving order.
    seen = set()
    deduped = []
    for c in out:
        key = c.get("name_path")
        if key in seen:
            continue
        seen.add(key)
        deduped.append(c)
    return deduped


def _parse_candidates_from_overview(raw: str | None) -> list[dict]:
    """Extract a list of {name_path} from a get_symbols_overview JSON output.

    Serena's overview output (depth=0) is a dict where keys are LSP symbol
    kinds ("Function", "Class", "Variable", ...) and values are lists of
    bare names. At depth>0, values may be dicts with ``name``/``children``.
    Both shapes are handled.
    """
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except Exception:
        return []
    out: list[dict] = []

    def _harvest(obj):
        if isinstance(obj, list):
            for item in obj:
                _harvest(item)
        elif isinstance(obj, dict):
            nm = obj.get("name")
            if nm:
                out.append({"name_path": nm})
            for v in obj.values():
                if isinstance(v, (list, dict)):
                    _harvest(v)
        elif isinstance(obj, str):
            # Depth-0 case: kind -> [name, name, ...].
            out.append({"name_path": obj})

    _harvest(data)
    seen = set()
    deduped = []
    for c in out:
        key = c.get("name_path")
        if key in seen:
            continue
        seen.add(key)
        deduped.append(c)
    return deduped


def _candidates_for_replace_content(agent, args: dict) -> str:
    """Build a recovery hint for failed ``replace_content`` calls.

    Returns a multi-line string listing up to 3 file:line snippets near the
    intended needle. Empty string on failure.
    """
    needle = args.get("needle") or ""
    relative_path = args.get("relative_path") or ""
    if not needle or not relative_path:
        return ""
    # Truncate the needle for the search probe (avoid feeding a huge regex
    # back). Prefer the longest non-trivial first line of the needle.
    first_line = needle.splitlines()[0] if needle else ""
    probe = first_line.strip()[:80]
    if len(probe) < 4:
        return ""
    # search_for_pattern accepts a regex; literal-escape the probe.
    import re as _re

    pattern = _re.escape(probe)

    search_tool = _safe_run(lambda: agent.get_tool_by_name("search_for_pattern"))
    if search_tool is None:
        return ""

    raw = _safe_run(
        lambda: search_tool.apply_ex(
            substring_pattern=pattern,
            relative_path=relative_path,
            context_lines_before=0,
            context_lines_after=0,
            max_answer_chars=2000,
        )
    )
    if not raw:
        return ""
    # Truncate to avoid blowing context: head + 5 lines max.
    truncated = "\n".join(raw.splitlines()[:6])
    return (
        "Pattern not found verbatim. Closest matches in {0} for first 80 "
        "chars of needle:\n{1}\n"
        "Read the relevant span with: sed -n 'START,ENDp' FILE  # then "
        "retry replace_in_file with a corrected needle"
    ).format(relative_path, truncated)


_NAVIGABLE_KINDS = {
    "Class", "Function", "Method", "Constructor", "Enum", "Interface",
    "Struct", "Object", "Namespace", "Module", "Property",
}


def _parse_dict_entry(d: dict, parent_kind: str, entries: list) -> None:
    """Parse a depth-2 grouped dict entry into (name, kind, children) tuples."""
    for name, children_or_value in d.items():
        if isinstance(children_or_value, dict):
            children = []
            for ckind, cnames in children_or_value.items():
                if isinstance(cnames, str):
                    children.append((cnames, ckind))
                elif isinstance(cnames, list):
                    for cn in cnames:
                        if isinstance(cn, str):
                            children.append((cn, ckind))
                        elif isinstance(cn, dict):
                            for nested_name in cn:
                                children.append((nested_name, ckind))
            entries.append((name, parent_kind, children))
        elif isinstance(children_or_value, list):
            for item in children_or_value:
                if isinstance(item, str):
                    entries.append((item, name, []))
        elif isinstance(children_or_value, str):
            entries.append((name, parent_kind, []))


def _compact_overview_output(raw: str) -> str:
    """Reformat get_symbols_overview JSON -> depth-2 tree with connectors and hint.

    Serena's depth-2 grouped JSON shape (with collapse_singleton=True):
      {"Class": {"MyClass": {"Method": ["m1", "m2"]}}, "Function": ["f1", "f2"]}

    Falls back to raw output on parse failure or empty result.
    """
    try:
        data = json.loads(raw)
    except Exception:
        return raw
    if not isinstance(data, dict):
        return raw

    entries = []
    for kind, value in data.items():
        if kind not in _NAVIGABLE_KINDS:
            continue
        if isinstance(value, str):
            entries.append((value, kind, []))
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, str):
                    entries.append((item, kind, []))
                elif isinstance(item, dict):
                    _parse_dict_entry(item, kind, entries)
        elif isinstance(value, dict):
            _parse_dict_entry(value, kind, entries)

    if not entries:
        return raw

    lines = []
    for i, (name, kind, children) in enumerate(entries):
        is_last = (i == len(entries) - 1)
        connector = "└── " if is_last else "├── "
        lines.append(f"{connector}{kind}: {name}")
        for j, (cname, ckind) in enumerate(children):
            is_child_last = (j == len(children) - 1)
            prefix = "    " if is_last else "│   "
            cconnector = "└── " if is_child_last else "├── "
            lines.append(f"{prefix}{cconnector}{ckind}: {cname}")

    lines.append("")
    lines.append("Tip: find_symbol(name_path_pattern='<name>') to read a definition.")
    return "\n".join(lines)


def _enrich_edit_error(agent, tool_name: str, args: dict) -> str:
    """Compose an enriched error string for failed edits. Empty on failure to enrich."""
    try:
        if tool_name == "replace_symbol_body":
            return _candidates_for_replace_symbol_body(agent, args)
        if tool_name == "replace_content":
            return _candidates_for_replace_content(agent, args)
    except Exception:
        return ""
    return ""


def _dispatch(agent, tool_name: str, args: dict, *, budget_s: float = 150) -> str:
    from solidlsp.request_budget import request_budget
    if not 0 < budget_s <= 150:
        raise ValueError("semantic request budget must be in (0,150]")
    with request_budget(budget_s):
        return _dispatch_bounded(agent, tool_name, args)


def _dispatch_bounded(agent, tool_name: str, args: dict) -> str:
    """Look up the tool by name and invoke it with the given kwargs."""
    if tool_name not in ALLOWED_TOOLS:
        raise ValueError(
            f"tool {tool_name!r} is not in the curated allow-list. "
            f"Allowed: {sorted(ALLOWED_TOOLS)}"
        )

    # lsprag-style operators: dispatched to the operators module directly,
    # bypassing Serena's tool registry (they're out-of-tree additions).
    if tool_name in OPERATOR_TOOLS:
        from serena_agent import operators

        if tool_name == "analyze_trace":
            from solidlsp.request_budget import request_budget, remaining_timeout
            budget = float(os.environ.get("SERENA_TRACE_LSP_BUDGET_S", "75"))
            if not 0 < budget < 85:
                raise ValueError("trace LSP budget must be below the 90s client deadline")
            with request_budget(budget):
                result = operators.analyze_trace(agent, **args)
                try:
                    remaining_timeout()
                except TimeoutError:
                    result += "\n[trace_lsp_budget_exhausted] Parsed frames retained; semantic enrichment is partial."
                return result
        raise AssertionError(f"unreachable: {tool_name}")

    # Serena's get_tool_by_name uses the CLI-style name (e.g. "find_symbol"),
    # which matches ALLOWED_TOOLS exactly.
    # outline-opt: request depth-2 for tree rendering.
    if tool_name == "get_symbols_overview" and _COMPACT_OUTLINE:
        args.setdefault("depth", 2)

    tool = agent.get_tool_by_name(tool_name)
    # Use apply_ex so max_answer_chars is honoured and result is a str.
    result = tool.apply_ex(**args)
    from serena_agent.payload import normalize_upstream_metadata
    result = normalize_upstream_metadata(result)

    # Output size guard: truncate oversized Serena responses before they
    # reach the agent context. Applies to all tools.
    MAX_RESULT_CHARS = 200_000
    if isinstance(result, str) and len(result) > MAX_RESULT_CHARS:
        result = result[:MAX_RESULT_CHARS] + (
            f"\n\n[output truncated at {MAX_RESULT_CHARS:,} chars — "
            f"narrow your query with relative_path or a more specific pattern]"
        )

    # outline-opt: reformat outline_file output to tree with line ranges.
    if tool_name == "get_symbols_overview" and _COMPACT_OUTLINE:
        result = _compact_overview_output(result)

    # v15-edit-2: when SERENA_FAIL_PAYLOAD=current_body, inspect the result
    # string for the error markers Serena's apply_ex stamps on caught
    # exceptions ("Error executing tool: ..." / "Error: ..."). If the failed
    # call is one of the two edit primitives, append a candidate hint so
    # the agent can recover without a blind retry. We keep the bridge's
    # wire-level success contract unchanged (ok=True with error text in
    # output, exactly as Serena's tools have always returned) — only the
    # content of the output string is augmented.
    if (
        _FAIL_PAYLOAD_MODE == "current_body"
        and tool_name in ("replace_symbol_body", "replace_content")
        and isinstance(result, str)
        and (
            result.startswith("Error executing tool:")
            or result.startswith("Error: ")
        )
    ):
        hint = _enrich_edit_error(agent, tool_name, args)
        if hint:
            result = f"{result}\n\n{hint}"

    # v15-combined-verify: on a SUCCESSFUL edit, append the result of running
    # the failing test against the new code. See module docstring on
    # _VERIFY_AFTER_EDIT for the full rationale.
    if (
        _VERIFY_AFTER_EDIT
        and tool_name in ("replace_symbol_body", "replace_content")
        and isinstance(result, str)
        and not (
            result.startswith("Error executing tool:")
            or result.startswith("Error: ")
        )
    ):
        # Three-way dispatch:
        #   1. LSP-BFS (multi-hop reverse-BFS over the call graph)
        #   2. LSP single-hop (find_referencing_symbols only)
        #   3. FAIL_TO_PASS (benchmark-metadata-driven, original verify)
        # Only the active mechanism fires; downstream content shapes differ
        # so the agent can tell which path produced its observation.
        if _VERIFY_USE_LSP_BFS and _TEST_CMD_TEMPLATE:
            suffix = _run_post_edit_test_lsp_bfs(agent, args)
        elif _VERIFY_USE_LSP and _TEST_CMD_TEMPLATE:
            suffix = _run_post_edit_test_lsp(agent, args)
        else:
            suffix = _run_post_edit_test()
        if suffix:
            result = f"{result}{suffix}"

    # v15-combined-hyperlink-v3: on a SUCCESSFUL edit, append a POST_EDIT_CONTEXT
    # section showing ±N lines of surrounding code via git diff -U<N>. Bakes
    # v2's pre-edit sliding-window scan into the tool itself.
    if (
        _POST_EDIT_CONTEXT
        and tool_name in ("replace_symbol_body", "replace_content")
        and isinstance(result, str)
        and not (
            result.startswith("Error executing tool:")
            or result.startswith("Error: ")
        )
    ):
        ctx_suffix = _run_post_edit_context(args)
        if ctx_suffix:
            result = f"{result}{ctx_suffix}"
    return result


def _handle_connection(conn: socket.socket, agent) -> bool:
    """Read one JSON request, write one JSON response.

    Returns True if the bridge should keep running, False if shutdown requested.
    """
    try:
        # Read until newline (frame delimiter).
        buf = bytearray()
        while True:
            chunk = conn.recv(65536)
            if not chunk:
                break
            buf.extend(chunk)
            if b"\n" in buf:
                break
        if not buf:
            return True  # empty connection, client closed early
        try:
            req = json.loads(bytes(buf).decode("utf-8").strip())
        except json.JSONDecodeError as e:
            conn.sendall(
                (json.dumps({"ok": False, "error": f"bad JSON: {e}"}) + "\n").encode(
                    "utf-8"
                )
            )
            return True

        tool = req.get("tool")
        if tool == "__shutdown__":
            conn.sendall((json.dumps({"ok": True, "output": "bye"}) + "\n").encode())
            return False
        if tool == "__analysis_scope__":
            conn.sendall((json.dumps({"ok": True, "output": getattr(agent, "swelsp_analysis_scope", "")}) + "\n").encode())
            return True
        if tool == "__ping__":
            conn.sendall((json.dumps({"ok": True, "output": "pong"}) + "\n").encode())
            return True

        if tool == "__warmup_symbols__":
            # Raw overview only: no operators, regex fallback, or compact renderer.
            try:
                from solidlsp.request_budget import request_budget
                budget = min(20, float(req.get("budget_s", 20)))
                if budget <= 0:
                    raise ValueError("warmup budget must be positive")
                with request_budget(budget):
                    raw = agent.get_tool_by_name("get_symbols_overview").apply_ex(
                        relative_path=(req.get("args") or {})["relative_path"], depth=0)
                payload = {"ok": True, "output": raw}
            except Exception as exc:
                payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            conn.sendall((json.dumps(payload) + "\n").encode())
            return True

        args = req.get("args") or {}
        try:
            out = _dispatch(agent, tool, args, budget_s=float(req.get("budget_s", 150)))
            if isinstance(out, str) and out.lstrip().startswith(("Error executing tool:", "Error: ")):
                payload = {"ok": False, "error": out}
            else:
                payload = {"ok": True, "output": out}
        except Exception as e:
            # Note: Serena's apply_ex catches all tool-internal exceptions and
            # converts them to "Error executing tool: ..." strings, so this
            # branch only fires for bridge-level failures (bad JSON, tool not
            # in allowlist, agent crash). v15-edit-2 enrichment lives in
            # _dispatch itself, where we can see Serena's error-string output.
            payload = {
                "ok": False,
                "error": f"{type(e).__name__}: {e}",
                "traceback": traceback.format_exc(),
            }
        try:
            conn.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        except (BrokenPipeError, ConnectionResetError, OSError):
            log.warning("client disconnected before response was sent")
        return True
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _listen_socket(socket_path: str) -> socket.socket:
    """Claim the socket, reclaiming only a confirmed stale socket under a lock."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        # Keep this sidecar: unlinking lock files would split concurrent lockers.
        with open(socket_path + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            path = Path(socket_path)
            try:
                existing = path.lstat()
            except FileNotFoundError:
                existing = None
            if existing is not None:
                if not stat.S_ISSOCK(existing.st_mode):
                    raise OSError(f"Socket path is not a socket: {socket_path}")
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
                    probe.settimeout(1)
                    try:
                        probe.connect(socket_path)
                    except OSError as exc:
                        if exc.errno != errno.ECONNREFUSED:
                            raise
                        current = path.lstat()
                        if (current.st_dev, current.st_ino) != (existing.st_dev, existing.st_ino):
                            raise OSError(f"Socket changed during stale probe: {socket_path}")
                        path.unlink()
                    else:
                        raise OSError(f"Another bridge may own it: live socket {socket_path}")
            sock.bind(socket_path)
            os.chmod(socket_path, 0o600)
            sock.listen(8)  # Connections can queue while the agent initializes.
        return sock
    except Exception:
        sock.close()
        raise


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )

    if len(sys.argv) != 3:
        print(
            "usage: python -m serena_agent.bridge <project_path> <socket_path>",
            file=sys.stderr,
        )
        return 2

    project_path = str(Path(sys.argv[1]).resolve())
    socket_path = str(Path(sys.argv[2]).resolve())

    # v15-combined-verify: stash project_path so the post-edit test hook can
    # cd into the worktree.
    global _BRIDGE_PROJECT_PATH
    _BRIDGE_PROJECT_PATH = project_path

    if not Path(project_path).is_dir():
        log.error("project path %s does not exist", project_path)
        return 2

    try:
        sock = _listen_socket(socket_path)
    except OSError as exc:
        log.error("Cannot bind %s: %s", socket_path, exc)
        return 1

    t0 = time.time()
    log.info("starting SerenaAgent for %s", project_path)
    try:
        agent = _build_agent(project_path)
    except Exception:
        log.exception("agent init failed")
        sock.close()
        Path(socket_path).unlink(missing_ok=True)
        return 1
    log.info("SerenaAgent ready in %.2fs", time.time() - t0)

    # Restrict socket to the owning user.
    os.chmod(socket_path, 0o600)
    log.info("listening on %s", socket_path)

    # Ensure we exit on SIGTERM/SIGINT.
    keep_running = threading.Event()
    keep_running.set()

    def _sigterm(_signum, _frame):
        keep_running.clear()
        try:
            sock.close()
        except Exception:
            pass

    signal.signal(signal.SIGTERM, _sigterm)
    signal.signal(signal.SIGINT, _sigterm)

    try:
        while keep_running.is_set():
            try:
                conn, _addr = sock.accept()
            except OSError:
                break  # socket closed
            try:
                keep_going = _handle_connection(conn, agent)
            except (BrokenPipeError, ConnectionResetError, OSError) as e:
                log.warning("connection error (non-fatal): %s", e)
                continue
            if not keep_going:
                keep_running.clear()
                break
    finally:
        try:
            sock.close()
        except Exception:
            pass
        if Path(socket_path).exists():
            try:
                Path(socket_path).unlink()
            except Exception:
                pass
        try:
            agent.stop()
        except Exception:
            pass
        log.info("bridge exit")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
