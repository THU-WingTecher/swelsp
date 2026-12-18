import io
import json
from pathlib import Path
import sys

import pytest

from swelsp_core.adapters.claude_code import install
from swelsp_core import mcp_server
from swelsp_core.runtime import ToolResult


def test_install_preserves_existing_config_and_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, 'executable', '/an env/bin/python')
    old = {'mcpServers': {'other': {'command': 'other'}}}
    settings = {'permissions': {'deny': ['Bash(rm *)']}, 'hooks': {'SessionStart': [{'hooks': [{'type': 'command', 'command': 'echo original'}]}]}}
    (tmp_path/'.mcp.json').write_text(json.dumps(old))
    (tmp_path/'.claude').mkdir()
    (tmp_path/'.claude/settings.local.json').write_text(json.dumps(settings))
    install(tmp_path)
    first = [(tmp_path/p).read_bytes() for p in ('.mcp.json', '.claude/settings.local.json')]
    install(tmp_path)
    assert first == [(tmp_path/p).read_bytes() for p in ('.mcp.json', '.claude/settings.local.json')]
    config = json.loads(first[0]); current = json.loads(first[1])
    assert config['mcpServers']['other'] == old['mcpServers']['other']
    assert config['mcpServers']['swelsp']['args'][-1] == str(tmp_path)
    assert config['mcpServers']['swelsp']['alwaysLoad'] is True
    assert current['permissions'] == settings['permissions']
    assert current['hooks']['SessionStart'][0] == settings['hooks']['SessionStart'][0]
    assert "'/an env/bin/python'" in current['hooks']['SessionStart'][1]['hooks'][0]['command']
    assert json.loads((tmp_path/'.mcp.json.swelsp-backup').read_text()) == old


def test_conflict_leaves_both_files_unchanged(tmp_path):
    original = '{"mcpServers":{"swelsp":{"command":"mine"}}}'
    (tmp_path/'.mcp.json').write_text(original)
    with pytest.raises(ValueError, match='differs'):
        install(tmp_path)
    assert (tmp_path/'.mcp.json').read_text() == original
    assert not (tmp_path/'.claude').exists()


def test_invalid_settings_does_not_write_mcp(tmp_path):
    (tmp_path/'.claude').mkdir()
    (tmp_path/'.claude/settings.local.json').write_text('bad json')
    with pytest.raises(ValueError):
        install(tmp_path)
    assert not (tmp_path/'.mcp.json').exists()


def test_mcp_discovery_does_not_start_backend_and_errors_are_tool_errors(monkeypatch):
    calls=[]
    def backend(tool, args):
        calls.append(tool)
        return ToolResult(returncode=1, stderr='backend unavailable')
    messages=[{'id':1,'method':'initialize'},{'id':2,'method':'tools/list'},
              {'id':3,'method':'tools/call','params':{'name':'read_def','arguments':{}}}]
    monkeypatch.setattr(sys,'stdin',io.StringIO('\n'.join(map(json.dumps,messages))))
    out=io.StringIO();monkeypatch.setattr(sys,'stdout',out)
    mcp_server.main(tool_runner=backend)
    results=[json.loads(s) for s in out.getvalue().splitlines()]
    assert calls == ['read_def']
    assert len(results[1]['result']['tools']) == 3
    assert results[2]['result']['isError'] is True
    assert 'backend unavailable' in results[2]['result']['content'][0]['text']


def test_second_write_failure_rolls_back_first(tmp_path, monkeypatch):
    import os
    original = '{"mcpServers":{"other":{"command":"keep"}}}'
    (tmp_path/'.mcp.json').write_text(original)
    replace = os.replace
    def fail_settings(src, dst):
        if Path(dst).name == 'settings.local.json':
            raise OSError('simulated write failure')
        return replace(src, dst)
    monkeypatch.setattr(os, 'replace', fail_settings)
    with pytest.raises(OSError, match='simulated'):
        install(tmp_path)
    assert (tmp_path/'.mcp.json').read_text() == original
    assert not (tmp_path/'.claude/settings.local.json').exists()


def test_document_preserved_and_markers_validated(tmp_path):
    doc = tmp_path/'CLAUDE.md'
    doc.write_text('Existing project instructions.\n')
    install(tmp_path)
    first = doc.read_bytes()
    install(tmp_path)
    assert doc.read_bytes() == first
    assert first.startswith(b'Existing project instructions.\n')
    assert first.count(b'<!-- swelsp:begin -->') == 1
    before = (tmp_path/'.mcp.json').read_bytes()
    doc.write_text('<!-- swelsp:begin --> broken')
    with pytest.raises(ValueError, match='Malformed'):
        install(tmp_path)
    assert (tmp_path/'.mcp.json').read_bytes() == before


