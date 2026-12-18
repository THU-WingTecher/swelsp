"""Public namespace migration across real schemas, dispatch, and accounting."""
import io
import json
from pathlib import Path
import sys

import pytest
from swelsp_core import mcp_server
from swelsp_core.adapters import claude_code
from swelsp_core.tool_manifest import resolve_tool_name
from swelsp_core.runtime import run_tool

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('prefix', ['', 'swelsp_', 'mcp__swelsp__'])
def test_dispatch_namespace_compatibility_and_removed_tools(prefix):
    assert resolve_tool_name(prefix + 'read_def') == 'read_def'
    result = run_tool(prefix + 'read_symbol_definition', {})
    assert result.returncode == 2 and 'unknown tool' in result.stderr
    assert resolve_tool_name('foreign_mcp__swelsp__read_def') == 'foreign_mcp__swelsp__read_def'


def test_generated_client_namespace_and_server_handshake(tmp_path, monkeypatch):
    claude_code.render(tmp_path, repo_root=ROOT / 'src', python=sys.executable)
    config = json.loads((tmp_path / 'mcp.json').read_text())
    assert set(config['mcpServers']) == {'swelsp'}
    assert config['mcpServers']['swelsp']['args'] == ['-m', 'swelsp_core.cli', 'mcp']
    settings = json.loads((tmp_path / 'settings.json').read_text())
    assert 'mcp__symcli__' not in json.dumps(settings)  # Reject the retired public namespace.
    assert 'mcp__swelsp__read_def' in json.dumps(settings)
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps({'id': 1, 'method': 'initialize'})+'\n'))
    output = io.StringIO()
    monkeypatch.setattr(sys, 'stdout', output)
    mcp_server.main()
    assert json.loads(output.getvalue())['result']['serverInfo']['name'] == 'swelsp'
    assert mcp_server.DELEGATION_RESOURCE_URI == 'swelsp://delegation-guide'



def test_sdk_exposes_only_new_names_and_dispatches_original_actions(monkeypatch):
    pytest.importorskip('openhands.sdk')
    from swelsp_core.adapters.openhands import tools
    from openhands.sdk import tool as sdk_tool
    registered = {}
    monkeypatch.setattr(sdk_tool, 'register_tool', lambda name, factory: registered.setdefault(name, factory))
    names = tools.register_swelsp_tools()
    assert set(names) == {'swelsp_get_code_overview', 'swelsp_read_def', 'swelsp_find_refs'}
    seen = []
    monkeypatch.setattr(tools, '_call', lambda name, args, *binding: seen.append(name) or 'semantic result')
    for name, factory in registered.items():
        definition = factory(None)[0]
        assert definition.name == name
        assert definition.swelsp_name == name.removeprefix('swelsp_')
        args = {'relative_path': 'a.py'} if name.endswith('get_code_overview') else (
            {'name_path_pattern': 'target'} if name.endswith('read_def') else {'name_path': 'target'})
        result = definition.executor(definition.action_type(**args))
        assert result.output == 'semantic result'
    assert seen == ['get_code_overview', 'read_def', 'find_refs']
    assert tools.register_swelsp_tools(['swelsp_read_def']) == ['swelsp_read_def']


def test_delegation_resource_public_schema_and_content(monkeypatch):
    monkeypatch.setenv('SWELSP_MCP_ENABLE_DELEGATION_RESOURCE', '1')
    requests = [
        {'id': 1, 'method': 'resources/list'},
        {'id': 2, 'method': 'resources/read',
         'params': {'uri': 'swelsp://delegation-guide'}},
    ]
    monkeypatch.setattr(sys, 'stdin', io.StringIO(''.join(json.dumps(r)+'\n' for r in requests)))
    output = io.StringIO()
    monkeypatch.setattr(sys, 'stdout', output)
    mcp_server.main()
    listed, read = [json.loads(line)['result'] for line in output.getvalue().splitlines()]
    resource, = listed['resources']
    assert resource['name'] == 'SWELSP delegation guide'
    assert resource['uri'] == 'swelsp://delegation-guide'
    content, = read['contents']
    assert content['uri'] == resource['uri']
    assert content['text'].startswith('# SWELSP delegation strategy')
    assert 'symcli' not in json.dumps([listed, read]).lower()  # Retired name.
