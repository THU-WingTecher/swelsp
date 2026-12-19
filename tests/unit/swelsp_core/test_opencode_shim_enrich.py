"""Annotation logic of the OpenCode PATH shim.

Covers the paths real runs take: the `rg --json` event stream of OpenCode's
built-in grep tool, grep text output written by the agent, and the rule that
output that cannot be annotated is returned unchanged.
"""
import json
import sys
from pathlib import Path

import pytest

from swelsp_core.adapters import opencode_hooks as enrich


@pytest.fixture()
def repo(tmp_path):
    (tmp_path / "mod.py").write_text(
        "class Calc:\n"
        "    def divide(self, a, b):\n"
        "        if b == 0:\n"
        "            raise ValueError('boom')\n"
        "        return a / b\n"
    )
    return tmp_path


def test_text_annotation_uses_the_miniswe_format(repo):
    out = enrich.annotate_text("./mod.py:4:            raise ValueError('boom')\n", repo)
    assert "./mod.py:4::Calc/divide:" in out


def test_rg_json_annotation_keeps_the_event_shape(repo):
    evt = {"type": "match", "data": {
        "path": {"text": "./mod.py"}, "line_number": 4,
        "lines": {"text": "            raise ValueError('boom')\n"},
        "submatches": [{"match": {"text": "boom"}, "start": 1, "end": 5}]}}
    out = enrich.annotate_rg_json(json.dumps(evt) + "\n", repo)
    parsed = json.loads(out.strip())
    assert parsed["type"] == "match"
    assert parsed["data"]["submatches"] == evt["data"]["submatches"], "event structure must be preserved"
    assert "::Calc/divide" in parsed["data"]["lines"]["text"]


def test_non_source_and_unknown_lines_pass_through(repo):
    text = "./README.md:10:maxBodyLength\n./mod.py:999:out of range\n"
    assert enrich.annotate_text(text, repo) == text


def test_rg_json_leaves_non_match_events_untouched(repo):
    line = json.dumps({"type": "begin", "data": {"path": {"text": "./mod.py"}}})
    assert enrich.annotate_rg_json(line + "\n", repo).strip() == line


def test_malformed_json_stream_is_returned_verbatim(repo):
    """rg output is not always complete JSON (truncation, binary notices); return it unchanged then."""
    text = '{"type":"match","data":{broken\n not json at all\n'
    assert enrich.annotate_rg_json(text, repo) == text


def test_trace_enrich_noop_without_a_bridge(repo, monkeypatch):
    monkeypatch.delenv("SERENA_SOCKET", raising=False)
    monkeypatch.delenv("SWELSP_SERENA_CALL", raising=False)
    out = "Traceback (most recent call last):\n  File 'x.py', line 1\n"
    assert enrich.trace_enrich(out, repo) == out
