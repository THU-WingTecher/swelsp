from swelsp_core import policy


def test_policy_quiets_after_bare_opencode_and_claude_mcp_tool_names(tmp_path, monkeypatch):
    monkeypatch.setenv("SWELSP_STATE_DIR", str(tmp_path))

    for tool_name in (
        "read_def",
        "swelsp_read_def",
        "mcp__swelsp__read_def",
        "get_code_overview",
        "swelsp_get_file_outline",
        "mcp__swelsp__get_file_outline",
    ):
        cwd = str(tmp_path)
        session = f"session-{tool_name}"
        after = policy.evaluate({
            "phase": "after",
            "tool": tool_name,
            "cwd": cwd,
            "session_id": session,
        })

        assert after.decision == "allow"
        assert after.metadata["swelsp_calls"] == 1

        before = policy.evaluate({
            "phase": "before",
            "tool": "read",
            "args": {"filePath": "src/app.py"},
            "cwd": cwd,
            "session_id": session,
        })

        assert before.decision == "allow"


def test_policy_uses_mcp_visible_tool_names_in_guidance(tmp_path, monkeypatch):
    monkeypatch.setenv("SWELSP_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("SWELSP_POLICY_TOOL_PREFIX", "swelsp_")

    result = policy.evaluate({
        "phase": "before",
        "tool": "read",
        "args": {"filePath": "src/app.py"},
        "cwd": str(tmp_path),
        "session_id": "annotation-session",
    })

    assert result.decision == "allow"
    assert "swelsp_get_code_overview" in result.reason
    assert "swelsp_read_def" in result.reason


def test_policy_always_allows_native_tools_even_with_old_state(tmp_path, monkeypatch):
    import json
    monkeypatch.setenv('SWELSP_STATE_DIR',str(tmp_path/'state'))
    cwd=str(tmp_path)
    state=policy._state_path(cwd,'legacy')
    state.parent.mkdir(parents=True)
    state.write_text(json.dumps({'warmed':False,'blocked':99,'fallback':False,'symbol_lookup_attempted':False}))
    for tool,args in [('Grep',{'pattern':'foo'}),('Read',{'file_path':'main.py'}),('Glob',{'pattern':'*.py'}),('Bash',{'command':'rg foo main.py'}),('Edit',{})]:
        result=policy.evaluate({'phase':'before','tool':tool,'args':args,'cwd':cwd,'session_id':'legacy'})
        assert result.decision=='allow'
        assert result.metadata=={'swelsp_calls':0}
    policy.evaluate({'phase':'after','tool':'read_def','cwd':cwd,'session_id':'legacy'})
    assert json.loads(state.read_text())=={'swelsp_calls':1}


import pytest


@pytest.mark.parametrize('command', [
    'rg merge_setting', 'grep -R merge_setting src/',
    "sed -n '1,120p' src/main.py", 'cat src/main.py',
    'cat "path with spaces/main.ts" | head -20',
    'cd src && rg -n foo .', 'echo starting\ncat main.go',
    '/usr/bin/grep foo main.c', 'git -C repo grep parse_config',
    'env LANG=C rg foo src/', 'head -30 app.js', "awk '/def /' module.py",
])
def test_bash_source_commands_only_annotate_then_quiet(command,tmp_path,monkeypatch):
    from swelsp_core.claude_hook import handle
    monkeypatch.setenv('SWELSP_STATE_DIR',str(tmp_path/'state'))
    event={'hook_event_name':'PreToolUse','tool_name':'Bash','tool_input':{'command':command},'cwd':str(tmp_path),'session_id':'bash'}
    output=handle(event)['hookSpecificOutput']
    assert set(output)=={'hookEventName','additionalContext'}
    assert 'read_def' in output['additionalContext']
    handle({**event,'hook_event_name':'PostToolUse','tool_name':'mcp__swelsp__read_def'})
    assert handle(event)=={}


@pytest.mark.parametrize('command', [
    'echo "rg foo main.py"', 'printf "%s" "cat main.py"', 'pytest -q',
    'git status', 'npm test', 'cat README.md', "sed -n '1,20p' app.log",
    'grep ERROR server.log', "echo 'unterminated", '# rg foo main.py\necho ready',
])
def test_bash_non_source_commands_do_not_get_annotation(command):
    assert not policy._looks_like_code_search(command)
