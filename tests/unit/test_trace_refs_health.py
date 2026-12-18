"""Trace refs failures must survive partial enrichment and reach run metrics."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from serena_agent import operators

from swelsp_core.adapters.miniswe import hooks as pilot
import subprocess



class Agent:
    def __init__(self, response):
        self.response = response

    def get_tool_by_name(self, name):
        assert name == "find_referencing_symbols"
        return self

    def apply_ex(self, *, name_path, relative_path):
        assert relative_path == "sample.py"
        assert name_path == "target"
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


@pytest.mark.parametrize("response", [RuntimeError("LS down"), "Error executing tool: TypeError", "{bad json", "[]"])
def test_failed_refs_count_once_and_preserve_frames(response, monkeypatch):
    lines = operators._frame_refs_lines(Agent(response), "target", "sample.py")
    assert "[trace_refs_failed]" in "\n".join(lines)
    enriched = "TRACE FRAMES\nsample.py:2 target\n" + "\n".join(lines * 2)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=enriched))
    class Inner:
        def execute(self, *a, **kw):
            return {"returncode": 1, "output": "Traceback (most recent call last):\nValueError: bad"}
    wrapper = pilot.TraceAutoEnrichEnv(Inner(), "/tmp/unused.sock", "/tmp/project", "fixture")
    result = wrapper.execute({"tool_name": "bash", "command": "pytest"})
    assert wrapper.auto_trace_failed == 1
    assert wrapper.auto_trace_fired == 1
    assert "ValueError: bad" in result["output"]
    assert "sample.py:2 target" in result["output"]


@pytest.mark.parametrize("response", ["{}", "Reference lookup fallback: no usage references\nNone reported.", "Reference lookup fallback: target not found\nMissing."])
def test_valid_empty_or_unresolved_refs_are_not_failures(response):
    lines = operators._frame_refs_lines(Agent(response), "target", "sample.py")
    assert "[trace_refs_failed]" not in "\n".join(lines)


def test_refs_render_actual_caller():
    result = json.dumps({"tests/test_sample.py": {"Function": [{"name_path": "test_caller", "body_location": {"start_line": 4}}]}})
    lines = operators._frame_refs_lines(Agent(result), "target", "sample.py")
    assert "tests/test_sample.py:5 test_caller" in "\n".join(lines)


@pytest.mark.parametrize("enriched", [
    "TRACE FRAMES\nsample.py:2 target\n  refs:     0 callers",
    "TRACE FRAMES\nsample.py:2 target\n  refs:     1 caller (top 1 shown):\n      tests/test_sample.py:5 test_caller",
    'TRACE FRAMES\nsample.py:2 target\n      literal = "[trace_refs_failed]"',
])
def test_healthy_trace_and_quoted_marker_do_not_count_failure(enriched, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=enriched))
    class Inner:
        def execute(self, *a, **kw):
            return {"returncode": 1, "output": "Traceback (most recent call last):\nValueError: bad"}
    wrapper = pilot.TraceAutoEnrichEnv(Inner(), "/tmp/unused.sock", "/tmp/project", "fixture")
    result = wrapper.execute({"tool_name": "bash", "command": "pytest"})
    assert wrapper.auto_trace_failed == 0
    assert wrapper.auto_trace_fired == 1
    assert enriched in result["output"]
