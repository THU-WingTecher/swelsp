import importlib.util
from pathlib import Path
from types import SimpleNamespace
import pytest


def load():
    pytest.importorskip('tenacity')
    path=Path(__file__).resolve().parents[2]/'vendor/mini-swe-agent/src/minisweagent/models/utils/retry.py'
    spec=importlib.util.spec_from_file_location('retry_t2111',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def test_retry_after_and_long_cooldown():
    module=load()
    class Error(Exception):
        response=SimpleNamespace(headers={'Retry-After':'17'})
    error=Error()
    state=SimpleNamespace(outcome=SimpleNamespace(exception=lambda:error))
    assert module.wait_retry_after(state)==17
    error.response.headers['Retry-After']='70'
    with pytest.raises(Error):module.wait_retry_after(state)
