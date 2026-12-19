"""User-visible hook notices and the post-search symbol context (Claude Code and Codex)."""
import json

import pytest

from swelsp_core import notices
from swelsp_core.claude_hook import handle as claude
from swelsp_core.codex_hook import handle as codex
from swelsp_core.hooks import symbols

CORE = '''class Router:
    def handle(self, path):
        return dispatch(path)

    def mount(self, path):
        return dispatch(path)


def dispatch(path):
    return path.upper()
'''
RG = 'pkg/core.py:3:        return dispatch(path)\npkg/core.py:6:        return dispatch(path)\npkg/core.py:9:def dispatch(path):\n'


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv('SWELSP_STATE_DIR', str(tmp_path / 'state'))
    (tmp_path / 'pkg').mkdir()
    (tmp_path / 'pkg/core.py').write_text(CORE)
    (tmp_path / 'notes.md').write_text('dispatch is documented here\n')
    return tmp_path


def post(project, tool, tool_input, response):
    return {'hook_event_name': 'PostToolUse', 'tool_name': tool, 'tool_input': tool_input,
            'tool_response': response, 'cwd': str(project), 'session_id': 's'}


def test_notice_wording():
    assert notices.added(1) == 'swelsp automatically added 1 symbol definition'
    assert notices.added(3) == 'swelsp automatically added 3 symbol definitions'
    assert notices.suggested('merge') == 'swelsp suggested find_refs("merge") to the agent'
    assert notices.suggested('') == 'swelsp suggested find_refs to the agent'
    assert notices.ready(('a', 'b')) == 'swelsp ready · 2 tools: a, b'


def test_symbol_context_lists_each_enclosing_definition_once(project):
    context, count = symbols.symbol_context(RG, project)
    assert count == 3
    assert context.splitlines()[1:4] == ['pkg/core.py:2-3 Router/handle <- 3',
                                         'pkg/core.py:5-6 Router/mount <- 6',
                                         'pkg/core.py:9-10 dispatch <- 9']
    assert 'read_def' in context.splitlines()[-1]
    # Repeated hits in one definition are merged; non-source and unknown files add nothing.
    context, count = symbols.symbol_context(RG + 'pkg/core.py:10:    return path.upper()\n'
                                            'notes.md:1:dispatch\nmissing.py:4:x\n', project)
    assert count == 3 and 'pkg/core.py:9-10 dispatch <- 9, 10' in context
    assert symbols.symbol_context('notes.md:1:dispatch\n', project) == ('', 0)


def test_symbol_context_caps_listed_definitions(project, monkeypatch):
    monkeypatch.setattr(symbols, 'MAX_SYMBOLS', 2)
    context, count = symbols.symbol_context(RG, project)
    assert count == 2 and 'dispatch' not in context


@pytest.mark.parametrize('command,target', [
    ('rg -n dispatch pkg/core.py', 'pkg/core.py'),
    ('grep -n dispatch pkg/core.py | head -5', 'pkg/core.py'),
    ('rg -n dispatch pkg', None),
    ('git grep -n dispatch -- pkg/core.py', 'pkg/core.py'),
])
def test_shell_search_detection(project, command, target):
    assert symbols.is_search(command)
    assert symbols.search_target(command, project) == target


@pytest.mark.parametrize('command', ['cat pkg/core.py', 'ls', 'echo "unterminated'])
def test_non_search_commands_are_ignored(project, command):
    assert not symbols.is_search(command)
    assert claude(post(project, 'Bash', {'command': command}, {'stdout': RG})) == {}
    assert codex(post(project, 'Bash', {'command': command}, RG)) == {}


def test_claude_grep_content_mode_absolute_paths(project):
    content = RG.replace('pkg/', f'{project}/pkg/')
    result = claude(post(project, 'Grep', {'pattern': 'dispatch', 'output_mode': 'content', '-n': True},
                         {'mode': 'content', 'content': content, 'numLines': 3}))
    assert result['systemMessage'] == 'swelsp automatically added 3 symbol definitions'
    assert result['hookSpecificOutput']['hookEventName'] == 'PostToolUse'
    assert 'pkg/core.py:2-3 Router/handle <- 3' in result['hookSpecificOutput']['additionalContext']


def test_claude_grep_without_line_numbers_adds_nothing(project):
    response = {'mode': 'files_with_matches', 'filenames': [str(project / 'pkg/core.py')], 'numFiles': 1}
    assert claude(post(project, 'Grep', {'pattern': 'dispatch'}, response)) == {}


