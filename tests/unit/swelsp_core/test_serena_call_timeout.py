"""per-call serena 超时的 env 旋钮。

大 Java 仓的 jdtls 首次建索引实测 1029-1154s(lucene),期间每个语义调用都会
撞死默认的 90s 上限。默认值必须保持 90s 不变(不影响既有实验),只有显式设置
SWELSP_SERENA_CALL_TIMEOUT_S 时才抬高。
"""
from swelsp_core import runtime


def test_default_stays_90_so_existing_runs_are_unchanged(monkeypatch):
    monkeypatch.delenv("SWELSP_SERENA_CALL_TIMEOUT_S", raising=False)
    assert runtime._call_timeout_default() == 90


def test_env_knob_raises_it(monkeypatch):
    monkeypatch.setenv("SWELSP_SERENA_CALL_TIMEOUT_S", "1200")
    assert runtime._call_timeout_default() == 1200


def test_garbage_falls_back_to_default(monkeypatch):
    monkeypatch.setenv("SWELSP_SERENA_CALL_TIMEOUT_S", "not-a-number")
    assert runtime._call_timeout_default() == 90


def test_run_serena_uses_the_knob(monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen["timeout"] = kwargs.get("timeout")
        raise RuntimeError("stop here")

    monkeypatch.setenv("SWELSP_SERENA_CALL_TIMEOUT_S", "777")
    monkeypatch.setattr(runtime.subprocess, "run", fake_run)
    try:
        runtime._run_serena(["find-def", "X"])
    except Exception:
        pass
    assert seen["timeout"] == 777, "调用点没带上 env 里的超时"
