"""Minimal MCP stdio server backed by the portable swelsp runtime."""
from __future__ import annotations

import json
import os
import sys

from . import __version__
from .runtime import run_tool, project_cwd
from .spec import mcp_tools, tool_exposed
from .tool_manifest import resolve_tool_name

NEUTRAL_INSTRUCTIONS = (
    "Swelsp provides semantic code-navigation tools. Prefer "
    "read_def, get_code_overview, and find_refs over raw grep/read for source-code "
    "patterns, definitions, symbol bodies, and references. When the issue gives "
    "an error message, config key, string literal, or source text pattern but the "
    "exact file is unknown, try read_def for a symbol under the narrowest likely "
    "directory. Use get_code_overview for concrete source files, or for bounded "
    "directory overviews only when no useful symptom keyword or symbol is known. "
    "Prefer semantic navigation over raw grep/read for code discovery. For "
    "wide searches, unknown files or symbols, broad usage/caller tracing, or "
    "repository-wide discovery, use focused semantic lookup chains (overview -> "
    "definition -> references when relevant). If your harness provides a "
    "dedicated code-navigation agent, prefer delegating that heavyweight "
    "discovery to it; otherwise keep the search bounded and return concrete "
    "files, symbols, lines, and evidence."
)

EXPLORE_SUBAGENT_INSTRUCTIONS = (
    "Swelsp provides semantic code-navigation tools. Prefer "
    "read_def, get_code_overview, and find_refs over raw grep/read for source-code "
    "patterns, definitions, symbol bodies, and references. When the issue gives "
    "an error message, config key, string literal, or source text pattern but the "
    "exact file is unknown, try read_def for a symbol under the narrowest likely "
    "directory. Use get_code_overview for concrete source files, or for bounded "
    "directory overviews only when no useful symptom keyword or symbol is known. "
    "Main agents should use swelsp directly only for lightweight, bounded "
    "checks on already-known files, symbols, or narrow directories. Delegate "
    "heavyweight code discovery to an explore subagent when files or symbols "
    "are unknown, when searching across many files, when tracing broad usages "
    "or callers, or before repository-wide discovery. After explore returns concrete file/symbol/line "
    "evidence, the main agent can use swelsp for focused verification. "
    "Explore subagents should be semantic-first: start with swelsp rather than "
    "raw shell search for code navigation, chain focused swelsp lookups "
    "(overview -> definition -> references when relevant), and stop "
    "only after returning concrete files, symbols, lines, and evidence."
)


DELEGATION_GUIDE_TEXT = (
    "# SWELSP delegation strategy\n\n"
    "When the code-navigation work is HEAVYWEIGHT, delegate it to a sub-agent "
    "instead of doing it inline:\n"
    "- Spawn an explorer sub-agent via the `spawn_agent` tool (agent_type "
    "\"explorer\" if available) and hand it the discovery task.\n"
    "- The sub-agent should use the swelsp tools (get_code_overview, read_def, "
    "find_refs) plus bounded native file/text search when needed to return "
    "concrete files, symbols, lines, and evidence; the main agent then patches "
    "using that evidence.\n\n"
    "Delegate when: the target file or symbol is unknown, the search spans many "
    "files, you need broad usage/caller tracing, or you are about to do a "
    "repository-wide discovery sweep.\n\n"
    "Do NOT delegate (use swelsp directly inline) for lightweight bounded checks: "
    "an already-known file, an already-known symbol, a narrow directory, or a "
    "focused reference lookup.\n"
)

DELEGATION_TOOL_NAME = "delegation_guide"
DELEGATION_TOOL_SPEC = {
    "name": DELEGATION_TOOL_NAME,
    "description": (
        "Call this before starting complex or repository-wide code navigation to "
        "get the recommended delegation strategy (when to spawn an explorer "
        "sub-agent vs. use swelsp tools inline). Returns concrete delegation rules."
    ),
    "inputSchema": {"type": "object", "properties": {}},
}

DELEGATION_RESOURCE_URI = "swelsp://delegation-guide"
DELEGATION_RESOURCE = {
    "uri": DELEGATION_RESOURCE_URI,
    "name": "SWELSP delegation guide",
    "description": (
        "Recommended delegation strategy for code navigation: when to spawn an "
        "explorer sub-agent (spawn_agent) vs. use swelsp tools inline."
    ),
    "mimeType": "text/markdown",
}


# ---------------------------------------------------------------------------
# Generic MCP steering schemes (all env-gated, default off; pure MCP standard)
# ---------------------------------------------------------------------------

