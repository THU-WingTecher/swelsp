"""Environment knob for the per-call Serena timeout.

On large Java repositories the first jdtls index takes about 20 minutes, and
every semantic call hits the default 90s limit meanwhile. The default must stay
90s; it rises only when SWELSP_SERENA_CALL_TIMEOUT_S is set explicitly.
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
    assert seen["timeout"] == 777, "the call site did not pass the timeout from the environment"
