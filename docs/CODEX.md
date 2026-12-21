# Codex CLI setup

SWELSP adds three semantic navigation tools and context-only hooks to **Codex CLI**. This integration uses Codex's native project MCP and lifecycle hooks; it does not require a plugin or change the Claude Code integration.

## Install

Requirements: Linux, Python 3.12+, Git, Node.js/npm, internet access, and a logged-in Codex CLI. Language servers may download dependencies on first use. The Python path is tested on Linux; other languages retain their existing server requirements.

```bash
npm install -g @openai/codex
codex login
git clone https://github.com/THU-WingTecher/swelsp.git
cd swelsp
python3 scripts/install_codex.py --project /absolute/path/to/your/project
```

If Codex is already installed and logged in, skip the first two commands.

The installer checks that `codex` is on PATH, creates `~/.local/share/swelsp/codex-venv`, installs SWELSP and its pinned Serena dependency, and asks which files to index. For noninteractive setup, append `--mode project`, `--mode full`, or `--mode custom --include src --include tests`. Use `--venv /absolute/path` for a separate environment.

Start a **new Codex session in your target project**. Trust the project when prompted, then review and approve the three SWELSP hook commands. Project trust and hook trust are separate: approving the project alone does not enable untrusted hook commands. Use `/hooks` to review hook status and `/mcp` to inspect `swelsp`. Restart after installation or changing scope.

The installer never grants hook trust, changes your model, or weakens sandbox/approval settings. If your organization disables MCP or hooks, its policy still applies. Keep the configured environment available; changing its path requires reinstalling and reviewing the changed hook commands.

## Verify

Ask Codex:

> Use SWELSP to outline a small source file, read one function definition, and find its callers. Report each tool result and any error. Do not edit files.

Approve the navigation tool calls when Codex asks. Noninteractive `codex exec` cannot answer approval prompts; use an interactive session first or explicitly approve only the reviewed navigation tools in your own automation configuration. The installer leaves tool approval policy unchanged.

Expected tools:

| Tool | Main arguments |
| --- | --- |
| `get_code_overview` | `relative_path` (file or bounded directory) |
| `read_def` | `name_path_pattern`, optional `relative_path` |
| `find_refs` | `name_path` |

Codex can defer MCP schemas. It should discover SWELSP with **tool search**, then call the registered tools; this integration does not promise upfront schema loading. MCP startup exposes the tools; the language server starts on first use. A successful MCP connection alone does not prove language-server queries work.

`SessionStart` adds brief tool guidance. `PreToolUse` adds at most one reminder before a source-search/read shell command, and goes quiet after an attempted SWELSP navigation call, even if that call fails. `PostToolUse` lists the function or class enclosing each `rg`/`grep` hit (parsed locally; no language server). This needs line numbers in the output: use `rg -n` or `grep -n`; a search without them adds nothing. Unlike the reminder, it runs after every such search. Each hook's context starts with one line saying what SWELSP did, such as `swelsp automatically added 4 symbol definitions`; Codex shows it as `hook context:`. Hooks return context only: no allow/deny decisions, approval gates, or tool blocking. Hook failures return empty context. Resume retains the session's reminder state.

## Proxies

Codex starts MCP servers with a minimal environment, so proxy variables from your shell do not reach SWELSP by default. The installer forwards them explicitly in the managed `.codex/config.toml` block:

```toml
env_vars = ["HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "no_proxy", "all_proxy"]
```

Only variables set when you launch Codex are passed on. Behind a proxy, export them before starting Codex so language servers can download their dependencies on first use. Projects installed before this change need `scripts/install_codex.py` re-run to pick it up.

## Upgrade

Pull the latest SWELSP and re-run `scripts/install_codex.py` for each project; new hooks are only registered when you re-run it. Codex then reports the changed hooks: open `/hooks` and trust them, including the new `PostToolUse` hook. Until you do, search results get no definition list.

## Files and maintenance

| Project file | Managed content |
| --- | --- |
| `.codex/config.toml` | `# swelsp:begin` / `# swelsp:end` block registering the MCP server |
| `.codex/hooks.json` | SWELSP `SessionStart`, `PreToolUse` and `PostToolUse` (Bash) commands |
| `.swelsp/analysis-scope.json` | Language-server analysis scope |

Other MCP servers, hooks, and TOML text are preserved. Existing config files receive a `.swelsp-backup` sibling on first install; repeated installation replaces SWELSP's own entries. An existing **unmanaged** `mcp_servers.swelsp` entry must be reconciled explicitly. `AGENTS.md`, `CLAUDE.md`, `.mcp.json`, `.claude/`, and user-global Codex configuration are not edited. The analysis scope is shared if both agents use this project.

After SWELSP is installed, you can register another project without reinstalling dependencies:

```bash
~/.local/share/swelsp/codex-venv/bin/python -m swelsp_core.cli install codex \
  --project /absolute/path/to/another/project --mode project
```

To omit hook annotations, launch with `SWELSP_CODEX_HOOK=off codex`; MCP remains usable. To uninstall the integration, remove only the managed TOML block and hook handlers whose command ends with `-m swelsp_core.codex_hook`. Preserve unrelated entries and shared scope if Claude Code still uses it. Do not blindly restore an old backup over later user changes.

## Troubleshooting

- **No MCP server:** check project trust, `/mcp`, the absolute interpreter path, and `.codex/config.toml`. Restart Codex. `codex mcp list` is a configuration check, not a semantic probe.
- **No hook guidance:** check `/hooks` for disabled/untrusted commands, project or global `features.hooks = false`, and `SWELSP_CODEX_HOOK=off`. Review newly changed commands explicitly.
- **First query slow or failed:** allow the language server to initialize; check dependency downloads, scope, and the tool's error. Do not interpret infrastructure failures as “no references.” See the [research troubleshooting guide](RESEARCH-README.md).
- **Language server downloads fail behind a proxy:** export the proxy variables before launching Codex, and re-run the installer if the project was set up before proxy forwarding was added. See [Proxies](#proxies).

The integration contracts are in the official [Codex source](https://github.com/openai/codex/tree/main/codex-rs), including its [hook schemas](https://github.com/openai/codex/tree/main/codex-rs/hooks/schema/generated) and [MCP configuration types](https://github.com/openai/codex/blob/main/codex-rs/config/src/mcp_types.rs).
