"""Claude hook protocol around the shared navigation policy (no Node required)."""
from __future__ import annotations

import json
import os
import sys

from . import policy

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


def handle(data: dict) -> dict:
    if os.environ.get('SWELSP_CLAUDE_HOOK') == 'off':
        return {}
    hook = data.get('hook_event_name')
    event = dict(tool=data.get('tool_name', ''), args=data.get('tool_input') or {},
                 cwd=data.get('cwd') or os.getcwd(), session_id=data.get('session_id') or 'default')
    if hook == 'SessionStart':
        policy.evaluate({**event, 'phase': 'session_start'})
        context = GUIDANCE
    elif hook in ('PostToolUse', 'PostToolUseFailure'):
        # An attempted SWELSP call shows awareness, regardless of tool outcome.
        policy.evaluate({**event, 'phase': 'after'})
        return {}
    elif hook == 'PreToolUse':
        os.environ['SWELSP_POLICY_TOOL_PREFIX'] = 'mcp__swelsp__'
        context = policy.evaluate({**event, 'phase': 'before'}).reason
    else:
        return {}
    if context:
        return {'hookSpecificOutput': {'hookEventName': hook, 'additionalContext': context}}
    return {}


def main() -> int:
    try:
        print(json.dumps(handle(json.load(sys.stdin))))
    except Exception as exc:
        print(f'SWELSP hook unavailable; native tools remain usable: {exc}', file=sys.stderr)
    return 0
