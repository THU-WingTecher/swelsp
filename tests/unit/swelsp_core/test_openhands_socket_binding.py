"""Socket and repository binding must survive a thread switch.

Failure mode: the binding lived in a thread-local, while the SDK calls tools on
an **executor thread**, where the value set by the conversation thread is
empty. Calls then lost SERENA_SOCKET and silently fell back to the non-LSP
path. These tests therefore call the executor from **another thread**.
"""
import socket
import sys
import tempfile
import threading
from pathlib import Path

import pytest

pytest.importorskip("openhands.sdk")
from swelsp_core.adapters.openhands import tools as tools_mod


class _FakeWorkspace:
    def __init__(self, working_dir):
        self.working_dir = str(working_dir)


class _FakeConvState:
    def __init__(self, working_dir):
        self.workspace = _FakeWorkspace(working_dir)


@pytest.fixture()
def repo(tmp_path):
    (tmp_path / "mod.py").write_text("def f():\n    return 1\n")
    return tmp_path


def _captured_env(monkeypatch, tool, action):
    """Call the executor on another thread and capture the env that run_tool sees."""
    seen = {}

    class _Result:
        text = "ok"

    def fake_run_tool(name, args):
        import os
        seen['cwd'] = os.environ.get("SERENA_CWD")
        seen['socket'] = os.environ.get("SERENA_SOCKET")
        return _Result()

    monkeypatch.setattr(tools_mod, "run_tool", fake_run_tool)
    box = {}

    def worker():
        box['obs'] = tool.executor(action)

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    return seen, box['obs']


def test_socket_survives_a_different_executor_thread(repo, monkeypatch):
    # A short temporary path also stays below the AF_UNIX path-length limit.
    with tempfile.TemporaryDirectory(prefix="oh-sock-") as directory:
        socket_path = str(Path(directory) / "bridge.sock")
        bridge = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            bridge.bind(socket_path)
            tools_mod.register_repo_socket(repo, socket_path)
            # Create tools on the main thread (conversation), call on another (SDK executor)
            tool = tools_mod.SwelspReadDefTool.create(_FakeConvState(repo))[0]
            action = tools_mod.ReadDefAction(name_path_pattern="f", relative_path="mod.py")
            seen, obs = _captured_env(monkeypatch, tool, action)
            assert seen['socket'] == socket_path, "socket lost across threads"
            assert seen['cwd'] == str(repo.resolve()), "repository path lost across threads"
            assert obs.output == "ok"
        finally:
            bridge.close()


def test_missing_socket_path_returns_before_running_tool(repo, monkeypatch):
    socket_path = str(repo / "missing.sock")
    assert not Path(socket_path).exists()
    tools_mod.register_repo_socket(repo, socket_path)
    tool = tools_mod.SwelspReadDefTool.create(_FakeConvState(repo))[0]
    action = tools_mod.ReadDefAction(name_path_pattern="f", relative_path="mod.py")
    seen, obs = _captured_env(monkeypatch, tool, action)
    assert seen == {}, "missing socket must not invoke run_tool"
    assert "bridge socket missing" in obs.output


def test_old_shape_really_did_lose_the_socket(repo, monkeypatch):
    """Counter-check: the old shape (thread-local only, no executor binding) does lose it.

    Without this, the cross-thread test above would not prove anything.
    """
    monkeypatch.setattr(tools_mod, "_repo_sockets", {})   # disable the per-repository fallback
    monkeypatch.delenv("SERENA_SOCKET", raising=False)
    tools_mod.bind_repo(repo, "/tmp/only-in-this-thread.sock")
    assert tools_mod.resolve_binding()[1] == "/tmp/only-in-this-thread.sock"  # present on this thread

    box = {}

    def worker():
        box['socket'] = tools_mod.resolve_binding()[1]

    t = threading.Thread(target=worker)
    t.start(); t.join()
    assert box['socket'] == "", "thread-local should be empty on another thread, or this test is meaningless"

    # while the binding on the executor instance survives the thread switch
    tools_mod.register_repo_socket(repo, "/tmp/sock-bound.sock")
    tool = tools_mod.SwelspFindRefsTool.create(_FakeConvState(repo))[0]
    assert tool.executor.socket == "/tmp/sock-bound.sock"
    assert tool.executor.repo == str(repo.resolve())


def test_missing_socket_is_counted_not_silent(tmp_path, monkeypatch, capsys):
    """A missing socket must be reported loudly instead of degrading silently."""
    monkeypatch.delenv("SERENA_SOCKET", raising=False)
    monkeypatch.setattr(tools_mod, "_repo_sockets", {})
    monkeypatch.setattr(tools_mod._binding, "repo", "", raising=False)
    monkeypatch.setattr(tools_mod._binding, "socket", "", raising=False)
    before = tools_mod.socketless_calls
    repo, socket = tools_mod.resolve_binding(str(tmp_path))
    assert socket == ""
    assert tools_mod.socketless_calls == before + 1
    assert "has no socket" in capsys.readouterr().out


def test_two_repos_do_not_bleed_across_conversations(tmp_path):
    """Thread pools reuse threads: repository A's binding must not follow into repository B."""
    a, b = tmp_path / "a", tmp_path / "b"
    for d in (a, b):
        d.mkdir()
    tools_mod.register_repo_socket(a, "/tmp/sock-a.sock")
    tools_mod.register_repo_socket(b, "/tmp/sock-b.sock")
    ta = tools_mod.SwelspGetCodeOverviewTool.create(_FakeConvState(a))[0]
    tb = tools_mod.SwelspGetCodeOverviewTool.create(_FakeConvState(b))[0]
    assert (ta.executor.repo, ta.executor.socket) == (str(a.resolve()), "/tmp/sock-a.sock")
    assert (tb.executor.repo, tb.executor.socket) == (str(b.resolve()), "/tmp/sock-b.sock")
