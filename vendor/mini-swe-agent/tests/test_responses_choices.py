"""Exercise real LiteLLM choice models and route selection without API requests."""
import pytest
import litellm
from litellm.types.utils import ModelResponse
from minisweagent.models.litellm_model import LitellmModel, _merge_responses_choices


def response():
    return ModelResponse(choices=[
        {'index': 0, 'message': {'role': 'assistant', 'content': 'commentary'}, 'finish_reason': 'stop'},
        {'index': 1, 'message': {'role': 'assistant', 'content': 'answer',
         'reasoning_content': 'reason', 'reasoning_items': [{'type': 'reasoning', 'id': 'r1', 'encrypted_content': 'cipher'}],
         'annotations': [{'type': 'url_citation', 'url_citation': {'start_index': 0, 'end_index': 1, 'url': 'https://example.org', 'title': 'example'}}],
         'tool_calls': [{'id': 'call1', 'type': 'function', 'function': {'name': 'read_def', 'arguments': '{}'}}]},
         'finish_reason': 'tool_calls'}], usage={'prompt_tokens': 11, 'completion_tokens': 7, 'total_tokens': 18})


def test_merge_preserves_fields_usage_and_is_idempotent():
    r = response()
    usage = r.usage.model_dump()
    expected = r.choices[1].message.model_dump()
    _merge_responses_choices(r)
    assert len(r.choices) == 1
    assert r.choices[0].message.content == 'commentary\nanswer'
    for field in ('tool_calls', 'reasoning_content', 'reasoning_items', 'annotations'):
        assert r.choices[0].message.model_dump()[field] == expected[field]
    assert r.usage.model_dump() == usage
    before = r.model_dump()
    assert _merge_responses_choices(r).model_dump() == before


def test_text_only_keeps_final_reason():
    r = response()
    r.choices[1].message.tool_calls = None
    r.choices[1].finish_reason = 'length'
    _merge_responses_choices(r)
    assert r.choices[0].message.content == 'commentary\nanswer'
    assert r.choices[0].finish_reason == 'length'


@pytest.mark.parametrize('name,kwargs,count', [
    ('openai/responses/gpt-5.5', {}, 1),
    ('openai/gpt-5.5', {'reasoning_effort': 'high'}, 1),
    ('openai/gpt-4o', {'reasoning_effort': 'high'}, 2),
    ('openai/responses/gpt-5.5', {'n': 2}, 2),
])
def test_actual_route_only_merges_responses(monkeypatch, name, kwargs, count):
    monkeypatch.delenv('MSWEA_PROMPT_VERSION', raising=False)
    monkeypatch.setattr(litellm, 'completion', lambda **kw: response())
    model = LitellmModel(model_name=name, model_kwargs=kwargs)
    assert len(model._query([{'role': 'user', 'content': 'inspect'}]).choices) == count
