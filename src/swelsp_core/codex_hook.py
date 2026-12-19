"""Codex 0.142.5 lifecycle hooks; annotation-only navigation guidance."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import notices, policy
from .hooks import symbols

TOOLS = ('get_code_overview', 'read_def', 'find_refs')
GUIDANCE = """SWELSP code navigation is available through the swelsp MCP server.
Use get_code_overview(relative_path=...) for a file or bounded directory outline,
read_def(name_path_pattern=..., relative_path=...) for definitions, and
find_refs(name_path=...) for callers/references. Use the registered swelsp tools;
if deferred, discover them with tool search first. Keep queries focused.
The language server starts on first use. Report tool errors, not 'no matches'.
Hooks add context only and never block tools. At most one search/read reminder
is emitted per session, and none after an attempted SWELSP navigation call.
Set SWELSP_CODEX_HOOK=off to omit these annotations.
"""


def handle(data: dict) -> dict:
    if os.environ.get('SWELSP_CODEX_HOOK') == 'off':
        return {}
    hook = data.get('hook_event_name')
    tool = data.get('tool_name', '')
    event = dict(tool=tool, args=data.get('tool_input') or {},
                 cwd=data.get('cwd') or os.getcwd(),
                 session_id='codex:' + str(data.get('session_id') or 'default'))
    notice = ''
    if hook == 'SessionStart':
        if data.get('source', 'startup') == 'startup':
            policy.evaluate({**event, 'phase': 'session_start'})
        context, notice = GUIDANCE, notices.ready(TOOLS)
    elif hook == 'PostToolUse' and tool == 'Bash':
        command = str(event['args'].get('command') or '')
        output = data.get('tool_response')
        if not symbols.is_search(command) or not isinstance(output, str):
            return {}
        root = Path(event['cwd'])
        context, count = symbols.symbol_context(output, root, symbols.search_target(command, root))
        notice = notices.added(count) if count else ''
    elif hook == 'PreToolUse':
        if tool in {'mcp__swelsp__' + name for name in TOOLS}:
            # Record the attempt before execution, including calls that later fail.
            policy.evaluate({**event, 'phase': 'after'})
            return {}
        os.environ['SWELSP_POLICY_TOOL_PREFIX'] = 'mcp__swelsp__'
        result = policy.evaluate({**event, 'phase': 'before'})
        context = result.reason
        notice = notices.suggested(policy._search_symbol(tool, event['args']))
        # The shared Claude prefix renders a preload claim that Codex does not support.
        context = context.replace('The installer preloads SWELSP schemas; call the tools directly. ',
                                  'If deferred, discover SWELSP tools with tool search first. ')
    else:
        return {}
    if not context:
        return {}
    # Codex 0.142.5 renders systemMessage as "warning: ..." but always shows the
    # context as "hook context: ...", so the notice leads the context instead.
    return {'hookSpecificOutput': {'hookEventName': hook, 'additionalContext': f'{notice}\n{context}'}}


def main() -> int:
    try:
        result = handle(json.load(sys.stdin))
    except Exception as exc:
        print(f'SWELSP Codex hook unavailable: {exc}', file=sys.stderr)
        result = {}
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
