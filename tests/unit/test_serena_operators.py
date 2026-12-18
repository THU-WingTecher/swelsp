from types import SimpleNamespace

from serena_agent import operators


class _FakeAgent:
    def __init__(self, project_root):
        self._project = SimpleNamespace(project_root=str(project_root))

    def get_active_project_or_raise(self):
        return self._project


def test_analyze_trace_suggests_supported_tool_calls(tmp_path):
    test_file = tmp_path / "tests" / "test_sample.py"
    test_file.parent.mkdir()
    test_file.write_text(
        "def test_sample():\n"
        "    helper()\n\n"
        "def helper():\n"
        "    raise AssertionError('boom')\n"
    )
    body = (
        "Traceback (most recent call last):\n"
        f"  File \"{test_file}\", line 2, in test_sample\n"
        "    helper()\n"
        f"  File \"{test_file}\", line 5, in helper\n"
        "    raise AssertionError('boom')\n"
        "AssertionError: boom\n"
    )

    out = operators.analyze_trace(_FakeAgent(tmp_path), body)

    assert "serena-call analyze_code" not in out
    assert "analyze_code" not in out
    assert "read_def(relative_path=" in out
    assert "find_symbol(name_path_pattern=" in out
    assert "get_code_overview(relative_path=" in out
