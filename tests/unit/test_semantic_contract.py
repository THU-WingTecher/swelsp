"""Public error/coordinate contracts and exclusive Unix-socket ownership."""
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

from swelsp_core import mcp_server, runtime
from swelsp_core.claude_hook import handle
from swelsp_core.output_format import format_find_refs_tree


def test_reference_coordinates_are_one_based_once():
    raw={'file.py':{'Function':[{'name_path':'caller','body_location':{'start_line':120,'end_line':130},
                                'content_around_reference':'... 122: before\n  > 123: merge_setting()'}]}}
    out=format_find_refs_tree({'name_path':'merge_setting'},json.dumps(raw))
    assert 'caller(file.py:124)' in out
    assert 'L121-L131' in out
    assert '> 124: merge_setting()' in out
    assert '... 123: before' in out


def test_native_grep_annotation_never_changes_execution_permission(tmp_path,monkeypatch):
    monkeypatch.setenv('SWELSP_STATE_DIR',str(tmp_path/'state'))
    event={'cwd':str(tmp_path),'session_id':'grep','hook_event_name':'PreToolUse','tool_name':'Grep',
           'tool_input':{'pattern':'merge_setting'}}
    output=handle(event)['hookSpecificOutput']
    assert set(output)=={'hookEventName','additionalContext'}
    assert 'mcp__swelsp__read_def' in output['additionalContext']
    handle({**event,'hook_event_name':'PostToolUse','tool_name':'mcp__swelsp__get_code_overview','tool_response':{'isError':False}})
    assert handle(event)=={}
    assert 'additionalContext' in handle({**event,'session_id':'new'})['hookSpecificOutput']


def test_missing_and_stale_socket_errors_propagate_to_cli_and_mcp(tmp_path,monkeypatch):
    path=tmp_path/'missing.sock'
    monkeypatch.setenv('SERENA_CWD',str(tmp_path))
    monkeypatch.setenv('SERENA_SOCKET',str(path))
    for stale in (False,True):
        if stale:
            sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);sock.bind(str(path));sock.close()
        result=runtime.run_tool('find_refs',{'name_path':'x'})
        assert result.returncode!=0
        assert 'Bridge not running' in result.stderr
        assert '-m serena_agent.bridge' in result.stderr
        cli=subprocess.run([sys.executable,'-m','swelsp_core.cli','call','find_refs'],
                           input='{"name_path":"x"}',text=True,capture_output=True)
        assert cli.returncode!=0
        assert 'Bridge not running' in cli.stderr
    monkeypatch.setattr(sys,'stdin',io.StringIO(json.dumps({'id':1,'method':'tools/call',
        'params':{'name':'find_refs','arguments':{'name_path':'x'}}})+'\n'))
    out=io.StringIO();monkeypatch.setattr(sys,'stdout',out)
    mcp_server.main()
    assert json.loads(out.getvalue())['result']['isError'] is True


def test_bridge_tool_error_string_is_failure(monkeypatch):
    from serena_agent import bridge
    monkeypatch.setattr(bridge,'_dispatch',lambda *a,**kw:'Error executing tool: ValueError - broken')
    client,server=socket.socketpair()
    try:
        client.sendall(b'{"tool":"find_symbol","args":{}}\n')
        assert bridge._handle_connection(server,object())
        reply=json.loads(client.recv(65536))
        assert reply['ok'] is False
        assert 'broken' in reply['error']
    finally:
        client.close();server.close()


def test_second_bridge_cannot_replace_first_socket(tmp_path):
    path=tmp_path/'bridge.sock'
    code='from serena_agent import bridge; bridge._build_agent=lambda p: object(); raise SystemExit(bridge.main())'
    command=[sys.executable,'-c',code,str(tmp_path),str(path)]
    first=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
    def request():
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as c:
            c.settimeout(2);c.connect(str(path));c.sendall(b'{"tool":"__ping__"}\n')
            return json.loads(c.recv(65536))
    try:
        deadline=time.monotonic()+10
        while True:
            try:
                assert request()['output']=='pong';break
            except (FileNotFoundError,ConnectionRefusedError):
                assert first.poll() is None
                if time.monotonic()>deadline:raise AssertionError('fixture bridge did not start')
                time.sleep(.02)
        inode=path.stat().st_ino
        second=subprocess.run(command,capture_output=True,text=True,timeout=10)
        assert second.returncode!=0
        assert 'Another bridge may own it' in second.stderr
        assert path.stat().st_ino==inode
        assert request()['output']=='pong'
    finally:
        if first.poll() is None:
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as c:
                c.settimeout(2);c.connect(str(path));c.sendall(b'{"tool":"__shutdown__"}\n');c.recv(65536)
        first.communicate(timeout=10)
    assert not path.exists()


