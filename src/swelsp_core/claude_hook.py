"""Claude hook protocol around the shared navigation policy (no Node required)."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import notices, policy
from .hooks import symbols
from .spec import CLAUDE_CODE_PUBLIC_TOOL_NAMES

GUIDANCE = """## SWELSP code navigation
Use the swelsp MCP tools proactively when investigating source code:
- `mcp__swelsp__get_code_overview(relative_path=...)`: symbols in a concrete file.
- `mcp__swelsp__read_def(name_path_pattern=..., relative_path=...)`: a definition.
- `mcp__swelsp__find_refs(name_path=...)`: callers and references.
For "who calls X?" or "trace the call chain", start with find_refs(name_path="X").
For a definition, use read_def; for a file's structure, use get_code_overview.
The installer preloads these three tool schemas. Call them directly; no ToolSearch step is needed.
Use a narrow path when helpful. Hooks add context only; they never block a tool.
At most one search/read reminder is emitted per session, and none after a SWELSP call.
Set SWELSP_CLAUDE_HOOK=off to omit annotations.
"""


def _search_output(tool: str, args: dict, response, root: Path) -> tuple[str, str | None]:
    """Text of a Grep/Bash search result and the single file it was scoped to, if any."""
    if isinstance(response, dict):
        response = next((response[k] for k in ('content', 'stdout') if isinstance(response.get(k), str)), '')
    if not isinstance(response, str):
        return '', None
    if tool == 'Grep':
        path = args.get('path')
        return response, path if isinstance(path, str) and (root / path).is_file() else None
    command = args.get('command') if isinstance(args.get('command'), str) else ''
    return (response, symbols.search_target(command, root)) if symbols.is_search(command) else ('', None)


def _output(hook: str, context: str, notice: str = '') -> dict:
    result = {'hookSpecificOutput': {'hookEventName': hook, 'additionalContext': context}} if context else {}
    if notice:
        result['systemMessage'] = notice
    return result


def handle(data: dict) -> dict:
    if os.environ.get('SWELSP_CLAUDE_HOOK') == 'off':
        return {}
    hook = data.get('hook_event_name')
    tool = data.get('tool_name', '')
    event = dict(tool=tool, args=data.get('tool_input') or {},
                 cwd=data.get('cwd') or os.getcwd(), session_id=data.get('session_id') or 'default')
    if hook == 'SessionStart':
        policy.evaluate({**event, 'phase': 'session_start'})
        return _output(hook, GUIDANCE, notices.ready(CLAUDE_CODE_PUBLIC_TOOL_NAMES))
    if hook == 'PostToolUse' and tool in ('Grep', 'Bash'):
        root = Path(event['cwd'])
        output, single = _search_output(tool, event['args'], data.get('tool_response'), root)
        context, count = symbols.symbol_context(output, root, single) if output else ('', 0)
        return _output(hook, context, notices.added(count) if count else '')
    if hook in ('PostToolUse', 'PostToolUseFailure'):
        # An attempted SWELSP call shows awareness, regardless of tool outcome.
        policy.evaluate({**event, 'phase': 'after'})
        return {}
    if hook == 'PreToolUse':
        os.environ['SWELSP_POLICY_TOOL_PREFIX'] = 'mcp__swelsp__'
        result = policy.evaluate({**event, 'phase': 'before'})
        if result.reason:
            return _output(hook, result.reason, notices.suggested(policy._search_symbol(tool, event['args'])))
    return {}


def main() -> int:
    try:
        print(json.dumps(handle(json.load(sys.stdin))))
    except Exception as exc:
        print(f'SWELSP hook unavailable; native tools remain usable: {exc}', file=sys.stderr)
    return 0