def test_hook_annotations_quiet_after_calls_and_reset(tmp_path, monkeypatch):
    from swelsp_core.claude_hook import handle
    from swelsp_core import policy
    monkeypatch.setenv('SWELSP_STATE_DIR', str(tmp_path/'states'))
    event = {'cwd':str(tmp_path), 'session_id':'one'}
    read = {**event, 'hook_event_name':'PreToolUse', 'tool_name':'Read', 'tool_input':{'file_path':'main.py'}}
    output = handle(read)['hookSpecificOutput']
    assert set(output) == {'hookEventName', 'additionalContext'}
    assert handle({**read, 'tool_input':{'file_path':'README.md'}}) == {}
    post = {**event, 'hook_event_name':'PostToolUse', 'tool_name':'mcp__swelsp__read_def', 'tool_response':{'isError':False}}
    handle(post)
    assert handle(read) == {}
    assert policy._read_state(str(tmp_path),'one') == {'swelsp_calls':1}
    handle({**event, 'hook_event_name':'SessionStart'})
    assert 'additionalContext' in handle(read)['hookSpecificOutput']
    handle({**post, 'hook_event_name':'PostToolUseFailure'})
    assert handle(read) == {}
    assert policy._read_state(str(tmp_path),'one') == {'swelsp_calls':1}
    assert 'additionalContext' in handle({**read, 'session_id':'other'})['hookSpecificOutput']
    monkeypatch.setenv('SWELSP_CLAUDE_HOOK','off')
    assert handle(read) == {}


def test_third_write_failure_rolls_back_configs(tmp_path, monkeypatch):
    import os
    replace = os.replace
    def fail_document(src, dst):
        if Path(dst).name == 'CLAUDE.md':
            raise OSError('document failure')
        return replace(src, dst)
    monkeypatch.setattr(os, 'replace', fail_document)
    with pytest.raises(OSError, match='document failure'):
        install(tmp_path)
    assert not (tmp_path/'.mcp.json').exists()
    assert not (tmp_path/'.claude/settings.local.json').exists()


def test_guidance_arguments_match_public_schema():
    import re
    from swelsp_core.claude_hook import GUIDANCE
    from swelsp_core.spec import TOOLS
    schemas = {t.name:t.input_schema for t in TOOLS}
    examples = re.findall(r'`mcp__swelsp__(\w+)\(([^)]*)\)`', GUIDANCE)
    assert len(examples) == 3
    for name, arguments in examples:
        keys = set(re.findall(r'(\w+)=', arguments))
        assert keys <= set(schemas[name]['properties'])
        assert set(schemas[name]['required']) <= keys


def test_hook_only_adds_context_for_all_native_tools_and_modes(tmp_path, monkeypatch):
    from swelsp_core.claude_hook import handle, main
    monkeypatch.setenv('SWELSP_STATE_DIR',str(tmp_path/'states'))
    for mode in ('', 'guide', 'enforce'):
        # Old configuration strings cannot revive permission enforcement.
        monkeypatch.setenv('SWELSP_CLAUDE_HOOK',mode)
        for tool in ('Grep','Read','Glob','Bash','Edit'):
            payload={'hook_event_name':'PreToolUse','tool_name':tool,'cwd':str(tmp_path),'session_id':'new',
                     'tool_input':{'file_path':'main.py','command':'rg foo main.py','pattern':'foo'}}
            result=handle(payload)
            if result:
                # Context for the model plus a one-line notice; never a decision.
                assert set(result)=={'hookSpecificOutput','systemMessage'}
                assert set(result['hookSpecificOutput'])=={'hookEventName','additionalContext'}
    monkeypatch.setattr(sys,'stdin',io.StringIO('{bad json'))
    assert main()==0


def test_install_updates_managed_guidance_without_permission_settings(tmp_path):
    from swelsp_core.claude_hook import GUIDANCE
    doc=tmp_path/'CLAUDE.md'
    doc.write_text('User instructions\n<!-- swelsp:begin -->\nOld navigation requirement\n<!-- swelsp:end -->\nFooter\n')
    install(tmp_path)
    assert GUIDANCE in doc.read_text()
    assert 'Old navigation requirement' not in doc.read_text()
    assert doc.read_text().startswith('User instructions\n') and doc.read_text().endswith('Footer\n')
    settings=json.loads((tmp_path/'.claude/settings.local.json').read_text())
    assert 'permissions' not in settings


