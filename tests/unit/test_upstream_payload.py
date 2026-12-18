import json

from serena_agent.payload import normalize_upstream_metadata


def test_pinned_fork_metadata_is_translated_without_changing_source_text():
    # Exact external protocol and source string must remain in this regression fixture.
    source = 'def symcli_client(): pass'
    raw = json.dumps({'__symcli_meta__': {'grouped_by_symbol': True},
                      'references': {}, 'source': source})
    result = json.loads(normalize_upstream_metadata(raw))
    assert result['__swelsp_meta__'] == {'grouped_by_symbol': True}
    assert '__symcli_meta__' not in result
    assert result['source'] == source


def test_upstream_metadata_non_json_and_current_payload_are_unchanged():
    for raw in ['plain source output', '[1, 2]', '{"__swelsp_meta__": {}}']:
        assert normalize_upstream_metadata(raw) == raw
