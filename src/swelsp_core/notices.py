"""One-line hook notices shown to the user (`systemMessage`) in Claude Code and Codex.

The model-facing text stays in `additionalContext`; these lines say what SWELSP did.
"""
from __future__ import annotations


def ready(tools) -> str:
    return f"swelsp ready · {len(tools)} tools: {', '.join(tools)}"


def suggested(symbol: str) -> str:
    call = f'find_refs("{symbol}")' if symbol else "find_refs"
    return f"swelsp suggested {call} to the agent"


def added(count: int) -> str:
    return f"swelsp automatically added {count} symbol definition{'' if count == 1 else 's'}"