# Scheme 1: composite tool navigate_codebase (server orchestrates multi-step)
NAVIGATE_TOOL_NAME = "navigate_codebase"
NAVIGATE_TOOL_SPEC = {
    "name": NAVIGATE_TOOL_NAME,
    "description": (
        "One-shot semantic code navigation. Given a symbol or pattern (and "
        "optionally a file), the server orchestrates the full chain "
        "(candidate search -> get_code_overview -> read_def -> find_refs) and "
        "returns an aggregated result. Use this when you want to understand a "
        "symbol or locate code without issuing the individual swelsp calls "
        "yourself; ideal for unknown files/symbols and broad discovery."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "symbol name or text pattern to investigate"},
            "relative_path": {"type": "string", "description": "optional file or directory to scope the search"},
        },
        "required": ["query"],
    },
}

# Scheme B: deep_explore — server-side "explorer subagent": orchestrates the full
# discovery chain across discovered files and returns a synthesized evidence report.
DEEP_EXPLORE_TOOL_NAME = "deep_explore"
DEEP_EXPLORE_TOOL_SPEC = {
    "name": DEEP_EXPLORE_TOOL_NAME,
    "description": (
        "Delegate heavyweight code discovery to the server. Given a query (symbol, "
        "error text, or keywords) and optional scope, the server runs a full "
        "exploration chain internally — locate candidate files, "
        "overview them (get_code_overview), read the relevant definitions (read_def), "
        "and trace references (find_refs) — then returns one synthesized evidence "
        "report (files, symbols, line ranges, bodies). Use this instead of issuing "
        "many individual navigation calls or spawning a sub-agent: it offloads the "
        "multi-step discovery to the server in a single call. Ideal when the target "
        "file/symbol is unknown or the search is broad."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "symbol name, error text, or keywords to investigate"},
            "relative_path": {"type": "string", "description": "optional file or directory to scope the search"},
            "max_files": {"type": "integer", "description": "max candidate files to outline (default 3)"},
        },
        "required": ["query"],
    },
}

# Scheme 2: usage-pattern hints appended to existing tool descriptions
DESC_USAGE_HINTS = {
    "get_code_overview": (
        " USAGE: map a concrete source file before read_def. Use read_def first "
        "for error text, config keys, string literals, or source patterns; pass a "
        "directory/repo root only for bounded source-tree browsing when no narrower "
        "file or symbol is known."
    ),
    "read_def": " USAGE: use after get_code_overview to fetch a specific symbol body; follow with find_refs to see its callers.",
    "find_refs": (
        " USAGE: use once the target symbol is known to trace callers/usages across the repo; "
        "add keyword_filter=\"kw1,kw2\" to keep callers whose body contains every keyword."
    ),
}

# Scheme 3: next-step tip appended to tool return values
CHAIN_TIPS = {
    "get_code_overview": "Tip: pick a relevant symbol above and call read_def(relative_path=<file>, name_path_pattern=<symbol>) for its implementation.",
    "read_def": "Tip: to see who uses this symbol, call find_refs(name_path=<symbol>).",
    "find_refs": "Tip: inspect a caller with read_def on the caller file if you need its body.",
}

# Scheme 4: lightweight onboarding tool get_exploration_strategy
STRATEGY_TOOL_NAME = "get_exploration_strategy"
STRATEGY_TOOL_SPEC = {
    "name": STRATEGY_TOOL_NAME,
    "description": (
        "Call this once at the start to get a recommended exploration strategy "
        "tailored to the current project's structure. Lightweight: inspects the "
        "project layout and returns concrete next steps using the swelsp tools. "
        "Does not persist anything."
    ),
    "inputSchema": {"type": "object", "properties": {}},
}


