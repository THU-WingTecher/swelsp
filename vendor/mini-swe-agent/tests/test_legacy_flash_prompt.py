import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from jinja2 import Template, StrictUndefined

from minisweagent.agents.default import DefaultAgent
from minisweagent.models.litellm_model import LitellmModel
from minisweagent.models.utils.swelsp_native_toolcall import swelsp_native_tool_list
from minisweagent.legacy_flash_data import SYSTEM_TEMPLATE, OBSERVATION_TEMPLATE, NATIVE_TOOLS

# Historical golden artifacts supplied by an independent audit.
GOLDEN = Path(__file__).with_name('legacy_flash_fixtures')
FLASH = json.loads((GOLDEN / 'flash-representative.json').read_text())
GPT = json.loads((GOLDEN / 'gpt-representative.json').read_text())

@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith(('MSWEA_', 'SWELSP_')):
            monkeypatch.delenv(key, raising=False)

def model(version=None):
    if version is not None:
        os.environ['MSWEA_PROMPT_VERSION'] = version
    return LitellmModel(model_name='dummy', swelsp_native_tools=True,
                        observation_template=GPT['observation_template'])

def test_historical_goldens():
    assert SYSTEM_TEMPLATE == FLASH['system_template']
    assert Template(SYSTEM_TEMPLATE).render() == FLASH['system']
    assert len(Template(SYSTEM_TEMPLATE).render()) == 5558
    assert OBSERVATION_TEMPLATE == FLASH['observation_template']
    assert NATIVE_TOOLS == json.loads((GOLDEN / 'flash-SYMCLI_NATIVE_TOOLS.json').read_text())

@pytest.mark.parametrize('version', [None, 'current', 'legacy'])
def test_agent_system_and_actual_request(version):
    m = model(version)
    env = SimpleNamespace(get_template_vars=lambda: {})
    a = DefaultAgent(m, env, system_template=GPT['system_template'], instance_template='task {{task}}')
    # Exercise actual run() initial message rendering, but terminate without querying an API.
    a.step = lambda: a.add_messages({'role':'exit', 'content':'done', 'extra':{}})
    a.save = lambda path: None
    a.run('example')
    assert a.messages[0]['content'] == (FLASH if version == 'legacy' else GPT)['system']
    assert a.messages[1]['content'] == 'task example'
    with patch('minisweagent.models.litellm_model.litellm.completion', return_value='mock') as completion:
        m._query(a.messages[:2])
    sent = completion.call_args.kwargs
    expected = swelsp_native_tool_list()
    if version == 'legacy':
        expected = [expected[0]] + json.loads((GOLDEN / 'flash-SYMCLI_NATIVE_TOOLS.json').read_text())
    assert sent['tools'] == expected
    assert sent['messages'] == a.messages[:2]
    assert m.config.observation_template == (FLASH if version == 'legacy' else GPT)['observation_template']

@pytest.mark.parametrize('size', [0, 9999, 10000, 10001, 39999, 40000, 40001, 50000])
@pytest.mark.parametrize('version', ['legacy', 'current'])
def test_observation_exact_historical_boundary(version, size):
    m = model(version)
    output = {'output':'A'*5000+'B'*max(0,size-10000)+'C'*5000, 'returncode':0, 'exception_info':'example'}
    output['output'] = output['output'][:size]
    assert len(output['output']) == size
    results = m.format_observation_messages({'extra':{'actions':[{'tool_call_id':'x'}]}}, [output])
    template = (FLASH if version == 'legacy' else GPT)['observation_template']
    assert results[0]['content'] == Template(template, undefined=StrictUndefined).render(output=output)
    assert results[0]['extra']['raw_output'] == output['output']


def test_selection_frozen_and_constants_not_mutated():
    baseline = json.loads(json.dumps(swelsp_native_tool_list()))
    legacy = model('legacy')
    current = model('current')
    with patch('minisweagent.models.litellm_model.litellm.completion') as call:
        legacy._query([])
        assert call.call_args.kwargs['tools'][1:] == NATIVE_TOOLS
        call.call_args.kwargs['tools'][1]['function']['description'] = 'mutation'
        current._query([])
        assert call.call_args.kwargs['tools'] == baseline
    assert swelsp_native_tool_list() == baseline
    a = DefaultAgent(legacy, SimpleNamespace(get_template_vars=lambda: {}), system_template='current', instance_template='task')
    assert a.config.system_template == SYSTEM_TEMPLATE
    assert legacy.serialize()['info']['config']['prompt_version'] == 'legacy'
    assert 'prompt_version' not in current.serialize()['info']['config']


def test_invalid_fails_before_model_use():
    with pytest.raises(ValueError, match='MSWEA_PROMPT_VERSION'):
        model('legcay')


def test_legacy_requires_native_surface():
    os.environ['MSWEA_PROMPT_VERSION'] = 'legacy'
    with pytest.raises(ValueError, match='swelsp_native_tools'):
        LitellmModel(model_name='dummy')

@pytest.mark.parametrize('version', ['legacy', 'current'])
def test_addition_gates_are_preserved(version):
    os.environ['MSWEA_SWELSP_TRACE_TOOL'] = '1'
    m = model(version)
    original = swelsp_native_tool_list()
    with patch('minisweagent.models.litellm_model.litellm.completion') as call:
        m._query([])
    tools = call.call_args.kwargs['tools']
    assert [t['function']['name'] for t in tools] == [t['function']['name'] for t in original]
    assert tools[4:] == original[4:]


def test_current_preserves_custom_templates():
    os.environ['MSWEA_PROMPT_VERSION'] = 'current'
    m = LitellmModel(model_name='dummy', observation_template='custom {{output.output}}')
    a = DefaultAgent(m, SimpleNamespace(get_template_vars=lambda: {}), system_template='custom system', instance_template='task')
    assert m.config.observation_template == 'custom {{output.output}}'
    assert a.config.system_template == 'custom system'
