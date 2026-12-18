"""Status snapshot: aggregate workspace state for reporting.

Summarizes running experiments, latest results, and workspace health.
"""
from __future__ import annotations

import json
from pathlib import Path


def snapshot(workspace: Path) -> dict:
    """Generate a status snapshot of the workspace."""
    results_dir = workspace / "results"
    runs = []
    if results_dir.exists():
        for summary in sorted(results_dir.rglob("summary.json")):
            try:
                s = json.loads(summary.read_text())
                runs.append({
                    "path": str(summary.parent.relative_to(workspace)),
                    "harness": s.get("harness"),
                    "arm": s.get("arm"),
                    "n": s.get("n"),
                    "n_patch": s.get("n_nonempty_patch"),
                    "tok_total": s.get("tok_total_sum"),
                })
            except Exception:
                pass

    tests_exist = (workspace / "tests" / "unit").exists()
    n_test_files = len(list((workspace / "tests").rglob("test_*.py"))) if tests_exist else 0

    return {
        "workspace": str(workspace),
        "git_initialized": (workspace / ".git").exists(),
        "n_runs": len(runs),
        "runs": runs,
        "n_test_files": n_test_files,
        "configs_present": (workspace / "configs" / "paths.toml").exists(),
    }