@pytest.mark.parametrize('loading', [None, False])
def test_install_upgrades_loading_without_changing_other_servers(tmp_path, loading):
    install(tmp_path)
    path = tmp_path / '.mcp.json'
    config = json.loads(path.read_text())
    config['mcpServers']['other'] = {'command': 'other', 'alwaysLoad': False}
    if loading is None:
        config['mcpServers']['swelsp'].pop('alwaysLoad')
    else:
        config['mcpServers']['swelsp']['alwaysLoad'] = loading
    path.write_text(json.dumps(config))
    install(tmp_path)
    actual = json.loads(path.read_text())
    assert actual['mcpServers']['swelsp']['alwaysLoad'] is True
    assert actual['mcpServers']['other'] == config['mcpServers']['other']
    before = path.read_bytes()
    install(tmp_path)
    assert path.read_bytes() == before
    assert 'no ToolSearch step is needed' in (tmp_path / 'CLAUDE.md').read_text()


def test_install_warns_when_claude_code_disabled_the_server(tmp_path, capsys):
    (tmp_path/'.claude').mkdir()
    (tmp_path/'.claude/settings.local.json').write_text(json.dumps({'disabledMcpjsonServers': ['swelsp']}))
    install(tmp_path)
    out = capsys.readouterr().out
    assert 'WARNING' in out and 'claude mcp reset-project-choices' in out
    # The user's choice is reported, not silently overwritten.
    assert json.loads((tmp_path/'.claude/settings.local.json').read_text())['disabledMcpjsonServers'] == ['swelsp']
    (tmp_path/'.claude/settings.local.json').write_text(json.dumps({'disabledMcpjsonServers': ['other']}))
    install(tmp_path)
    assert 'WARNING' not in capsys.readouterr().out


def test_install_next_steps_name_the_non_default_choices(tmp_path, capsys):
    install(tmp_path)
    out = capsys.readouterr().out
    assert 'Yes, I trust this folder' in out and 'Use this MCP server' in out
    assert 'WARNING' not in out


def test_go_project_without_gopls_warns(tmp_path, monkeypatch):
    from swelsp_core.adapters import claude_code
    gobin = tmp_path/'gopath/bin'
    gobin.mkdir(parents=True)
    monkeypatch.setattr(claude_code.shutil, 'which', lambda name: None)
    monkeypatch.setattr(claude_code.subprocess, 'run',
                        lambda *a, **k: type('R', (), {'stdout': str(tmp_path/'gopath') + '\n'})())
    project = tmp_path/'proj'
    project.mkdir()
    assert claude_code.setup_warnings(project, {}) == []          # not a Go project
    (project/'go.mod').write_text('module example.com/x\n')
    [warning] = claude_code.setup_warnings(project, {})
    assert 'gopls is not on PATH' in warning and 'go install golang.org/x/tools/gopls@latest' in warning
    (gobin/'gopls').write_text('')
    [warning] = claude_code.setup_warnings(project, {})
    assert f'installed in {gobin}' in warning
    monkeypatch.setattr(claude_code.shutil, 'which', lambda name: '/usr/bin/gopls')
    assert claude_code.setup_warnings(project, {}) == []


def test_go_project_without_go_toolchain_warns(tmp_path, monkeypatch):
    from swelsp_core.adapters import claude_code
    def missing(*a, **k):
        raise FileNotFoundError('go')
    monkeypatch.setattr(claude_code.shutil, 'which', lambda name: None)
    monkeypatch.setattr(claude_code.subprocess, 'run', missing)
    (tmp_path/'svc').mkdir()
    (tmp_path/'svc/go.mod').write_text('module example.com/svc\n')
    [warning] = claude_code.setup_warnings(tmp_path, {})
    assert 'Install Go' in warning


def test_installer_serena_pin_matches_submodule():
    import importlib.util
    import shutil
    import subprocess
    root = Path(__file__).resolve().parents[2]
    if not shutil.which('git') or not (root/'.git').exists():
        pytest.skip('needs a git checkout')
    gitlink = subprocess.run(['git', 'ls-tree', 'HEAD', 'vendor/serena-fork'], cwd=root,
                             capture_output=True, text=True).stdout.split()
    if not gitlink:
        pytest.skip('vendor/serena-fork submodule not recorded')
    spec = importlib.util.spec_from_file_location('install_claude_code', root/'scripts/install_claude_code.py')
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    assert installer.SERENA_COMMIT == gitlink[2]
    assert installer.SERENA_REQUIREMENT.endswith('@' + gitlink[2])
