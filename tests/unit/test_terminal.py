import io
from types import SimpleNamespace
import pytest
from swelsp_core import terminal


def setup(monkeypatch, payload='{}'):
    out, err = io.StringIO(), io.StringIO()
    monkeypatch.setattr(terminal.sys, 'stdin', io.StringIO(payload))
    monkeypatch.setattr(terminal.sys, 'stdout', out)
    monkeypatch.setattr(terminal.sys, 'stderr', err)
    return out, err


@pytest.mark.parametrize('code', [0, 1, 124])
def test_preserves_result_and_exit_code(monkeypatch, code):
    out, err = setup(monkeypatch, '{"relative_path":"a.py"}')
    def run(tool, args):
        assert tool == 'read_def' and args == {'relative_path': 'a.py'}
        return SimpleNamespace(stdout='def f():\n    pass\n', stderr='diagnostic', returncode=code)
    assert terminal.main(['read_def'], tool_runner=run) == code
    assert out.getvalue() == 'def f():\n    pass\n'
    assert 'diagnostic\n' in err.getvalue()
    assert f'exit {code}' in err.getvalue()
    assert ('DONE' if code == 0 else 'ERROR') in err.getvalue()
    assert '\x1b' not in err.getvalue()


@pytest.mark.parametrize('payload', ['bad', '[]', 'null'])
def test_bad_input_never_calls_backend(monkeypatch, payload):
    out, err = setup(monkeypatch, payload)
    def run(*args):
        pytest.fail('invalid arguments reached backend')
    assert terminal.main(['read_def'], tool_runner=run) == 2
    assert not out.getvalue()
    assert 'Invalid arguments' in err.getvalue()


def test_interruption_is_not_success(monkeypatch):
    _, err = setup(monkeypatch)
    def run(*args):
        raise KeyboardInterrupt
    assert terminal.main(['read_def'], tool_runner=run) == 130
    assert 'CANCELLED' in err.getvalue() and 'DONE' not in err.getvalue()


def test_empty_success_is_not_reported_as_matches(monkeypatch):
    _, err = setup(monkeypatch)
    assert terminal.main(['find_refs'], tool_runner=lambda *_: SimpleNamespace(stdout='', stderr='', returncode=0)) == 0
    assert '0 lines | 0 bytes' in err.getvalue()
    assert 'matches' not in err.getvalue()
