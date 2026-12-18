"""Current tool namespace rejects retired names."""
from swelsp_core.runtime import run_tool


def test_retired_namespace_is_not_a_current_tool():
    result = run_tool("symcli_read_def", {})
    assert result.returncode == 2
    assert "unknown tool" in result.stderr
