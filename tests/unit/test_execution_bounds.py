import importlib.util
from pathlib import Path
import subprocess
from types import SimpleNamespace
import sys
import logging
import pytest

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'vendor/mini-swe-agent/src'))
from minisweagent.environments.docker import DockerEnvironment,DockerEnvironmentConfig
from minisweagent.models.utils.retry import transient_transport_error


def environment():
    obj=object.__new__(DockerEnvironment)
    obj.config=DockerEnvironmentConfig(image='fixture',timeout=60)
    obj.container_id='owned-fixture'
    obj.logger=logging.getLogger('fixture')
    return obj


def test_timeout_bounds_daemon_side_command(monkeypatch):
    calls=[]
    def run(args,**kw):calls.append((args,kw));return SimpleNamespace(returncode=124,stdout='partial')
    monkeypatch.setattr('minisweagent.environments.docker.subprocess.run',run)
    result=environment().execute({'command':'sleep 100'},timeout=20)
    args,kw=calls[0]
    assert args[-7:]==['timeout','--signal=TERM','--kill-after=5s','20.0s','bash','-lc','sleep 100']
    assert kw['timeout']==30 and result['returncode']==124
    assert result['extra']['budget_s']==20


def test_client_timeout_exception_retained(monkeypatch):
    def run(args,**kw):raise subprocess.TimeoutExpired(args,kw['timeout'],output=b'partial')
    monkeypatch.setattr('minisweagent.environments.docker.subprocess.run',run)
    result=environment().execute({'command':'fixture'})
    assert result['extra']['exception_type']=='TimeoutExpired'
    assert result['extra']['category']=='docker_client_timeout' and result['output']=='partial'


def test_start_timeout_removes_only_attempt_name(monkeypatch):
    calls=[]
    def run(args,**kw):
        calls.append(args)
        if args[1]=='run':raise subprocess.TimeoutExpired(args,120)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr('minisweagent.environments.docker.subprocess.run',run)
    with pytest.raises(subprocess.TimeoutExpired):environment()._start_container()
    name=calls[0][calls[0].index('--name')+1]
    assert calls[1]==['docker','rm','-f',name]


def test_api_retries_transient_only():
    class HTTPError(Exception):
        def __init__(self,status): self.status_code=status
    assert transient_transport_error(HTTPError(500))
    assert transient_transport_error(HTTPError(429))
    assert not transient_transport_error(HTTPError(400))
    assert not transient_transport_error(ValueError('invalid config'))
    assert not transient_transport_error(HTTPError(500),[HTTPError])


def test_500_retry_is_bounded_and_deterministic_errors_stop(monkeypatch):
    import importlib
    mod=importlib.import_module('minisweagent.models.utils.retry')
    monkeypatch.setenv('MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT','2')
    monkeypatch.setattr(mod,'wait_retry_after',lambda state:0)
    class ServerError(Exception):status_code=500
    calls=[]
    for attempt in mod.retry(logger=logging.getLogger('fixture'),abort_exceptions=[]):
        with attempt:
            calls.append(1)
            if len(calls)==1:raise ServerError()
    assert len(calls)==2
    calls=[]
    with pytest.raises(ServerError):
        for attempt in mod.retry(logger=logging.getLogger('fixture'),abort_exceptions=[]):
            with attempt:calls.append(1);raise ServerError()
    assert len(calls)==2
    calls=[]
    with pytest.raises(ValueError):
        for attempt in mod.retry(logger=logging.getLogger('fixture'),abort_exceptions=[]):
            with attempt:calls.append(1);raise ValueError('bad configuration')
    assert len(calls)==1
