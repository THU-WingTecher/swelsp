<div align="center">

# 🧪 SWELSP Research Guide

[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)](#1-setup)
[![Frameworks](https://img.shields.io/badge/frameworks-Mini--SWE--Agent%20%C2%B7%20OpenHands%20%C2%B7%20Claude%20Code-6A1B9A)](#2-framework-integration)

[⬅️ Back to README](../README.md) · [📝 Cite](#-citation)

</div>

This repository supplies the navigation tools and agent adapters. This guide covers integrating them into agent frameworks, verifying the language server, and configuring languages and analysis scope.

## 1️⃣ Setup

Linux, Python 3.12+ (with `pidfd_open`), Git, uv, and the language toolchains for the languages you analyze.

```bash
git clone --recursive https://github.com/THU-WingTecher/swelsp.git && cd swelsp
make setup                                   # creates .venv and installs swelsp in editable mode
export SWELSP_ROOT="$PWD" SWELSP_PYTHON="$PWD/.venv/bin/python"
export SERENA_PY=/path/to/python             # an interpreter with Serena's dependencies, e.g. from `uv tool install serena-agent==1.1.2`
```

- Record `git rev-parse HEAD` and `status --short` for this repo and `vendor/serena-fork`.
- Use the project forks — not upstream Serena or PyPI mini-swe-agent. Check `swelsp_core.__file__` / `solidlsp.__file__` in the interpreters that actually run.
- **Versions:** core `33f7352`, Serena fork `daa98c404a96a9b2afc0a307defb3e872cc797b4`. The Claude one-step installer still pins Serena `6d0f3c5`, which lacks the latest Go/Vue/TS fixes — install the local fork instead.
- **Not supported:** the swe-pruner (SWE-QA output-pruning) baseline is not included in this release — no `vendor/swe-pruner` submodule; `src/swe_pruner_client.py` and the OpenHands pruner tests are kept for reference only.

## 2️⃣ Framework integration

Tool surface: `get_code_overview(relative_path)`, `read_def(name_path_pattern, relative_path?, show_all?)`, `find_refs(name_path, keyword_filter?)`. Definition/reference queries accept batches.

### 🤖 Mini-SWE-Agent

- `swelsp_core.adapters.miniswe.hooks` provides `GrepEnrichEnv` and `TraceAutoEnrichEnv` around `env.execute`.

Enable the native tools with `model.swelsp_native_tools: true` in the mini-swe-agent model config.

### 🙌 OpenHands

- Custom SDK use: `bind_repo(repo, socket)` + `register_swelsp_tools()` from `swelsp_core.adapters.openhands.tools`, exposing `swelsp_get_code_overview`, `swelsp_read_def`, `swelsp_find_refs`.
- OH may return `unavailable`/`failed` observations instead of aborting — check them.

### 🟠 Claude Code

`swelsp install claude-code --project PATH` sets `alwaysLoad: true`, so schemas load up front (validated with Claude Code 2.1.325). Deferred loading needs ToolSearch first; keep the two as separate treatments.

## 3️⃣ Verify the language server before any model call

> 🚨 A language server that fails to start is an **infrastructure error**, never “no matches”. Socket `__ping__` and MCP `tools/list` prove transport only; require the raw-symbol probe below.

```bash
export PROJECT=/absolute/target-checkout PROBE_DIR="$(mktemp -d /tmp/swelsp-probe.XXXXXX)"
export SERENA_CWD="$PROJECT" SERENA_SOCKET="$PROBE_DIR/bridge.sock"
export PYTHONPATH="$SWELSP_ROOT/src:$SWELSP_ROOT/vendor/serena-fork/src"
"$SERENA_PY" -m serena_agent.bridge "$PROJECT" "$SERENA_SOCKET" >"$PROBE_DIR/bridge.log" 2>&1 & BRIDGE_PID=$!

"$SERENA_PY" -m serena_agent.warmup --root "$PROJECT"                       # list candidate files
"$SERENA_PY" -m serena_agent.warmup --root "$PROJECT" --socket "$SERENA_SOCKET" --file src/example.py
printf '%s\n' '{"name_path_pattern":"KnownSymbol","relative_path":"src/example.py"}' | "$SWELSP_PYTHON" -m swelsp_core.cli call read_def
printf '%s\n' '{"name_path":"KnownSymbol"}' | "$SWELSP_PYTHON" -m swelsp_core.cli call find_refs

kill -TERM "$BRIDGE_PID"; wait "$BRIDGE_PID"
```

- Require rc=0 and `semantic_ready: true` on a known nonempty file; probe every language in a mixed repo.
- Compare a known definition and a known caller against source. Output marked “text matches, not confirmed LSP references” is a fallback, not semantic coverage.
- `scripts/serena_bridge.sh` may clear `.serena` unless `SWELSP_KEEP_SERENA_CACHE=1`. Warmup defaults to 900 s; `SWELSP_LS_WARMUP_TIMEOUT=0` or a “proceeding degraded” exit is not acceptance.

| Symptom | Check |
|---|---|
| Missing / refused socket | Project/socket binding, bridge PID and log, interpreter imports |
| `not initialized`, LS exit | Bridge/LS stderr, language in `.serena/project.yml`, toolchain versions, cache permissions |
| Probe fails on live transport | Known nonempty in-scope file, language detection, dependencies, indexing — don't start the model |
| TS empty references | Project dependencies and tsconfig; old pins lack the retry fix |
| Go symbol missing | `go env`, modules, build tags, gopls flags; use receiver paths like `RouterGroup/combineHandlers` |
| Java empty symbols | JDK, Maven/Gradle plugins, JDTLS import logs |
| Timeout, live bridge | Separate indexing from model/API/Docker delay; retry only under a declared policy |
| Host OK, container fails | Mounted hashes, libraries, UID/permissions, socket mapping inside the image |

## 4️⃣ Languages and scope

Adapters (see `vendor/serena-fork/src/solidlsp/ls_config.py`): Pyright (Python), typescript-language-server/vtsls (JS/TS), Vue, Flow, gopls (Go), Eclipse JDTLS (Java), rust-analyzer (Rust), Intelephense (PHP), clangd (C/C++), ruby-lsp (Ruby). Each needs its own toolchain and project dependencies; report the server and version actually used.

```bash
"$SWELSP_PYTHON" -m swelsp_core.cli scope --project "$PROJECT" --show
"$SWELSP_PYTHON" -m swelsp_core.cli scope --project "$PROJECT" --mode full      # or --mode project
"$SWELSP_PYTHON" -m swelsp_core.cli scope --project "$PROJECT" --mode custom --include src --include tests
```

Scope is saved in `.swelsp/analysis-scope.json`; restart the bridge to apply. `full`/`custom` overlay Python/JS/TS config without rewriting it. Freeze scope as an experimental variable.

---

## 📝 Citation

If SWELSP helps your research, please cite our paper:

<!-- Keep this block identical in README.md and docs/RESEARCH-README.md. -->

```bibtex
@inproceedings{go2027swelsp,
  title     = {{swelsp}: Symbol-Indexed Navigation for Efficient Coding Agents},
  author    = {Go, Gwihwan and Wang, Yujue and Zhou, Chijin and Zhang, Quan and Chen, Zhenpeng and Jiang, Yu},
  booktitle = {International Conference on Learning Representations (ICLR)},
  year      = {2027},
  url       = {https://github.com/THU-WingTecher/swelsp}
}
```