def test_claude_single_file_searches_recover_the_filename(project):
    out = '3:        return dispatch(path)\n9:def dispatch(path):\n'
    grep = claude(post(project, 'Grep', {'pattern': 'dispatch', 'path': 'pkg/core.py', 'output_mode': 'content'},
                       {'mode': 'content', 'content': out}))
    bash = claude(post(project, 'Bash', {'command': 'rg -n dispatch pkg/core.py'}, {'stdout': out, 'stderr': ''}))
    for result in (grep, bash):
        assert result['systemMessage'] == 'swelsp automatically added 2 symbol definitions'
        assert 'pkg/core.py:9-10 dispatch <- 9' in result['hookSpecificOutput']['additionalContext']


def test_claude_notices_for_start_and_reminder(project):
    start = claude({'hook_event_name': 'SessionStart', 'cwd': str(project), 'session_id': 's'})
    assert start['systemMessage'] == 'swelsp ready · 3 tools: get_code_overview, read_def, find_refs'
    pre = {'hook_event_name': 'PreToolUse', 'tool_name': 'Grep', 'tool_input': {'pattern': 'dispatch'},
           'cwd': str(project), 'session_id': 's'}
    assert claude(pre)['systemMessage'] == 'swelsp suggested find_refs("dispatch") to the agent'
    assert claude(pre) == {}  # still at most one reminder per session


def test_claude_swelsp_calls_still_silence_reminders(project):
    claude({'hook_event_name': 'SessionStart', 'cwd': str(project), 'session_id': 's'})
    assert claude(post(project, 'mcp__swelsp__find_refs', {}, {})) == {}
    pre = {'hook_event_name': 'PreToolUse', 'tool_name': 'Grep', 'tool_input': {'pattern': 'x'},
           'cwd': str(project), 'session_id': 's'}
    assert claude(pre) == {}


def test_codex_post_tool_use_bash(project):
    result = codex(post(project, 'Bash', {'command': 'rg -n dispatch pkg'}, RG))
    # Codex shows systemMessage as "warning:", so the notice leads the shown context.
    assert set(result) == {'hookSpecificOutput'}
    assert set(result['hookSpecificOutput']) == {'hookEventName', 'additionalContext'}
    context = result['hookSpecificOutput']['additionalContext'].splitlines()
    assert context[0] == 'swelsp automatically added 3 symbol definitions'
    assert context[2] == 'pkg/core.py:2-3 Router/handle <- 3'
    assert codex(post(project, 'Bash', {'command': 'rg -n nothing pkg'}, '')) == {}
    assert codex(post(project, 'Bash', {'command': 'rg -n dispatch pkg'}, {'unexpected': 1})) == {}


def test_codex_notices_and_switch(project, monkeypatch):
    start = codex({'hook_event_name': 'SessionStart', 'source': 'startup', 'cwd': str(project), 'session_id': 's'})
    first_line = lambda result: result['hookSpecificOutput']['additionalContext'].splitlines()[0]
    assert 'systemMessage' not in start
    assert first_line(start) == 'swelsp ready · 3 tools: get_code_overview, read_def, find_refs'
    pre = {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'tool_input': {'command': 'rg dispatch pkg'},
           'cwd': str(project), 'session_id': 's'}
    assert first_line(codex(pre)) == 'swelsp suggested find_refs("dispatch") to the agent'
    monkeypatch.setenv('SWELSP_CODEX_HOOK', 'off')
    assert codex(post(project, 'Bash', {'command': 'rg -n dispatch pkg'}, RG)) == {}
    monkeypatch.setenv('SWELSP_CLAUDE_HOOK', 'off')
    assert claude(post(project, 'Bash', {'command': 'rg -n dispatch pkg'}, {'stdout': RG})) == {}


def test_installers_register_post_search_hooks(tmp_path):
    from swelsp_core.adapters import claude_code, codex as codex_adapter
    claude_code.install(tmp_path)
    claude_hooks = json.loads((tmp_path / '.claude/settings.local.json').read_text())['hooks']
    assert claude_hooks['PostToolUse'][-1]['matcher'].startswith('Grep|Bash|mcp__swelsp__')
    assert 'Grep' not in claude_hooks['PostToolUseFailure'][-1]['matcher']
    codex_adapter.install(tmp_path)
    codex_hooks = json.loads((tmp_path / '.codex/hooks.json').read_text())['hooks']
    assert codex_hooks['PostToolUse'][-1]['matcher'] == 'Bash'
