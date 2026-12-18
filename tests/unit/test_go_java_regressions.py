import runpy
from pathlib import Path
from unittest.mock import Mock

import pytest
from swelsp_core import runtime


def test_outline_new_and_legacy():
    outline = {"Struct": [{"name": "Group", "detail": "struct", "children": {
        "Method": [{"name": "Handle", "detail": "func()"}]}}],
        "Method": [{"name": "handle", "detail": "func()"}]}
    assert runtime._flatten_outline_names(outline) == [
        ("Group", "Struct"), ("Group/Handle", "Method"), ("handle", "Method")]
    assert runtime._flatten_outline_names({"Method": ["handle"]}) == [("handle", "Method")]


def test_case_sensitive_candidate_matching(monkeypatch):
    monkeypatch.setattr(runtime, "_read_def_outline_candidates", lambda _: [
        ("Handle", "Method"), ("handle", "Method")])
    assert runtime._candidate_fallback_patterns("Group/handle", "file.java") == ["handle"]
    assert runtime._candidate_match_score("Group/HANDLE", "handle") == 0


def test_timeout_is_not_missing_bridge(monkeypatch, capsys, tmp_path):
    module = runpy.run_path(str(Path(runtime.__file__).parents[1] / "bin/serena-call"))
    sock = Mock()
    sock.recv.side_effect = TimeoutError("timed out")
    monkeypatch.setattr(module["socket"], "socket", lambda *args: sock)
    with pytest.raises(module["BridgeError"]) as error:
        module["_send"]("ignored", {})
    assert error.value.category == "response_timeout"
    assert "initializing" in str(error.value)
    socket_path = tmp_path / "socket"
    socket_path.touch()
    monkeypatch.setenv("SERENA_SOCKET", str(socket_path))
    monkeypatch.setattr(module["sys"], "argv", ["serena-call", "find_symbol"])
    assert module["main"]() != 0
    output = capsys.readouterr().err
    assert "initializing" in output
    assert "Bridge not running" not in output
    sock.close.assert_called()
