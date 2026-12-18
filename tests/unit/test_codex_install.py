import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest

from swelsp_core.adapters.codex import install
from swelsp_core.codex_hook import handle, TOOLS


def test_preserves_config_claude_and_reinstall(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, 'executable', '/an env/bin/python')
    directory = tmp_path / '.codex'
    directory.mkdir()
    original = '# user comment\nmodel = "custom"\n[mcp_servers.other]\ncommand = "keep"\n'
    (directory / 'config.toml').write_text(original)
    (directory / 'config.toml').chmod(0o640)
    user_hook = {'hooks': [{'type': 'command', 'command': 'echo keep'}]}
    (directory / 'hooks.json').write_text(json.dumps({'hooks': {'SessionStart': [user_hook]}}))
    (tmp_path / 'CLAUDE.md').write_text('keep Claude')
    install(tmp_path)
    first = [(directory / f).read_bytes() for f in ('config.toml', 'hooks.json')]
    install(tmp_path)
    assert first == [(directory / f).read_bytes() for f in ('config.toml', 'hooks.json')]
    assert first[0].startswith(original.encode())
    cfg = tomllib.loads(first[0].decode())
    assert cfg['model'] == 'custom'
    assert cfg['mcp_servers']['other']['command'] == 'keep'
    assert cfg['mcp_servers']['swelsp']['enabled_tools'] == list(TOOLS)
    assert cfg['mcp_servers']['swelsp']['args'][-1] == str(tmp_path)
    hooks = json.loads(first[1])['hooks']
    assert hooks['SessionStart'][0] == user_hook
    assert "'/an env/bin/python'" in hooks['SessionStart'][1]['hooks'][0]['command']
    assert (directory / 'config.toml.swelsp-backup').read_text() == original
    assert (directory / 'config.toml').stat().st_mode & 0o777 == 0o640
    assert (tmp_path / 'CLAUDE.md').read_text() == 'keep Claude'
    assert not (tmp_path / '.claude').exists()
    assert not (tmp_path / '.mcp.json').exists()


@pytest.mark.parametrize('config', [
    '[mcp_servers.swelsp]\ncommand="other"\n',
    '# swelsp:begin\n', '[features]\nhooks=false\n', 'invalid syntax!',
])
def test_conflicts_do_not_write(tmp_path, config):
    d = tmp_path / '.codex'
    d.mkdir()
    (d / 'config.toml').write_text(config)
    with pytest.raises(ValueError):
        install(tmp_path)
    assert (d / 'config.toml').read_text() == config
    assert not (d / 'hooks.json').exists()


def test_bad_hook_json_does_not_write_config(tmp_path):
    d = tmp_path / '.codex'
    d.mkdir()
    (d / 'hooks.json').write_text('invalid')
    with pytest.raises(ValueError):
        install(tmp_path)
    assert not (d / 'config.toml').exists()


def test_write_failure_rolls_back(tmp_path, monkeypatch):
    d = tmp_path / '.codex'
    d.mkdir()
    original = '# retain\n'
    (d / 'config.toml').write_text(original)
    replace = os.replace
    def fail(src, dst):
        if Path(dst).name == 'hooks.json':
            raise OSError('simulated')
        return replace(src, dst)
    monkeypatch.setattr(os, 'replace', fail)
    with pytest.raises(OSError, match='simulated'):
        install(tmp_path)
    assert (d / 'config.toml').read_text() == original
    assert not (d / 'hooks.json').exists()


def test_venv_change_updates_owned_hooks(tmp_path, monkeypatch):
    install(tmp_path)
    monkeypatch.setattr(sys, 'executable', '/new/python')
    install(tmp_path)
    hooks = json.loads((tmp_path / '.codex/hooks.json').read_text())['hooks']
    assert len(hooks['PreToolUse']) == 1
    assert hooks['PreToolUse'][0]['hooks'][0]['command'].startswith('/new/python ')


