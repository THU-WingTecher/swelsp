#!/usr/bin/env python3
"""PATH-shim enrichment for the opencode harness.

miniswe adapts `env.execute` in Python. opencode runs its own subprocesses, so there is no such seam: the
only hook point is PATH. Measured on a live opencode run, the interception
surface is

    rg    - opencode's built-in grep/glob tools shell out to ripgrep, and the
            grep tool uses `rg --json` (a structured event stream, not text)
    grep  - only when the agent writes one itself inside a shell command
    sh    - every shell tool call arrives as `sh -c "<command>"`

so `rg` (not `grep`) is the one that matters for search annotation, and `sh`
is the equivalent of miniswe's `env.execute` for trace enrichment.

Annotation itself lives in `swelsp_core.hooks.grep`, shared with the miniswe and
OpenHands harnesses on purpose — two harnesses that annotate differently
cannot be compared. This file is only the PATH-shim entry point.

Every failure path falls back to the unmodified output: enrichment may add
nothing, but it must never lose or corrupt what the real tool printed.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from swelsp_core.hooks.grep import (
    Annotator, annotate_rg_json, annotate_text, annotate_search,  # noqa: F401
    single_file_target as _single_file_target,  # noqa: F401
)
from swelsp_core.hooks.trace import (
    OC_TRACE_HINT as TRACE_HINT_RE,  # noqa: F401
    TRACE_CMD_RE, OPENCODE_TRACE, enrich_trace,
)
from swelsp_core.trace_client import analyze_trace


def _root() -> Path:
    return Path(os.environ.get("SWELSP_OC_WORKTREE") or os.getcwd())


def _diag(msg: str) -> None:
    """Self-diagnosis trail: without it, 'did the hook fire?' is guesswork.

    Off unless SWELSP_OC_ENRICH_LOG points somewhere; never raises.
    """
    path = os.environ.get("SWELSP_OC_ENRICH_LOG")
    if not path:
        return
    try:
        with open(path, "a") as fh:
            fh.write(msg.rstrip() + "\n")
    except Exception:
        pass


def trace_enrich(output: str, root: Path) -> str:
    """Append the analyze_trace frame table, same shape as miniswe's hook."""
    socket = os.environ.get("SERENA_SOCKET")
    call_bin = os.environ.get("SWELSP_SERENA_CALL")
    if not socket or not call_bin or not Path(call_bin).exists():
        return output
    try:
        return enrich_trace(
            output, command="", returncode=1, policy=OPENCODE_TRACE,
            worktree=str(root),
            analyze=lambda body: analyze_trace(body, socket, str(root), executable=call_bin),
        ).output
    except Exception:
        return output


def _run_capture(argv: list[str]) -> tuple[str, int]:
    proc = subprocess.run(argv, capture_output=True, text=True, errors="replace")
    return (proc.stdout or "") + (proc.stderr or ""), proc.returncode


def main(argv: list[str]) -> int:
    mode, real, *rest = argv[1], argv[2], *argv[3:]
    root = _root()

    if mode == "search":  # rg / grep
        if os.environ.get("SWELSP_OC_GREP_HOOK", "1") == "0":
            os.execv(real, [real, *rest])
        out, rc = _run_capture([real, *rest])
        before = out
        try:
            out = annotate_search(out, root, rest)
        except Exception as exc:
            _diag(f"search FAILED {type(exc).__name__}: {exc}")
        added = out.count("::") - before.count("::")
        # Text mode only: appending a plain-text line to `rg --json` output
        # would put a non-JSON line into a stream the caller parses line by
        # line. Measured in a smoke test: the footer vanished from the
        # model's view on a json=True search, i.e. it was being discarded (or
        # worse) downstream.
        if (added and "--json" not in rest
                and os.environ.get("SWELSP_OC_GREP_FOOTER", "1") != "0"):
            # 7% of annotated searches were followed by read_def; the
            # rest went to bash/read. A fact in the tool output moves the model
            # better than an instruction in the prompt.
            names = sorted({m.group(1) for m in re.finditer(r"::([\w/.$<>-]+):", out)})[:8]
            if names:
                out += ("\n[swelsp] " + str(len(names)) + " symbol(s) named above: "
                        + ", ".join(names)
                        + "\nRead them with swelsp_read_def(name_path_pattern=["
                        + ", ".join('"' + n + '"' for n in names[:3])
                        + "]) — do NOT open these files with read/cat.\n")
        _diag(f"search real={os.path.basename(real)} json={'--json' in rest} "
              f"root={root} bytes={len(before)}->{len(out)} "
              f"annotated={out.count('::') - before.count('::')} args={' '.join(rest)[:120]}")
        sys.stdout.write(out)
        return rc

    if mode == "shell":  # sh -c "<command>"
        cmd = rest[rest.index("-c") + 1] if "-c" in rest and len(rest) > rest.index("-c") + 1 else ""
        # Only buffer commands that can produce a traceback: everything else
        # keeps its native streaming behaviour (and zero overhead).
        if (os.environ.get("SWELSP_OC_TRACE_HOOK", "1") == "0"
                or not cmd or not TRACE_CMD_RE.search(cmd)):
            os.execv(real, [real, *rest])
        out, rc = _run_capture([real, *rest])
        before_len = len(out)
        if rc != 0:
            try:
                out = trace_enrich(out, root)
            except Exception as exc:
                _diag(f"trace FAILED {type(exc).__name__}: {exc}")
        # "did THIS call add the frame table", not "does the text contain one":
        # a nested shell carries an inner enrichment through and would make a
        # pure passthrough look like a hit.
        _diag(f"shell rc={rc} bytes={before_len}->{len(out)} "
              f"enriched={len(out) != before_len} cmd={cmd[:120]}")
        sys.stdout.write(out)
        return rc

    os.execv(real, [real, *rest])
    return 0  # unreachable


if __name__ == "__main__":
    sys.exit(main(sys.argv))
