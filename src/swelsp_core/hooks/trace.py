"""Trace enrichment policies; no SDK, process or environment dependencies."""
from dataclasses import dataclass
import re
from typing import Callable

MSE_TRACE_HINT = re.compile(
    r"(Traceback \(most recent call last\)"          # Python
    r"|^\s+at .+\.java:\d+\)"                        # Java
    r"|^\s+at .+\.(?:m?js|cjs|jsx|tsx?):\d+"         # JS/TS
    r"|panicked at|^\s+at \S+\.rs:\d+"               # Rust
    r"|goroutine \d+ \[|\S+\.go:\d+"                  # Go
    r"|\S+\.rb:\d+:in\s"                              # Ruby
    r"|\S+\.php\(\d+\)"                               # PHP
    r"|Assertion.*failed|FAILED|AssertionError)",     # generic test failure
    re.MULTILINE,
)


OC_TRACE_HINT = re.compile(
    r"Traceback \(most recent call last\)|^\s+at .+\(.+:\d+\)|"
    r"panic: |thread '.*' panicked|FAIL(ED)?\b|AssertionError|"
    r"\d+ (?:failing|failed)", re.M)
TRACE_CMD_RE = re.compile(
    r"\b(pytest|python -m pytest|tox|mocha|jest|vitest|npm (?:run )?test|"
    r"yarn test|go test|cargo test|gradle|mvn|phpunit|rspec|rake|ctest|"
    r"bundle exec)\b")


@dataclass(frozen=True)
class TracePolicy:
    tail: int
    hints: re.Pattern
    skip_existing: bool
    count_refs_failure: bool
    map_container_path: bool


MSE_TRACE = TracePolicy(20_000, MSE_TRACE_HINT, True, True, True)
OPENCODE_TRACE = TracePolicy(8_000, OC_TRACE_HINT, False, False, False)


@dataclass(frozen=True)
class TraceResult:
    output: str
    fired: bool = False
    failed: bool = False


def enrich_trace(output: str, *, command: str, returncode: int | None,
                 tool_name: str = "bash", policy: TracePolicy,
                 worktree: str, analyze: Callable[[str], tuple[int, str]]) -> TraceResult:
    if tool_name != "bash" or returncode in (0, None) or not output:
        return TraceResult(output)
    if policy.skip_existing and ("analyze_trace" in command or "TRACE FRAMES" in output or "AUTO TRACE ANALYSIS" in output):
        return TraceResult(output)
    body = output[-policy.tail:]
    if not policy.hints.search(body):
        return TraceResult(output)
    if policy.map_container_path and worktree and worktree != "/testbed":
        body = body.replace("/testbed/", worktree.rstrip("/") + "/")
    rc, response = analyze(body)
    enriched = (response or "").strip()
    if rc != 0 or not enriched:
        return TraceResult(output, failed=True)
    failed = policy.count_refs_failure and bool(re.search(
        r"(?m)^  refs:     \(refs query unavailable\) \[trace_refs_failed\]$", enriched))
    failed = failed or "[trace_lsp_budget_exhausted]" in enriched
    if "TRACE FRAMES" not in enriched:
        return TraceResult(output, failed=failed)
    return TraceResult(output + "\n\nAUTO TRACE ANALYSIS (structured frame map of the failure above)\n" + enriched + "\n", True, failed)
