"""Lightweight JSONL tracing hooks for mini-swe-agent runs."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any


def _env_on(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _truncate(value: Any, limit: int = 1000) -> Any:
    if isinstance(value, str) and len(value) > limit:
        return value[:limit] + f"\n...[truncated {len(value) - limit} chars]"
    return value


def _action_summary(action: dict) -> dict:
    return {
        "tool_name": action.get("tool_name") or "bash",
        "tool_call_id": action.get("tool_call_id"),
        "command": _truncate(action.get("command", ""), 500),
    }


class AgentTraceHook:
    """Append compact, analysis-friendly run events to a JSONL file."""

    def __init__(self, path: Path | None):
        self.path = path
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_settings(cls, trace_path: Path | None, trace_enabled: bool) -> AgentTraceHook:
        env_path = os.getenv("MSWEA_TRACE_PATH") or os.getenv("MSWEA_SWELSP_TRACE_PATH")
        if trace_path:
            return cls(Path(trace_path))
        if env_path:
            return cls(Path(env_path))
        if trace_enabled or _env_on("MSWEA_TRACE_ENABLED") or _env_on("MSWEA_SWELSP_TRACE_ENABLED"):
            return cls(Path("events.jsonl"))
        return cls(None)

    @property
    def enabled(self) -> bool:
        return self.path is not None

    def emit(self, event_type: str, **payload: Any) -> None:
        if not self.path:
            return
        row = {"type": event_type, "timestamp": time.time()}
        for key, value in payload.items():
            row[key] = _truncate(value)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")

    def emit_model_response(self, *, n_calls: int, cost: float, message: dict) -> None:
        actions = message.get("extra", {}).get("actions", [])
        self.emit(
            "model_response",
            n_model_calls=n_calls,
            model_cost=cost,
            action_count=len(actions),
            actions=[_action_summary(a) for a in actions],
        )

    def emit_tool_use(self, action: dict) -> None:
        self.emit("tool_use", **_action_summary(action))

    def emit_tool_result(self, action: dict, output: dict) -> None:
        self.emit(
            "tool_result",
            tool_name=action.get("tool_name") or "bash",
            tool_call_id=action.get("tool_call_id"),
            returncode=output.get("returncode"),
            output_chars=len(output.get("output") or ""),
            exception_info=_truncate(output.get("exception_info") or "", 500),
        )


__all__ = ["AgentTraceHook"]
