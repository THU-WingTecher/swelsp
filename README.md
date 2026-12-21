<div align="center">

<img src="docs/assets/swelsp_logo_transparent.png" alt="SWELSP logo" width="240">

# SWELSP

### Help your coding agent find code by what it *means*, not by `grep` alone.

[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-3776AB?logo=python&logoColor=white)](#-quick-start)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**[Quick Start](#-quick-start)** · **[Compatibility](#-compatibility)** · **[What you get](#-what-you-get)** · **[Results](#-real-world-results)** · **[FAQ](#-faq--troubleshooting)** · **[Research](docs/RESEARCH-README.md)** · **[Docs](#-documentation--license)** · **[Cite](#-citation)**

</div>

---

## 🤔 Sound familiar?

You ask Claude Code *"who calls this function?"* and watch it run `grep` … then `sed -n '120,180p'` … then another `grep` … then read a whole file it didn't need.

Your language server **already knows** where every symbol is defined and who references it. Your agent just doesn't habitually ask it.

**SWELSP closes that gap.** One installer command gives Claude Code three LSP-powered navigation tools, tells it how to use them in `CLAUDE.md`, and adds gentle hooks that suggest them at the right moment. Your agent keeps every native tool — it simply gains a faster path to definitions and callers.

---

## 🧩 Compatibility

| Agent platform | Python | Go | JS / TS | Java | C | C++ | Ruby | Rust | PHP |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Claude Code** | ✅ | ✅ | ✅ | ❌ | 🔄 | 🔄 | 🔄 | 🔄 | 🔄 |
| **Codex CLI** | ✅ | ✅ | ✅ | ❌ | 🔄 | 🔄 | 🔄 | 🔄 | 🔄 |
| **OpenHands** | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| **mini-swe-agent** | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

<sub>✅ Supported and tested · 🔄 In progress · ❌ Not supported</sub>

- **OpenHands & mini-swe-agent** — validated across all nine languages in our SWE-bench Multilingual and SWE-QA experiments.
- **Claude Code** — the primary target. Python, Go, and JS/TS are tested on real projects (Requests, Flask, gin, Prometheus, Express, NestJS). C, C++, Ruby, Rust, and PHP have language-server support and are being tested in Claude Code. Java is not supported due to JDTLS issues.
- **Codex CLI** — supported through project MCP tools and context-only hooks. Python, Go, and JS/TS are tested on Linux on real projects (click, gin, ky). C, C++, Ruby, Rust, and PHP use the same language servers but are not yet validated in Codex. Behind an HTTP proxy, see [docs/CODEX.md](docs/CODEX.md#proxies).

---

## ✨ What you get

| | |
| --- | --- |
| 🔍 **Three semantic tools** | `get_code_overview`, `read_def`, `find_refs` — symbols, definitions, and callers straight from the language server |
| ⚡ **One-command setup** | A single script creates an isolated venv and merges config into your project — existing settings are preserved and backed up |
| 🤝 **Nudges, never blocks** | A one-time hint suggests SWELSP during exploration and stops once SWELSP is used. After every search with line numbers, hooks name the function or class around each hit and tell you in one line (*swelsp automatically added 4 symbol definitions*). `grep`, `Read`, and Bash still work immediately |
| 🎯 **You choose the scope** | Index tests too, even when Pyright's `include = ["src"]` would hide them — without rewriting your project config |
| 📊 **Measured results** | Paired runs with/without SWELSP on Requests, gin, Prometheus, and Express ([results](#-real-world-results)) |

---

## 🚀 Quick Start

**Using Codex CLI?** See the [Codex installation guide](docs/CODEX.md) for project MCP tools and context-only hooks.

> **You'll need:** Linux · Python 3.12+ · Git · internet access · [Claude Code](https://code.claude.com) installed and logged in
>
> **Go projects** also need `gopls` on your `PATH`: `go install golang.org/x/tools/gopls@latest`, then add `$(go env GOPATH)/bin` to `PATH`. The installer warns if it can't find it.

**1️⃣ Clone SWELSP**

```bash
git clone https://github.com/THU-WingTecher/swelsp.git
cd swelsp
```

**2️⃣ Connect your project** (use an absolute path)

```bash
python3 scripts/install_claude_code.py --project /absolute/path/to/project
```

You'll be asked how much of your project to index: **project settings** (default), **whole project**, or **custom paths**.

<details>
<summary>📦 What the installer changes (click to expand)</summary>

| File | Change |
| --- | --- |
| `~/.local/share/swelsp/venv` | Isolated environment with SWELSP + the pinned Serena fork |
| `.mcp.json` | Registers the `swelsp` MCP server (schemas load upfront via `alwaysLoad`) |
| `CLAUDE.md` | Adds a managed `<!-- swelsp:begin/end -->` block; your text outside it is untouched |
| `.claude/settings.local.json` | Adds context-only guidance hooks |

Other MCP servers and hooks are preserved, existing files get a `.swelsp-backup` sibling on first install, and re-running the installer never duplicates entries.

**Scripted / CI-style setup** — pass the scope explicitly:

```bash
python3 scripts/install_claude_code.py --project /absolute/path/to/project \
  --mode custom --include src --include tests
```

</details>

**3️⃣ Start Claude Code**

```bash
cd /absolute/path/to/project
claude
```

On first launch Claude Code asks two questions. **Neither default is the one you want**, so use the arrow keys before pressing Enter:

| Prompt | Choose | If you just press Enter |
| --- | --- | --- |
| Folder trust (*"This folder configures hooks…"*) | **Yes, I trust this folder** | Claude Code exits |
| *"New MCP server found in this project: swelsp"* | **Use this MCP server** | SWELSP stays disabled for this project ([how to fix](#-faq--troubleshooting)) |

Check that `/mcp` lists `swelsp`, then try:

> 💬 *"Find the definition of a function in this project, explain it, and show its callers."*

🎉 That's it. Watch for `mcp__swelsp__read_def` and `mcp__swelsp__find_refs` in the transcript.

---

## 👀 See the difference

Same task, paired runs — tracing how `HTTPAdapter.send` is reached in **Requests**:

```text
❌ Without SWELSP  ($0.082)                 ✅ With SWELSP  ($0.074)
──────────────────────────────              ──────────────────────────────
Bash: locate the method                     read_def("HTTPAdapter/send")
Bash: read its body                         find_refs("HTTPAdapter/send")
Bash: hunt for callers                      Bash: one focused check
```

Both runs correctly traced `Session.request` → `Session.send` → `adapter.send`. The difference: SWELSP joins the method body to its callers **directly**, without repeated location searches.

---

## 🛠️ How it works

![SWELSP workflow: language-server backend, symbol enrichment, and semantic navigation tools](docs/assets/workflow-overview.png)
*Workflow from our paper: a shared language-server backend enables symbol-aware exploration. (The diagram shows research integrations for grep/traceback enrichment; the Claude Code installer uses non-intrusive context hooks.)*

**Code question → Symbol overview → Definition → References → Focused context**

1. **LSP backend** — tool calls are routed through our [Serena fork](https://github.com/Gwihwan-Go/serena) to your project's language servers.
2. **Smart nudges** — a one-time hint suggests semantic tools during exploration without blocking native tools and stops once SWELSP is used; search results keep getting their enclosing definitions.
3. **Custom scope** — strict project configs (like Pyright's `include = ["src"]`) no longer silently hide directories like `tests/` from the index.

| Tool | What it returns | Main input |
| --- | --- | --- |
| 🗺️ `get_code_overview` | Symbols in a file or directory | `relative_path` |
| 📍 `read_def` | Definition of a named symbol | `name_path_pattern` (optional `relative_path`) |
| 🔗 `find_refs` | References and callers with file/line context | `name_path` |

*Exposed in Claude Code as `mcp__swelsp__…`. Other MCP clients can launch the server with `swelsp mcp`; `swelsp call` runs a tool from the CLI.*

---

## 📊 Real-world results

Paired runs on four open-source projects, **with vs. without SWELSP**:

| Project | Bash search/read calls | Reported session cost | Answer completeness |
| --- | :---: | :---: | :---: |
| 🐍 **Requests** (8 runs/arm) | 21 → 9 · **57% fewer** | $0.4561 → $0.3734 · **18% lower** | — |
| 🐹 **gin** (3 runs/arm) | 14 → 7 · **50% fewer** | $0.1564 → $0.1349 · **14% lower** | callers 4/5, 4/5, 5/5 → **5/5 ×3** |
| 🟨 **Express** (9 runs/arm) | 20 → 13 · **35% fewer** | $0.044 → $0.040 · **10% lower** | — |
| 🔥 **Prometheus** (3 runs/arm) | 19 → 9 · **53% fewer** | $0.1645 → $0.1676 · +1.9% | 15/15 in every run, both arms |

> 📌 **Read this before you quote a number:** these are **selected favorable scenarios**, not a representative benchmark or guaranteed savings. Samples are small and costs depend on caching. On large projects, cold starts and extra turns can offset search savings, and these runs do **not** show a wall-time speedup. Go runs used the local fixed Serena candidate, not the installer's older remote pin. Bash counts include mixed search/read commands.

🔬 Want to use SWELSP in your own agent experiments? See the [Research Guide](docs/RESEARCH-README.md).

<details>
<summary>🐍 <b>Python · Requests</b> — fewer shell searches, lower cost</summary>

8 runs per arm across navigation and refactoring tasks:

| Metric (summed across 8 runs) | Without SWELSP | With SWELSP | Impact |
| --- | ---: | ---: | ---: |
| **Bash search/read calls** | 21 | 9 | **57.1% fewer** |
| **SWELSP semantic calls** | 0 | 12 | **8/8 runs started with SWELSP** |
| **Native Read / Grep / Glob** | 4 | 0 | **100% fewer** |
| **All recorded tool calls** | 25 | 23 | **8% fewer** |
| **Reported session cost** | $0.4561 | $0.3734 | **18.1% lower** |

Semantic navigation complements shell access rather than replacing it — the agent opened with SWELSP in 8/8 runs, and still used Bash in 7/8 runs for follow-up tasks.

**Example — tracing `HTTPAdapter.send`:** both runs traced the API through `Session.request` and `Session.send` to `adapter.send`.

- **Without SWELSP ($0.082):** locate the method → read its body → hunt for callers. Three separate Bash search/read calls assembled the chain.
- **With SWELSP ($0.074):** `read_def("HTTPAdapter/send")` → `find_refs("HTTPAdapter/send")` → one focused Bash check. Definition and reference results supplied the starting points.

💡 **Why it helps:** direct symbol lookup joins the method body to its callers without repeated location searches.

</details>

<details>
<summary>🐹 <b>Go · gin</b> — complete caller lists with fewer searches</summary>

With `alwaysLoad` enabled, three runs per arm traced gin's handler chain:

| Metric (per-run mean unless noted) | Without SWELSP | With SWELSP |
| --- | ---: | ---: |
| Bash search/read calls (3-run total) | 14 | **7 (50% fewer)** |
| Reported session cost | $0.1564 | **$0.1349 (14% lower)** |
| Output tokens | 4,724 | **3,816 (19% fewer)** |
| Required callers found, by run | 4/5, 4/5, 5/5 | **5/5, 5/5, 5/5** |

- **Without (gc2):** recursive grep for handler fields → repeated sed ranges and follow-up grep. Four Bash calls reconstructed the chain; the answer missed one test caller.
- **With (gs2):** `find_refs("RouterGroup/combineHandlers")` → batched `read_def` for the chain. Three focused Bash checks completed the explanation, with all five callers found.

💡 **Why it helps:** receiver-aware references identify callers that a production-only grep can miss.

</details>

<details>
<summary>🟨 <b>JavaScript · Express</b> — focused middleware and error-flow navigation</summary>

An earlier, **deferred-tool-loading** batch covered three simple tasks, three repeats each (9 runs per arm):

| Metric | Without SWELSP | With SWELSP |
| --- | ---: | ---: |
| Bash search/read calls (9-run total) | 20 | **13 (35% fewer)** |
| Mean reported session cost | $0.044 | **$0.040 (about 10% lower)** |
| Middleware task E1 mean cost (3 runs) | $0.051 | **$0.042 (18% lower)** |

- **Without (error-flow E2_1):** grep `logerror` → sed its body → search `onerror` and upstream handlers. Three Bash calls assembled the path.
- **With (E2_1):** ToolSearch → `find_refs("logerror")` → `read_def` for `logerror` and `handle`. One Bash check inspected the external finalhandler dependency.

💡 **Why it helps:** named references and definition bodies connect the error path with less shell searching.

</details>

<details>
<summary>🔥 <b>Go · Prometheus</b> — reverse call graphs for ambiguous names</summary>

Three runs per arm traced `memSeries.append*` with `alwaysLoad` enabled:

| Metric | Without SWELSP | With SWELSP |
| --- | ---: | ---: |
| Bash search/read calls (3-run total) | 19 | **9 (53% fewer)** |
| Mean reported session cost | $0.1645 | $0.1676 (+1.9%) |
| Mean output tokens | 4,662 | **4,047 (13% fewer)** |
| Required graph steps found | 15/15 in each run | **15/15 in each run** |

- **Without (pc1):** grep `append*` → filter unrelated matches → use awk to recover enclosing functions. Further grep/sed passes traced commit and WAL paths: five Bash calls.
- **With (ps1):** three `find_refs` calls for `memSeries/append`, `appendHistogram`, and `appendFloatHistogram`. Three Bash checks followed the returned callers through commit and WAL paths.

💡 **Why it helps:** symbol identity separates methods named `append` from unrelated text and Go's built-in `append`.

</details>

---

## ❓ FAQ & troubleshooting

<details>
<summary><b>Will SWELSP stop Claude from using grep or reading files?</b></summary>

No. Every native tool stays available immediately. Hooks add a one-time hint (at most once per session for source reads, Grep, Glob, or code-search Bash), and that hint stops after any SWELSP call. Separately, after every Grep or Bash `rg`/`grep` **with line numbers** (`-n`), they list the definition enclosing each hit, parsed locally in milliseconds; this does not stop after SWELSP calls. Each addition is announced in one line, e.g. `swelsp automatically added 4 symbol definitions`. Want no hints at all? Start Claude with `SWELSP_CLAUDE_HOOK=off`.
</details>

<details>
<summary><b>The first SWELSP call is slow — is something wrong?</b></summary>

Probably not. On first use, Serena starts your project's language server and may download language-specific dependencies. Later calls in the session reuse it. (This cold start is also why SWELSP doesn't promise wall-clock speedups.)
</details>

<details>
<summary><b>I don't see the tools in Claude Code.</b></summary>

1. **Rejected the server by mistake** (pressed Enter at *"New MCP server found"*)? Claude Code remembers that choice, and re-running the installer doesn't change it (the installer prints a warning). Reset it, then restart and choose **Use this MCP server**:
   ```bash
   cd /absolute/path/to/project
   claude mcp reset-project-choices
   ```
2. Check `/mcp` and `/hooks`, run `claude mcp list` from your project directory, and inspect Claude Code's MCP stderr logs.
3. Restart the session after installing — tool schemas load at session start.
4. Use a current Claude Code version (verified with 2.1.325).
</details>

<details>
<summary><b>SWELSP calls are refused in headless mode (<code>claude -p</code>).</b></summary>

Headless runs can't show a permission prompt, so tool calls that aren't explicitly allowed are refused, even after you approved the server. Allow the SWELSP tools:

```bash
claude -p "Who calls RouterGroup/handle?" --allowedTools "mcp__swelsp__*"
```

To allow them permanently for this project, add `"mcp__swelsp__*"` to `permissions.allow` in `.claude/settings.local.json`. The installer doesn't do this for you.
</details>

<details>
<summary><b>Installed fine, but results look empty or incomplete.</b></summary>

A successful install doesn't prove your language server and project dependencies work — verify a real definition and reference query. If a directory like `tests/` is missing, your project config may exclude it. Inspect and change the scope:

```bash
~/.local/share/swelsp/venv/bin/swelsp scope --project /path/to/project --show
~/.local/share/swelsp/venv/bin/swelsp scope --project /path/to/project --mode full
```

Then restart the SWELSP MCP server. Full/custom scope currently covers Pyright and TypeScript/JavaScript servers; other language servers keep their project settings.
</details>

<details>
<summary><b>Does it overwrite my config files?</b></summary>

No. Configuration is merged, other MCP servers and hooks are kept, and a different existing `swelsp` server is reported as a conflict rather than overwritten. Your Pyright/TypeScript config files are never rewritten. Don't commit the generated absolute paths or `.swelsp-backup` files to your repo.
</details>

<details>
<summary><b>How do I upgrade?</b></summary>

Pull the latest SWELSP and re-run the installer for each project; new hooks are only registered when you re-run it:

```bash
cd swelsp && git pull
python3 scripts/install_claude_code.py --project /absolute/path/to/project
```

Then restart Claude Code in the project. Codex users re-run `scripts/install_codex.py` instead and must trust the new `PostToolUse` hook in `/hooks` (see the [Codex guide](docs/CODEX.md#upgrade)).
</details>

<details>
<summary><b>How do I uninstall?</b></summary>

Remove the `swelsp` entry from `.mcp.json`, the hook commands ending in `swelsp_core.cli claude-hook` from `.claude/settings.local.json`, and the managed SWELSP block from `CLAUDE.md`. Close sessions before deleting `~/.local/share/swelsp/venv`. Don't blindly restore whole backup files over newer configuration.
</details>

---

## 📚 Documentation & license

| 📖 Guide | What's inside |
| --- | --- |
| [Codex Guide](docs/CODEX.md) | Install and verify SWELSP in Codex CLI |
| [Research Guide](docs/RESEARCH-README.md) | Integrate with Mini-SWE-Agent / OpenHands, verify language servers, configure languages and scope |

**License:** [MIT](LICENSE). Dependencies retain their respective licenses.

> 🔬 **Researcher?** Start with the [Research Guide](docs/RESEARCH-README.md) to plug SWELSP into Mini-SWE-Agent or OpenHands.

---

## 🙏 Acknowledgments

Thank you for your great work — SWELSP could not have been built without [Serena](https://github.com/oraios/serena), [mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent), and [OpenHands](https://github.com/OpenHands/OpenHands). We are deeply grateful to their authors and communities.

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
  url       = {https://arxiv.org/pdf/2612.29124}
}
```

<div align="center">

**Give your agent a map, not just a flashlight.** 🧭

</div>
