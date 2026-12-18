"""Adapt Mini-SWE-Agent environment observations to SWELSP hook policies."""
from pathlib import Path
import logging
import time

from swelsp_core.hooks.grep import GrepHook
from swelsp_core.hooks.trace import MSE_TRACE, enrich_trace
from swelsp_core.trace_client import analyze_trace

logger = logging.getLogger(__name__)

class GrepEnrichEnv:
    """Environment wrapper; hook decisions live in swelsp_core.hooks."""
    _TIMEOUT_S = 90

    def __init__(self, inner, worktree, instance_id: str):
        self._inner = inner
        self._worktree = Path(worktree)
        self._instance_id = instance_id
        self._hook = GrepHook(worktree)
        self.grep_enrich_fired = 0
        self.grep_enrich_failed = 0

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def execute(self, action, *args, **kwargs):
        result = self._inner.execute(action, *args, **kwargs)
        _t0 = time.perf_counter()   # hook time accounting (post-execute only)
        try:
            self._maybe_enrich(action, result)
        except Exception:
            logger.exception("[%s] grep-enrich hook failed (observation left "
                             "unmodified)", self._instance_id)
            self.grep_enrich_failed += 1
        self.hook_calls = getattr(self, "hook_calls", 0) + 1
        self.hook_s = getattr(self, "hook_s", 0.0) + (time.perf_counter() - _t0)
        return result

    def _maybe_enrich(self, action, result) -> None:
        if not isinstance(action, dict) or not isinstance(result, dict):
            return
        if (action.get("tool_name") or "bash") != "bash":
            return
        output = result.get("output") or ""
        enriched = self._hook.apply(action.get("command") or "", output)
        if enriched != output:
            result["output"] = enriched
            self.grep_enrich_fired += 1


class TraceAutoEnrichEnv:
    """Environment wrapper; hook decisions live in swelsp_core.hooks."""
    _TIMEOUT_S = 90

    def __init__(self, inner, socket_path, worktree, instance_id: str):
        self._inner = inner
        self._socket_path = str(socket_path)
        self._worktree = str(worktree)
        self._instance_id = instance_id
        self.auto_trace_fired = 0
        self.auto_trace_failed = 0

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def execute(self, action, *args, **kwargs):
        result = self._inner.execute(action, *args, **kwargs)
        _t0 = time.perf_counter()   # hook time accounting (post-execute only)
        try:
            self._maybe_enrich(action, result)
        except Exception:
            logger.exception("[%s] auto-trace hook failed (observation left "
                             "unmodified)", self._instance_id)
            self.auto_trace_failed += 1
        self.hook_calls = getattr(self, "hook_calls", 0) + 1
        self.hook_s = getattr(self, "hook_s", 0.0) + (time.perf_counter() - _t0)
        return result

    def _maybe_enrich(self, action, result) -> None:
        if not isinstance(action, dict) or not isinstance(result, dict):
            return
        enriched = enrich_trace(
            result.get("output") or "", command=action.get("command") or "",
            returncode=result.get("returncode"), tool_name=action.get("tool_name") or "bash",
            policy=MSE_TRACE, worktree=self._worktree,
            analyze=lambda body: analyze_trace(body, self._socket_path, self._worktree, timeout=self._TIMEOUT_S),
        )
        self.auto_trace_failed += int(enriched.failed)
        if enriched.fired:
            result["output"] = enriched.output
            self.auto_trace_fired += 1
            logger.info("[%s] auto-trace enrichment fired (#%d)", self._instance_id, self.auto_trace_fired)