def test_actual_codex_bash_protocol_once_and_after_attempt(tmp_path, monkeypatch):
    monkeypatch.setenv('SWELSP_STATE_DIR', str(tmp_path / 'state'))
    common = {'cwd': str(tmp_path), 'session_id': 'codex-test'}
    start = {**common, 'hook_event_name': 'SessionStart', 'source': 'startup'}
    assert 'additionalContext' in handle(start)['hookSpecificOutput']
    bash = {**common, 'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
            'tool_input': {'command': 'rg foo src/'}}
    output = handle(bash)
    context = output['hookSpecificOutput']['additionalContext']
    assert 'mcp__swelsp__find_refs' in context
    assert 'preload' not in context
    assert set(output['hookSpecificOutput']) == {'hookEventName', 'additionalContext'}
    assert handle(bash) == {}
    handle({**start, 'source': 'resume'})
    assert handle(bash) == {}
    for name in TOOLS:
        handle(start)
        assert handle({**bash, 'tool_name': 'mcp__swelsp__' + name, 'tool_input': {}}) == {}
        assert handle(bash) == {}
    # Other servers with identically named tools do not silence SWELSP guidance.
    handle(start)
    handle({**bash, 'tool_name': 'mcp__other__read_def'})
    assert handle(bash)


def test_disabled_hook_and_malformed_stdin(tmp_path, monkeypatch):
    monkeypatch.setenv('SWELSP_CODEX_HOOK', 'off')
    assert handle({'hook_event_name': 'SessionStart'}) == {}
    p = subprocess.run([sys.executable, '-m', 'swelsp_core.codex_hook'], input='{broken',
                       text=True, capture_output=True)
    assert p.returncode == 0
    assert json.loads(p.stdout) == {}


def test_one_step_rejects_wrong_codex_before_creating_environment(tmp_path):
    binary = tmp_path / 'codex'
    binary.write_text('#!/bin/sh\necho codex-cli 0.177.3\n')
    binary.chmod(0o700)
    target = tmp_path / 'new-venv'
    script = Path(__file__).resolve().parents[2] / 'scripts/install_codex.py'
    result = subprocess.run(
        [sys.executable, str(script), '--project', str(tmp_path), '--venv', str(target)],
        env={**os.environ, 'PATH': str(tmp_path)}, capture_output=True, text=True,
    )
    assert result.returncode == 2
    assert 'Expected codex-cli 0.142.5' in result.stderr
    assert not target.exists()


@pytest.mark.parametrize('outdated', [False, True])
def test_installer_reuses_shared_pin_and_upgrades_old_serena(tmp_path, monkeypatch, outdated):
    import importlib

    scripts = Path(__file__).resolve().parents[2] / 'scripts'
    monkeypatch.syspath_prepend(str(scripts))
    installer = importlib.import_module('install_codex')
    shared = importlib.import_module('install_claude_code')
    assert installer.SERENA_REQUIREMENT == shared.SERENA_REQUIREMENT
    assert installer.installed_serena_commit is shared.installed_serena_commit
    venv = tmp_path / 'venv'
    venv.mkdir()
    (venv / 'pyvenv.cfg').touch()
    monkeypatch.setattr(sys, 'argv', ['install_codex.py', '--project', str(tmp_path), '--venv', str(venv)])
    monkeypatch.setattr(installer.shutil, 'which', lambda _: '/codex')
    monkeypatch.setattr(subprocess, 'check_output', lambda *a, **k: 'codex-cli 0.142.5\n')
    monkeypatch.setattr(installer, 'installed_serena_commit', lambda *a: 'old-commit' if outdated else shared.SERENA_COMMIT)
    calls = []
    monkeypatch.setattr(subprocess, 'run', lambda cmd, **kwargs: calls.append(cmd))
    installer.main()
    removals = [cmd for cmd in calls if 'uninstall' in cmd]
    assert bool(removals) == outdated
    installs = [cmd for cmd in calls if cmd[1:4] == ['-m', 'pip', 'install']]
    assert installs[0][-1] == shared.SERENA_REQUIREMENT
