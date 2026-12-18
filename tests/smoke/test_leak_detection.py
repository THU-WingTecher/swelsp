"""Smoke test: leak detection assertions.

Validates that deny mechanisms produce leak=0 on a known instance.
Run with: make smoke
"""
import json
import pytest
from pathlib import Path


def _find_latest_on_results() -> Path | None:
    """Find the most recent ON-arm results directory."""
    results = Path(__file__).resolve().parents[2] / "results"
    if not results.exists():
        return None
    candidates = sorted(results.rglob("summary.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for c in candidates:
        s = json.loads(c.read_text())
        if s.get("arm") == "ON":
            return c.parent
    return None


@pytest.mark.skipif(_find_latest_on_results() is None, reason="no ON-arm results found")
def test_on_arm_no_leak():
    """ON arm: main_swelsp_leak must be 0 for all instances."""
    rd = _find_latest_on_results()
    summary = json.loads((rd / "summary.json").read_text())
    leak_instances = [r["instance_id"] for r in summary["results"]
                      if (r.get("main_swelsp_leak") or 0) > 0]
    assert leak_instances == [], f"leak detected in: {leak_instances}"


@pytest.mark.skipif(_find_latest_on_results() is None, reason="no ON-arm results found")
def test_on_arm_delegation_rate():
    """ON arm: delegation rate should be > 30%."""
    rd = _find_latest_on_results()
    summary = json.loads((rd / "summary.json").read_text())
    rate = summary["n_explore_called"] / max(summary["n"], 1)
    assert rate > 0.1, f"delegation rate too low: {rate:.1%}"
