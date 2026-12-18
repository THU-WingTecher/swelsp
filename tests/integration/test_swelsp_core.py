"""Exercise real navigation tools against an isolated Python project and bridge."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import tomllib

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def bridge_project(tmp_path_factory):
    project = tmp_path_factory.mktemp("navigation")
    (project / "sample.py").write_text(
        "def integration_target(value):\n"
        "    return value + 731\n\n"
        "def integration_caller():\n"
        "    return integration_target(9)\n"
    )
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    config = tomllib.loads((ROOT / "configs/paths.toml").read_text())
    # Match the launcher's configured interpreter, while pinning source to this checkout.
    serena_python = os.environ.get("SERENA_PY") or config["venvs"]["serena_python"]
    if not Path(serena_python).is_absolute():
        serena_python = str(ROOT / serena_python)
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "src"), str(ROOT / "vendor/serena-fork/src")])
    env["SERENA_CWD"] = str(project)
    log_path = project / "bridge.log"
    with tempfile.TemporaryDirectory(prefix="integration-sock-") as directory:
        env["SERENA_SOCKET"] = str(Path(directory) / "bridge.sock")
        with log_path.open("w") as log:
            proc = subprocess.Popen(
                [serena_python, "-m", "serena_agent.bridge", str(project), env["SERENA_SOCKET"]],
                env=env, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
            )
            try:
                deadline = time.monotonic() + 60
                while not Path(env["SERENA_SOCKET"]).is_socket():
                    assert proc.poll() is None, log_path.read_text()
                    assert time.monotonic() < deadline, log_path.read_text()
                    time.sleep(0.2)
                yield project, env
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)


def call_tool(bridge_project, name, args):
    project, env = bridge_project
    result = subprocess.run(
        [sys.executable, "-m", "swelsp_core.cli", "call", name],
        input=json.dumps(args), env=env, cwd=project,
        capture_output=True, text=True, timeout=90,
    )
    print(f"{name}:\n{result.stdout}\n{result.stderr}")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip(), "tool returned no content"
    for marker in ("not initialized", "failed to start", "timed out", "fallback", "unavailable"):
        assert marker not in result.stdout.lower(), result.stdout
    return result.stdout


def test_swelsp_core_available(bridge_project):
    project, env = bridge_project
    result = subprocess.run(
        [sys.executable, "-m", "swelsp_core.cli", "find-def",
         "--symbol", "integration_target", "--cwd", str(project),
         "--relative-path", "sample.py", "--max-chars", "2000"],
        env=env, cwd=project, capture_output=True, text=True, timeout=90,
    )
    print(f"find-def health:\n{result.stdout}\n{result.stderr}")
    assert result.returncode == 0, result.stderr
    assert "return value + 731" in result.stdout
    output = call_tool(bridge_project, "read_def", {
        "name_path_pattern": "integration_target", "relative_path": "sample.py"})
    assert "def integration_target(value):" in output
    assert "return value + 731" in output


def test_get_code_overview(bridge_project):
    output = call_tool(bridge_project, "get_code_overview", {"relative_path": "sample.py"})
    assert "integration_target" in output
    assert "integration_caller" in output


def test_find_symbol_references(bridge_project):
    output = call_tool(bridge_project, "find_refs", {"name_path": "integration_target"})
    assert "sample.py" in output
    assert "integration_caller" in output
    assert "integration_target(9)" in output


def test_internal_trace_and_test_discovery_refs(tmp_path):
    """Exercise all three internal callers with the actual pinned Serena fork."""
    project = tmp_path / "refs_project"
    project.mkdir()
    (project / "sample.py").write_text("def target(value):\n    return value + 731\n")
    (project / "test_sample.py").write_text(
        "from sample import target\n\ndef test_caller():\n    assert target(9) == 740\n")
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    config = tomllib.loads((ROOT / "configs/paths.toml").read_text())
    python = os.environ.get("SERENA_PY") or config["venvs"]["serena_python"]
    if not Path(python).is_absolute():
        python = str(ROOT / python)
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "src"), str(ROOT / "vendor/serena-fork/src")])
    env.update(MSWEA_TRACE_FRAME_SYMBOLS="1", MSWEA_TRACE_FRAME_REFS="1", MSWEA_TRACE_FRAME_REFS_TOPN="3")
    code = '''
import json, sys
from serena_agent.bridge import _build_agent, _discover_referencing_tests, _bfs_query_refs
from serena_agent.operators import _frame_refs_lines, analyze_trace
agent = _build_agent(sys.argv[1])
try:
    lines = _frame_refs_lines(agent, "target", "sample.py")
    print("TRACE REFS", lines)
    assert any("test_sample.py" in line and "test_caller" in line for line in lines), lines
    tests = _discover_referencing_tests(agent, {"name_path": "target", "relative_path": "sample.py"})
    print("DISCOVER", tests)
    assert ("test_sample.py", "test_caller") in tests, tests
    refs = _bfs_query_refs(agent, "target", "sample.py")
    print("BFS", json.dumps(refs))
    assert "test_caller" in json.dumps(refs.get("test_sample.py")), refs
    trace = analyze_trace(agent, body='Traceback (most recent call last):\\n  File "sample.py", line 2, in target\\nValueError: fixture\\n')
    print("TRACE", trace)
    assert "test_caller" in trace and "test_sample.py" in trace, trace
    assert "[trace_refs_failed]" not in trace, trace
finally:
    agent.on_shutdown()
'''
    result = subprocess.run([python, "-c", code, str(project)], env=env, cwd=ROOT,
                            capture_output=True, text=True, timeout=90)
    print(result.stdout)
    assert result.returncode == 0, result.stdout + result.stderr


def test_strict_warmup_real_symbols(bridge_project):
    from serena_agent.warmup import probe
    project, env = bridge_project
    ready, diagnostic = probe(env["SERENA_SOCKET"], "sample.py")
    assert ready, diagnostic
    ready, diagnostic = probe(env["SERENA_SOCKET"], "missing.py")
    assert not ready, diagnostic
