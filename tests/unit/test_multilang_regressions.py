import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from swelsp_core import policy, runtime
from swelsp_core.claude_hook import GUIDANCE, handle
from swelsp_core.output_format import format_find_refs_tree


PREFIX = "The answer is too long (206723 characters). Raise max_answer_chars.\n"


def test_shortened_references_still_render_tree(monkeypatch):
    monkeypatch.setenv('SWELSP_FIND_REFS_MAX_FILES', '2')
    payload = {f'src/f{i}.ts': {'Function': [{'name_path':'useRequest', 'line':i}]} for i in range(8)}
    text = format_find_refs_tree({'name_path':'Request'}, PREFIX + 'References without surrounding lines:\n' + json.dumps(payload))
    assert 'across 8 files' in text
    assert '├──' in text or '└──' in text
    assert 'keyword_filter' in text
    assert 'max_answer_chars' not in text
    assert 'f7.ts' not in text


def test_counts_only_remain_counts_not_zero_references(monkeypatch):
    monkeypatch.setenv('SWELSP_FIND_REFS_MAX_FILES','1')
    text = format_find_refs_tree({'name_path':'Request'}, PREFIX + 'Reference counts per file:\n{"a.ts":450,"b.ts":22}')
    assert '472 locations in 2 files (counts only)' in text
    assert 'a.ts: 450' in text and '1 more files' in text
    assert 'No references' not in text and 'max_answer_chars' not in text


@pytest.mark.parametrize('suffix', ['', 'Found 472 references.'])
def test_summary_only_never_suggests_private_parameter(suffix):
    text = format_find_refs_tree({'name_path':'Request'}, PREFIX + suffix)
    assert 'keyword_filter' in text and 'relative_path' in text
    assert 'max_answer_chars' not in text
    if suffix:
        assert suffix in text


def test_call_shaped_fallback_ranks_source_above_cap(tmp_path, monkeypatch):
    monkeypatch.setenv('SERENA_CWD',str(tmp_path))
    (tmp_path/'test').mkdir()
    (tmp_path/'lib').mkdir()
    for i in range(20):
        (tmp_path/f'test/t{i}.js').write_text("it('should handle errors', () => {});\napp.handle();\n")
    (tmp_path/'lib/a_noise.js').write_text('const message = "handle()";\n')
    (tmp_path/'lib/noise.js').write_text('// handle() in documentation\n')
    (tmp_path/'lib/express.js').write_text('app.handle(req, res, next);\n')
    text = runtime._find_refs_text_scan_fallback({'name_path':'handle'},'No usage references'.lower())
    assert 'lib/express.js:1:app.handle(' in text
    assert text.index('lib/express.js') < text.index('test/')
    assert 'not confirmed LSP references' in text
    assert 'should handle errors' not in text
    assert sum(line.startswith('  ') for line in text.splitlines()) <= 12


def test_annotation_once_even_for_parallel_native_calls(tmp_path, monkeypatch):
    monkeypatch.setenv('SWELSP_STATE_DIR',str(tmp_path/'state'))
    monkeypatch.setenv('SWELSP_POLICY_TOOL_PREFIX','mcp__swelsp__')
    event={'tool':'Bash','args':{'command':"rg -n 'handle' lib/"},'cwd':str(tmp_path),'session_id':'parallel'}
    with ThreadPoolExecutor(max_workers=8) as pool:
        results=list(pool.map(lambda _:policy.evaluate(event),range(12)))
    notes=[r.reason for r in results if r.reason]
    assert len(notes)==1
    assert all(r.decision=='allow' for r in results)
    assert 'find_refs(name_path="handle")' in notes[0]
    assert 'call the tools directly' in notes[0]
    policy.evaluate({**event,'phase':'session_start'})
    assert policy.evaluate(event).reason


def test_claude_context_only_specific_hint_then_silent(tmp_path, monkeypatch):
    monkeypatch.setenv('SWELSP_STATE_DIR',str(tmp_path/'state'))
    event={'hook_event_name':'PreToolUse','tool_name':'Grep','tool_input':{'pattern':r'\bmerge_setting\s*\('},'cwd':str(tmp_path),'session_id':'specific'}
    result=handle(event)
    assert set(result)=={'hookSpecificOutput','systemMessage'}
    assert set(result['hookSpecificOutput'])=={'hookEventName','additionalContext'}
    assert 'find_refs(name_path="merge_setting")' in result['hookSpecificOutput']['additionalContext']
    assert result['systemMessage']=='swelsp suggested find_refs("merge_setting") to the agent'
    assert handle(event)=={}
    assert handle({**event,'cwd':str(tmp_path/'subdir')})=={}
    assert 'who calls X?' in GUIDANCE and 'no ToolSearch step is needed' in GUIDANCE
    assert 'freely use native' not in GUIDANCE