def test_generated_claude_hook_uses_same_protocol(tmp_path,monkeypatch):
    from swelsp_core.adapters.claude_code import render
    monkeypatch.setenv('SWELSP_STATE_DIR',str(tmp_path/'state'))
    root=Path(__file__).resolve().parents[2]
    render(tmp_path/'adapter',repo_root=root/'src',python=sys.executable)
    settings=json.loads((tmp_path/'adapter/settings.json').read_text())
    assert any(x['matcher']=='Grep' for x in settings['hooks']['PreToolUse'])
    assert 'matcher' not in settings['hooks']['SessionStart'][0]
    assert settings['hooks']['PostToolUseFailure']
    payload={'hook_event_name':'PreToolUse','tool_name':'Grep','tool_input':{'pattern':'foo'},'cwd':str(tmp_path),'session_id':'generated'}
    proc=subprocess.run(['node',str(tmp_path/'adapter/hooks/swelsp-policy-hook.js')],input=json.dumps(payload),capture_output=True,text=True,check=True)
    assert set(json.loads(proc.stdout)['hookSpecificOutput']) == {'hookEventName','additionalContext'}


def test_stale_socket_reclaimed_but_regular_file_preserved(tmp_path):
    import pytest
    from serena_agent.bridge import _listen_socket
    path=tmp_path/'stale.sock'
    stale=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
    stale.bind(str(path));stale.close()
    active=_listen_socket(str(path))
    try:
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as client:
            client.connect(str(path))
            conn,_=active.accept();conn.close()
    finally:
        active.close();path.unlink()
    path.write_text('user data')
    with pytest.raises(OSError,match='not a socket'):
        _listen_socket(str(path))
    assert path.read_text()=='user data'


def test_concurrent_stale_recovery_has_one_owner(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from serena_agent.bridge import _listen_socket
    path=tmp_path/'concurrent.sock'
    stale=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
    stale.bind(str(path));stale.close()
    def start():
        try:return _listen_socket(str(path))
        except OSError as exc:return exc
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:start(),range(2)))
    sockets=[x for x in results if isinstance(x,socket.socket)]
    try:
        assert len(sockets)==1
        assert sum(isinstance(x,OSError) for x in results)==1
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as probe:
            probe.connect(str(path))
    finally:
        for s in sockets:s.close()
        path.unlink(missing_ok=True)


def test_bridge_restarts_after_sigkill_without_manual_unlink(tmp_path):
    path=tmp_path/'restart.sock'
    code='from serena_agent import bridge; bridge._build_agent=lambda p: object(); raise SystemExit(bridge.main())'
    command=[sys.executable,'-c',code,str(tmp_path),str(path)]
    def ping():
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as c:
            c.settimeout(2);c.connect(str(path));c.sendall(b'{"tool":"__ping__"}\n')
            assert json.loads(c.recv(65536))['output']=='pong'
    def start():
        proc=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            deadline=time.monotonic()+10
            while True:
                try:ping();return proc
                except (FileNotFoundError,ConnectionRefusedError):
                    assert proc.poll() is None
                    assert time.monotonic()<deadline
                    time.sleep(.02)
        except BaseException:
            proc.kill();proc.communicate(timeout=5);raise
    first=start()
    first.kill();first.communicate(timeout=5)
    assert path.exists()
    second=start()
    try:ping()
    finally:
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as c:
            c.settimeout(2);c.connect(str(path));c.sendall(b'{"tool":"__shutdown__"}\n');c.recv(65536)
        second.communicate(timeout=5)
    assert not path.exists()
