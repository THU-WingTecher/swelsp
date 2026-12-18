"""socket/仓库绑定必须跨线程有效(SWE-QA socket 缺失问题)。

失效形态:绑定放在 thread-local,而 SDK 在**执行器线程**里调工具 —— 建对话的
线程里设的值在那边是空的。实测 v4-flash 72 次语义调用 64 次拿不到
SERENA_SOCKET、v4-pro 56/58 次失败,而工具照样返回"结果"(退化成无 LSP 路径),
一处报错都没有。所以这里专门从**另一个线程**调执行器。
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
    """在另一个线程里调执行器,把 run_tool 看到的 env 抓出来。"""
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
            # 建工具在主线程(模拟建对话),调用在别的线程(模拟 SDK 执行器)
            tool = tools_mod.SwelspReadDefTool.create(_FakeConvState(repo))[0]
            action = tools_mod.ReadDefAction(name_path_pattern="f", relative_path="mod.py")
            seen, obs = _captured_env(monkeypatch, tool, action)
            assert seen['socket'] == socket_path, "跨线程后 socket 丢了"
            assert seen['cwd'] == str(repo.resolve()), "跨线程后仓库路径丢了"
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
    """反向断言:旧形态(执行器不带绑定,只靠 thread-local)跨线程确实会丢。

    没有这条,上面那个"跨线程还在"的测试就无法证明它拦得住什么。
    """
    monkeypatch.setattr(tools_mod, "_repo_sockets", {})   # 关掉按仓库回查这级兜底
    monkeypatch.delenv("SERENA_SOCKET", raising=False)
    tools_mod.bind_repo(repo, "/tmp/only-in-this-thread.sock")
    assert tools_mod.resolve_binding()[1] == "/tmp/only-in-this-thread.sock"  # 本线程有

    box = {}

    def worker():
        box['socket'] = tools_mod.resolve_binding()[1]

    t = threading.Thread(target=worker)
    t.start(); t.join()
    assert box['socket'] == "", "thread-local 在别的线程本该是空的,否则这个测试没有意义"

    # 而挂在执行器实例上的绑定,换线程也不丢
    tools_mod.register_repo_socket(repo, "/tmp/sock-bound.sock")
    tool = tools_mod.SwelspFindRefsTool.create(_FakeConvState(repo))[0]
    assert tool.executor.socket == "/tmp/sock-bound.sock"
    assert tool.executor.repo == str(repo.resolve())


def test_missing_socket_is_counted_not_silent(tmp_path, monkeypatch, capsys):
    """没有 socket 时必须喊出来:静默退化过一次,代价是两批实验的数据不可信。"""
    monkeypatch.delenv("SERENA_SOCKET", raising=False)
    monkeypatch.setattr(tools_mod, "_repo_sockets", {})
    monkeypatch.setattr(tools_mod._binding, "repo", "", raising=False)
    monkeypatch.setattr(tools_mod._binding, "socket", "", raising=False)
    before = tools_mod.socketless_calls
    repo, socket = tools_mod.resolve_binding(str(tmp_path))
    assert socket == ""
    assert tools_mod.socketless_calls == before + 1
    assert "没有 socket" in capsys.readouterr().out


def test_two_repos_do_not_bleed_across_conversations(tmp_path):
    """线程池会复用线程:A 仓库的绑定不能跟到 B 仓库的题上。"""
    a, b = tmp_path / "a", tmp_path / "b"
    for d in (a, b):
        d.mkdir()
    tools_mod.register_repo_socket(a, "/tmp/sock-a.sock")
    tools_mod.register_repo_socket(b, "/tmp/sock-b.sock")
    ta = tools_mod.SwelspGetCodeOverviewTool.create(_FakeConvState(a))[0]
    tb = tools_mod.SwelspGetCodeOverviewTool.create(_FakeConvState(b))[0]
    assert (ta.executor.repo, ta.executor.socket) == (str(a.resolve()), "/tmp/sock-a.sock")
    assert (tb.executor.repo, tb.executor.socket) == (str(b.resolve()), "/tmp/sock-b.sock")
