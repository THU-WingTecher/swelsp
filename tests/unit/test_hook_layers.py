"""Behavior at hook/adapter boundaries, without model or bridge requests."""
import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from swelsp_core.adapters.miniswe.hooks import GrepEnrichEnv, TraceAutoEnrichEnv
from swelsp_core.adapters import opencode_hooks
from swelsp_core.hooks.grep import annotate_search
from swelsp_core.hooks.trace import MSE_TRACE, OPENCODE_TRACE, enrich_trace
from swelsp_core import trace_client


@pytest.mark.parametrize("policy,tail,mapped", [(MSE_TRACE, 20000, True), (OPENCODE_TRACE, 8000, False)])
def test_trace_tail_and_path_mapping_preserve_each_arm(policy, tail, mapped):
    seen = []
    original = "x" * 21000 + "\nAssertionError /testbed/mod.py"
    result = enrich_trace(
        original, command="pytest", returncode=1, policy=policy, worktree="/repo",
        analyze=lambda body: (seen.append(body) or 0, "TRACE FRAMES\nframe"),
    )
    expected = original[-tail:]
    if mapped:
        expected = expected.replace("/testbed/", "/repo/")
    assert seen == [expected]
    assert result.fired and not result.failed
    assert result.output.startswith(original + "\n\nAUTO TRACE ANALYSIS")


@pytest.mark.parametrize("output,command,rc,tool", [
    ("AssertionError", "pytest", 0, "bash"),
    ("AssertionError", "pytest", None, "bash"),
    ("AssertionError", "pytest", 1, "read_def"),
    ("AssertionError", "analyze_trace", 1, "bash"),
    ("AssertionError\nTRACE FRAMES", "pytest", 1, "bash"),
    ("ordinary error", "false", 1, "bash"),
])
def test_mse_trace_skips_without_calling_backend(output, command, rc, tool):
    def unexpected(body):
        pytest.fail("backend must not be called")
    result = enrich_trace(output, command=command, returncode=rc, tool_name=tool,
                          policy=MSE_TRACE, worktree="/repo", analyze=unexpected)
    assert result.output == output
    assert not result.fired and not result.failed


def test_mse_trace_timeout_preserves_observation_and_counts_failure(monkeypatch):
    import swelsp_core.adapters.miniswe.hooks as adapter
    original = {"output": "AssertionError", "returncode": 1, "extra": 42}
    def fail(*args, **kwargs):
        raise TimeoutError("fixture")
    monkeypatch.setattr(adapter, "analyze_trace", fail)
    wrapper = TraceAutoEnrichEnv(SimpleNamespace(execute=lambda *a, **k: original),
                                "/unused.sock", "/repo", "fixture")
    result = wrapper.execute({"command": "pytest"})
    assert result is original
    assert result == {"output": "AssertionError", "returncode": 1, "extra": 42}
    assert wrapper.auto_trace_failed == 1 and wrapper.auto_trace_fired == 0
    assert wrapper.hook_calls == 1 and wrapper.hook_s >= 0


def test_grep_adapter_preserves_other_tools_and_returncode(tmp_path):
    (tmp_path / "mod.py").write_text("def target():\n    return 1\n")
    original = {"output": "mod.py:2:    return 1\n", "returncode": 7}
    wrapper = GrepEnrichEnv(SimpleNamespace(execute=lambda *a, **k: dict(original)), tmp_path, "fixture")
    assert wrapper.execute({"tool_name": "read_def", "command": "grep -n return mod.py"}) == original
    result = wrapper.execute({"command": "grep -n return mod.py"})
    assert result["returncode"] == 7
    assert "::target:" in result["output"]
    assert wrapper.grep_enrich_fired == 1 and wrapper.grep_enrich_failed == 0
    assert wrapper.hook_calls == 2


def test_single_file_search_keeps_filename_omitted(tmp_path):
    (tmp_path / "mod.py").write_text("def target():\n    return 1\n")
    assert annotate_search("2:    return 1\n", tmp_path, ["-n", "return", "mod.py"]) == "2::target:    return 1\n"


def test_opencode_trace_uses_same_frame_rendering_and_falls_back(tmp_path, monkeypatch):
    executable = tmp_path / "serena-call"
    executable.touch()
    monkeypatch.setenv("SERENA_SOCKET", "/fixture.sock")
    monkeypatch.setenv("SWELSP_SERENA_CALL", str(executable))
    monkeypatch.setattr(opencode_hooks, "analyze_trace", lambda *a, **k: (0, "TRACE FRAMES\nframe"))
    original = "AssertionError"
    assert opencode_hooks.trace_enrich(original, tmp_path) == (
        original + "\n\nAUTO TRACE ANALYSIS (structured frame map of the failure above)\nTRACE FRAMES\nframe\n")
    monkeypatch.setattr(opencode_hooks, "analyze_trace", lambda *a, **k: (1, "TRACE FRAMES\nframe"))
    assert opencode_hooks.trace_enrich(original, tmp_path) == original


def test_trace_transport_is_independent_of_harness_and_preserves_env(monkeypatch):
    seen = {}
    def run(argv, **kwargs):
        seen.update(argv=argv, **kwargs)
        return SimpleNamespace(returncode=2, stdout="partial")
    monkeypatch.setattr(trace_client.subprocess, "run", run)
    monkeypatch.setenv("SERENA_CWD", "/previous")
    assert trace_client.analyze_trace("body", "/socket", "/repo", timeout=11) == (2, "partial")
    assert seen["argv"] == [str(Path(trace_client.__file__).resolve().parents[1] / "bin/serena-call"), "analyze_trace"]
    assert seen["input"] == "body" and seen["timeout"] == 11
    assert seen["env"]["SERENA_CWD"] == "/repo"
    assert trace_client.os.environ["SERENA_CWD"] == "/previous"


def test_hook_core_does_not_depend_on_adapters_or_agent_sdks():
    root = Path(__file__).resolve().parents[2] / "src/swelsp_core/hooks"
    forbidden = ("openhands", "minisweagent", "swelsp_core.adapters", "experiments", "subprocess")
    for path in root.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            modules = [n.name for n in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            assert not any(m == f or m.startswith(f + ".") for m in modules for f in forbidden), path


def test_legacy_enrich_instrumentation_reaches_symbol_parser(tmp_path, monkeypatch):
    from swelsp_core import enrich
    from swelsp_core.hooks import grep
    assert enrich is grep
    (tmp_path / "mod.py").write_text("def target():\n    return 1\n")
    calls = []
    def timed_parser(relative, path):
        calls.append(relative)
        return [SimpleNamespace(start_line=1, end_line=2, name_path="target")]
    monkeypatch.setattr(enrich, "structural_symbols_for_file", timed_parser)
    assert "::target:" in enrich.annotate_text("mod.py:2:return 1\n", tmp_path)
    assert calls == ["mod.py"]
