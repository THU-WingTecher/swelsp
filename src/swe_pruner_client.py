"""Lightweight SWE-Pruner HTTP client for the pilot runner.

Calls the swe-pruner FastAPI server to prune command outputs based on
a context_focus_question extracted from the agent's LLM response.
"""
from __future__ import annotations

import logging
import os
import re

import requests

logger = logging.getLogger("swe_pruner_client")


class PrunerClient:
    def __init__(self, url: str | None = None, threshold: float = 0.5,
                 timeout: float = 120.0, retries: int = 3,
                 min_chars: int = 500, chunk_overlap_tokens: int = 50):
        self.url = url or os.environ.get("PRUNER_URL", "http://localhost:8000/prune")
        self.threshold = threshold
        self.timeout = timeout
        self.retries = retries
        self.min_chars = min_chars
        self.chunk_overlap_tokens = chunk_overlap_tokens
        self.session = requests.Session()
        self.session.headers.update({"Content-Type": "application/json"})
        self.total_calls = 0
        self.total_pruned = 0

    def prune(self, code: str, query: str) -> dict:
        if not query or len(code) <= self.min_chars:
            return {"pruned_code": code, "was_pruned": False}

        payload = {
            "code": code,
            "query": query,
            "threshold": self.threshold,
            "always_keep_first_frags": False,
            "chunk_overlap_tokens": self.chunk_overlap_tokens,
        }
        last_error = None
        for attempt in range(max(self.retries, 1)):
            try:
                resp = self.session.post(self.url, json=payload, timeout=self.timeout)
                resp.raise_for_status()
                data = resp.json()
                self.total_calls += 1
                origin = data.get("origin_token_cnt", 0)
                left = data.get("left_token_cnt", 0)
                if origin > 0 and left < origin:
                    self.total_pruned += 1
                return {
                    "pruned_code": data.get("pruned_code", code),
                    "was_pruned": origin > 0 and left < origin,
                    "score": data.get("score", 0.0),
                    "origin_token_cnt": origin,
                    "left_token_cnt": left,
                }
            except Exception as exc:
                last_error = exc
                logger.debug("Pruner attempt %d failed: %s", attempt + 1, exc)

        logger.warning("Pruner failed after %d retries: %s", self.retries, last_error)
        return {"pruned_code": code, "was_pruned": False, "error": str(last_error)}


_CFQ_PATTERN = re.compile(
    r"```\s*\n.*?\n```\s*"
    r"<context_focus_question>\s*(.*?)\s*</context_focus_question>",
    re.DOTALL | re.IGNORECASE,
)


def extract_context_focus_question(content: str) -> str | None:
    m = _CFQ_PATTERN.search(content)
    if m and m.group(1).strip():
        return m.group(1).strip()
    return None


class PrunerEnvWrapper:
    """Environment wrapper that prunes bash outputs using swe-pruner.

    Drop-in replacement for LocalEnvironment / DockerEnvironment — wraps
    execute() to intercept output and prune it when a context_focus_question
    was extracted from the agent's last response.
    """

    def __init__(self, inner, pruner_client: PrunerClient):
        self._inner = inner
        self._pruner = pruner_client
        self._pending_question: str | None = None

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def set_context_focus_question(self, question: str | None):
        self._pending_question = question

    def execute(self, action, *args, **kwargs):
        result = self._inner.execute(action, *args, **kwargs)
        if self._pending_question and isinstance(result, dict):
            text = result.get("output", "")
            if text:
                pruned = self._pruner.prune(text, self._pending_question)
                if pruned.get("was_pruned"):
                    result["output"] = (
                        "Filtered some irrelevant parts judged by your "
                        "context_focus_question, good try! Filtered Output:\n"
                        + pruned["pruned_code"]
                    )
                    result["pruned_stats"] = {
                        "score": pruned.get("score", 0.0),
                        "origin_token_cnt": pruned.get("origin_token_cnt", 0),
                        "left_token_cnt": pruned.get("left_token_cnt", 0),
                    }
                else:
                    result["output"] = (
                        "All outputs are judged as relevant! Output:\n" + text
                    )
            self._pending_question = None
        return result
