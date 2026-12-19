"""inject — only ``inject.repomap`` (the aider repo-map tool used by the mini-swe-agent and OpenHands repo-map baselines) lives here now.

The 2026-06/07 subagent-injection harness (adapters, compat, run, run_batch, isolation) was removed;
nothing on the current experiment path imports it.
The module name is kept because vendored mini-swe-agent invokes ``python -m inject.repomap``.
"""
