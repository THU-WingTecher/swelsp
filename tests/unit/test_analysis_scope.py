import json
import os
from pathlib import Path
import socket
import subprocess
import threading

import pytest

from swelsp_core import analysis_scope as scope


def test_jsonc_and_detection(tmp_path):
    (tmp_path/'tsconfig.json').write_text('// comment\n{"include":["src/**/*.ts"],"compilerOptions":{"baseUrl":"https://test"},}')
    (tmp_path/'pyproject.toml').write_text('[tool.pyright]\ninclude=["src"]\n')
    configs = scope.project_configs(tmp_path)
    assert len(configs) == 2
    assert configs[tmp_path/'tsconfig.json']['compilerOptions']['baseUrl'] == 'https://test'
    assert len(scope.restriction_lines(configs, tmp_path)) == 2


def test_noninteractive_never_expands(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr('sys.stdin.isatty', lambda: False)
    (tmp_path/'pyrightconfig.json').write_text('{"include":["src"]}')
    scope.configure(tmp_path)
    assert not (tmp_path/scope.CONFIG).exists()
    assert 'include' in capsys.readouterr().err
    assert scope.prepare(tmp_path)[0] == {}


def test_interactive_selection_and_later_change(tmp_path, monkeypatch):
    monkeypatch.setattr('sys.stdin.isatty', lambda: True)
    answers = iter(['3', 'src tests'])
    monkeypatch.setattr('builtins.input', lambda _: next(answers))
    scope.configure(tmp_path)
    assert scope.load(tmp_path) == {'mode':'custom', 'include':['src','tests']}
    scope.configure(tmp_path, 'full')
    assert scope.load(tmp_path) == {'mode':'full'}
    scope.configure(tmp_path, 'project')
    assert scope.prepare(tmp_path) == ({}, '')


@pytest.mark.parametrize('includes', [[], ['/etc'], ['../outside'], ['']])
def test_invalid_custom_preserves_choice(tmp_path, includes):
    scope.configure(tmp_path, 'project')
    before = (tmp_path/scope.CONFIG).read_bytes()
    with pytest.raises(ValueError):
        scope.configure(tmp_path, 'custom', includes)
    assert (tmp_path/scope.CONFIG).read_bytes() == before


def test_process_overlay_is_read_only_and_preserves_options(tmp_path):
    config = tmp_path/'tsconfig.json'
    original = '{"extends":"./base.json","include":["src"],"compilerOptions":{"strict":true}}'
    config.write_text(original)
    scope.configure(tmp_path, 'full')
    env, note = scope.prepare(tmp_path)
    code = """
const fs=require('fs');
const root=process.argv[1];
const ts=JSON.parse(fs.readFileSync(root+'/tsconfig.json','utf8'));
const py=JSON.parse(fs.readFileSync(root+'/pyrightconfig.json','utf8'));
if(!fs.existsSync(root+'/pyrightconfig.json')) throw Error('virtual missing');
if(!fs.statSync(root+'/pyrightconfig.json').isFile()) throw Error('stat');
fs.promises.readFile(root+'/tsconfig.json','utf8').then(t=>{
 if(JSON.parse(t).include[0]!=='.')throw Error('async read');
 console.log(JSON.stringify({ts,py}));
});
"""
    proc = subprocess.run(['node','-e',code,str(tmp_path)], env={**os.environ, **env},
                          capture_output=True, text=True, check=True)
    data = json.loads(proc.stdout)
    assert data['ts']['include'] == ['.']
    assert data['ts']['extends'] == './base.json'
    assert data['ts']['compilerOptions'] == {'strict': True}
    assert data['py']['include'] == ['.']
    assert config.read_text() == original
    assert not (tmp_path/'pyrightconfig.json').exists()
    assert 'full' in note


def test_snapshot_independent_of_later_choice(tmp_path):
    scope.configure(tmp_path, 'custom', ['src'])
    env, _ = scope.prepare(tmp_path)
    mapping = json.loads(Path(env['SWELSP_SCOPE_OVERLAY']).read_text())
    config = Path(mapping[str(tmp_path/'pyrightconfig.json')])
    before = config.read_bytes()
    scope.configure(tmp_path, 'full')
    scope.prepare(tmp_path)
    assert config.read_bytes() == before
    assert json.loads(before)['include'] == ['src']


def test_running_scope_query_does_not_stop_bridge(tmp_path, monkeypatch):
    from serena_agent.bridge import _handle_connection
    class Agent:
        swelsp_analysis_scope = 'LSP analysis scope: project include src'
    path = str(tmp_path/'bridge.sock')
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path); server.listen()
    results = []
    def serve():
        conn,_ = server.accept()
        with conn:
            results.append(_handle_connection(conn, Agent()))
    thread = threading.Thread(target=serve)
    thread.start()
    monkeypatch.setenv('SERENA_SOCKET',path)
    try:
        assert scope.bridge_note() == Agent.swelsp_analysis_scope
        thread.join(timeout=3)
        assert results == [True]
    finally:
        server.close()