def _env_on(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _navigate_codebase(args: dict) -> str:
    query = str(args.get("query") or args.get("symbol") or "").strip()
    rel = str(args.get("relative_path") or "").strip()
    is_file = bool(rel) and "." in os.path.basename(rel)
    sections = []

    def step(label, name, a):
        try:
            r = run_tool(name, a)
            sections.append(f"## {label}\n{r.text.strip() or '(no output)'}")
        except Exception as exc:  # noqa: BLE001 - aggregate best-effort
            sections.append(f"## {label}\n(error: {exc})")

    if is_file:
        step(f"get_code_overview {rel}", "get_code_overview", {"relative_path": rel})
    rd = {"name_path_pattern": query}
    if rel:
        rd["relative_path"] = rel
    step(f"read_def {query!r}", "read_def", rd)
    step(f"find_refs {query!r}", "find_refs", {"name_path": query})
    return "\n\n".join(sections)


def _deep_explore(args: dict) -> str:
    """Server-side explorer: discover files -> outline -> read_def -> find_refs -> synthesize."""
    import re as _re
    query = str(args.get("query") or "").strip()
    rel = str(args.get("relative_path") or "").strip()
    try:
        max_files = max(1, min(int(args.get("max_files", 3)), 6))
    except (TypeError, ValueError):
        max_files = 3
    sections, found_files = [], []

    def run(name, a):
        try:
            return run_tool(name, a).text.strip()
        except Exception as exc:  # noqa: BLE001
            return f"(error: {exc})"

    is_file = bool(rel) and "." in os.path.basename(rel)
    # 1) locate candidate files (unless a concrete file was given)
    if is_file:
        found_files = [rel]
    else:
        pat = run("read_def", {"name_path_pattern": query, "relative_path": rel or "."})
        sections.append(f"## candidate definitions {query!r}\n{pat or '(no output)'}")
        # extract candidate file paths (tokens with a slash and an extension)
        for m in _re.findall(r"[\w./-]+\.[A-Za-z0-9]+", pat):
            if "/" in m and m not in found_files:
                found_files.append(m)
            if len(found_files) >= max_files:
                break
    # 2) outline each candidate file
    for f in found_files[:max_files]:
        sections.append(f"## get_code_overview {f}\n{run('get_code_overview', {'relative_path': f}) or '(no output)'}")
    # 3) read the target definition
    rd = {"name_path_pattern": query}
    if is_file:
        rd["relative_path"] = rel
    sections.append(f"## read_def {query!r}\n{run('read_def', rd) or '(no output)'}")
    # 4) trace references
    sections.append(f"## find_refs {query!r}\n{run('find_refs', {'name_path': query}) or '(no output)'}")

    header = ("# deep_explore evidence report\n"
              f"query={query!r} scope={rel or '(repo)'} candidate_files={found_files[:max_files] or '(none)'}\n"
              "(This report was produced by the server running the full discovery chain; "
              "use it directly — no further navigation calls needed for these symbols.)\n")
    return header + "\n\n" + "\n\n".join(sections)


def _exploration_strategy() -> str:
    root = project_cwd()
    try:
        entries = sorted(os.listdir(root))[:40]
    except OSError:
        entries = []
    top_dirs = [e for e in entries if os.path.isdir(os.path.join(root, e)) and not e.startswith(".")][:12]
    exts = {}
    for e in entries:
        if "." in e and os.path.isfile(os.path.join(root, e)):
            exts[e.rsplit(".", 1)[1]] = exts.get(e.rsplit(".", 1)[1], 0) + 1
    lang_hint = ""
    if any(os.path.exists(os.path.join(root, f)) for f in ("pyproject.toml", "setup.py", "setup.cfg")):
        lang_hint = "Python project."
    elif os.path.exists(os.path.join(root, "package.json")):
        lang_hint = "JavaScript/TypeScript project."
    elif os.path.exists(os.path.join(root, "go.mod")):
        lang_hint = "Go project."
    return (
        "# Recommended exploration strategy\n"
        f"Project root contains top-level dirs: {', '.join(top_dirs) or '(none)'}. {lang_hint}\n\n"
        "Suggested chain for this task:\n"
        "1. If the target file/symbol is unknown but you have an error text, config key, string literal, or source pattern, try read_def for a symbol; use native Grep for text-only fallback.\n"
        "2. Use get_code_overview(relative_path=<candidate file>) only after choosing a concrete source file, or on a directory only when no useful keyword/symbol exists.\n"
        "3. read_def(name_path_pattern=<symbol>, relative_path=<file>) for the implementation.\n"
        "4. find_refs(name_path=<symbol>) only when caller/reference impact matters.\n"
        "Prefer these semantic tools over raw grep/read; keep searches scoped to the dirs above."
    )


def _delegation_tool_enabled() -> bool:
    return _env_on("SWELSP_MCP_ENABLE_DELEGATION_TOOL")


def _delegation_resource_enabled() -> bool:
    return _env_on("SWELSP_MCP_ENABLE_DELEGATION_RESOURCE")


def _instructions() -> str:
    variant = os.environ.get("SWELSP_MCP_INSTRUCTIONS_VARIANT", "").strip().lower()
    if variant in {"explore_subagent", "explore-subagent", "b"}:
        text = EXPLORE_SUBAGENT_INSTRUCTIONS
    else:
        text = NEUTRAL_INSTRUCTIONS
    return text


def _send(obj: dict) -> None:
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()


def main(*, tool_runner=None) -> None:
    for raw_line in sys.stdin:
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            msg = json.loads(raw_line)
        except json.JSONDecodeError:
            continue

        msg_id = msg.get("id")
        method = msg.get("method", "")
        if msg_id is None:
            continue

        if method == "initialize":
            capabilities = {"tools": {}}
            if _delegation_resource_enabled():
                capabilities["resources"] = {}
            _send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": capabilities,
                    "serverInfo": {"name": "swelsp", "version": __version__},
                    "instructions": _instructions(),
                },
            })
        elif method == "tools/list":
            tools = mcp_tools()
            # Design decision: the MCP surface presents the same tool
            # text as the mini-swe-agent native toolcall path, so the two
            # harnesses are comparable. Off by default; opencode opts in.
            if os.environ.get("SWELSP_MCP_DESC_FORMAT", "").strip().lower() == "native":
                from swelsp_core.native_desc import (
                    NATIVE_PARAM_DESCRIPTIONS,
                    NATIVE_TOOL_DESCRIPTIONS,
                )
                for t in tools:
                    name = t.get("name")
                    if name in NATIVE_TOOL_DESCRIPTIONS:
                        t["description"] = NATIVE_TOOL_DESCRIPTIONS[name]
                        props = (t.get("inputSchema") or {}).get("properties") or {}
                        for arg, desc in NATIVE_PARAM_DESCRIPTIONS.get(name, {}).items():
                            if arg in props:
                                props[arg]["description"] = desc
            # Scheme 2: append usage-pattern hints to existing descriptions
            if _env_on("SWELSP_MCP_DESC_USAGE_HINTS"):
                for t in tools:
                    hint = DESC_USAGE_HINTS.get(t.get("name"))
                    if hint:
                        t["description"] = (t.get("description", "") or "") + hint
            extra = []
            if _delegation_tool_enabled():
                extra.append(DELEGATION_TOOL_SPEC)
            # Scheme 1: composite navigate_codebase tool
            if _env_on("SWELSP_MCP_ENABLE_NAVIGATE"):
                extra.append(NAVIGATE_TOOL_SPEC)
            # Scheme B: deep_explore server-side explorer
            if _env_on("SWELSP_MCP_ENABLE_DEEP_EXPLORE"):
                extra.append(DEEP_EXPLORE_TOOL_SPEC)
            # Scheme 4: lightweight onboarding tool
            if _env_on("SWELSP_MCP_ENABLE_STRATEGY"):
                extra.append(STRATEGY_TOOL_SPEC)
            tools = extra + tools
            _send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"tools": tools},
            })
        elif method == "resources/list":
            resources = [DELEGATION_RESOURCE] if _delegation_resource_enabled() else []
            _send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"resources": resources},
            })
        elif method == "resources/read":
            params = msg.get("params") or {}
            uri = str(params.get("uri") or "")
            if _delegation_resource_enabled() and uri == DELEGATION_RESOURCE_URI:
                _send({
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {"contents": [{
                        "uri": DELEGATION_RESOURCE_URI,
                        "mimeType": "text/markdown",
                        "text": DELEGATION_GUIDE_TEXT,
                    }]},
                })
            else:
                _send({
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32602, "message": f"Unknown resource: {uri}"},
                })
        elif method == "tools/call":
            params = msg.get("params") or {}
            tool_name = str(params.get("name") or "")
            arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if tool_name == DELEGATION_TOOL_NAME and _delegation_tool_enabled():
                _send({
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": DELEGATION_GUIDE_TEXT}],
                        "isError": False,
                    },
                })
                continue
            # Scheme B: deep_explore server-side explorer
            if tool_name == DEEP_EXPLORE_TOOL_NAME and _env_on("SWELSP_MCP_ENABLE_DEEP_EXPLORE"):
                _send({
                    "jsonrpc": "2.0", "id": msg_id,
                    "result": {"content": [{"type": "text", "text": _deep_explore(arguments)}],
                               "isError": False},
                })
                continue
            # Scheme 1: composite navigate_codebase
            if tool_name == NAVIGATE_TOOL_NAME and _env_on("SWELSP_MCP_ENABLE_NAVIGATE"):
                _send({
                    "jsonrpc": "2.0", "id": msg_id,
                    "result": {"content": [{"type": "text", "text": _navigate_codebase(arguments)}],
                               "isError": False},
                })
                continue
            # Scheme 4: lightweight onboarding strategy
            if tool_name == STRATEGY_TOOL_NAME and _env_on("SWELSP_MCP_ENABLE_STRATEGY"):
                _send({
                    "jsonrpc": "2.0", "id": msg_id,
                    "result": {"content": [{"type": "text", "text": _exploration_strategy()}],
                               "isError": False},
                })
                continue
            result = (tool_runner or run_tool)(tool_name, arguments)
            text = result.text.strip() or "(no output)"
            # Scheme 3: append next-step chaining tip
            if _env_on("SWELSP_MCP_RETURN_CHAIN") and result.returncode == 0:
                tip = CHAIN_TIPS.get(resolve_tool_name(tool_name))
                if tip:
                    text = text + "\n\n" + tip
            _send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": text}],
                    "isError": result.returncode != 0,
                },
            })
        else:
            _send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            })


if __name__ == "__main__":
    main()
