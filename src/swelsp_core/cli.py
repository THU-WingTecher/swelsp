"""swelsp portable CLI."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__


def _default_python() -> str:
    return sys.executable


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="swelsp")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    call = sub.add_parser("call", help="Call one swelsp tool; JSON args on stdin")
    call.add_argument("tool")

    mcp = sub.add_parser("mcp", help="Run MCP stdio server")
    mcp.add_argument("--project", help="Own a Serena bridge for this project")
    install = sub.add_parser("install", help="Configure an agent for this project")
    install.add_argument("target", choices=("claude-code", "codex"))
    install.add_argument("--project", default=".")
    scope = sub.add_parser("scope", help="Choose LSP analysis scope without editing project configs")
    scope.add_argument("--project", default=".")
    scope.add_argument("--show", action="store_true")
    for command in (install, scope):
        command.add_argument("--mode", choices=("project", "full", "custom"))
        command.add_argument("--include", action="append", help="Custom project-relative path/glob (repeatable)")
    sub.add_parser("hook-worker", help="Run JSONL worker for OpenCode read enrichment hooks")
    sub.add_parser("edit-impact-hook", help="Run Claude Code Edit impact hook")
    sub.add_parser("claude-hook", help="Claude Code semantic navigation hook")
    sub.add_parser("claude-start", help="Claude Code session onboarding hook")
    sub.add_parser("policy", help="Evaluate one normalized hook event from stdin")

    find_def = sub.add_parser("find-def", help="Resolve swelsp read_def on a symbol and print (optionally truncated)")
    find_def.add_argument("--symbol", required=True, help="Symbol name to look up (passed as name_path_pattern)")
    find_def.add_argument("--cwd", required=True, help="Project cwd to scope the search")
    find_def.add_argument("--max-chars", type=int, default=500,
                          help="Max chars to print before truncation marker (default 500)")
    find_def.add_argument("--relative-path", default=".",
                          help="Relative path within --cwd (default '.')")

    render = sub.add_parser("render", help="Render framework adapter files")
    render.add_argument("target", choices=("opencode", "claude-code"))
    render.add_argument("--out", required=True)
    render.add_argument("--repo-root", default=str(_repo_root()))
    render.add_argument("--python", default=_default_python())
    render.add_argument("--no-plugin", action="store_true", help="OpenCode only: skip policy plugin")

    args = parser.parse_args(argv)

    if args.cmd == "claude-hook":
        from .claude_hook import main as hook_main
        return hook_main()

    if args.cmd == "claude-start":
        print("SWELSP semantic navigation is available through the swelsp MCP server. "
              "Use get_code_overview, read_def and find_refs on focused source paths. "
              "The backend starts on first use. Report tool errors instead of treating them as no matches.")
        return 0

    if args.cmd in {"install", "scope"}:
        from .analysis_scope import configure
        try:
            configure(Path(args.project), args.mode, args.include, show=getattr(args, "show", False), keep_saved=args.cmd == "install")
        except (ValueError, OSError) as exc:
            print(f"swelsp: {exc}", file=sys.stderr)
            return 2
        if args.cmd == "scope":
            return 0

    if args.cmd == "install":
        if args.target == "codex":
            from .adapters.codex import install
        else:
            from .adapters.claude_code import install

        install(Path(args.project))
        return 0

    if args.cmd == "call":
        from .runtime import run_tool

        try:
            payload = json.loads(sys.stdin.read() or "{}")
        except Exception as e:
            print(f"swelsp: bad JSON args: {e}", file=sys.stderr)
            return 2
        result = run_tool(args.tool, payload if isinstance(payload, dict) else {})
        sys.stdout.write(result.stdout)
        if result.stderr:
            sys.stderr.write(result.stderr)
        return result.returncode

    if args.cmd == "mcp" and args.project:
        from .managed_mcp import main as managed_main

        managed_main(args.project)
        return 0

    if args.cmd == "mcp":
        from .mcp_server import main as mcp_main

        mcp_main()
        return 0

    if args.cmd == "hook-worker":
        from .runtime import run_tool

        for line in sys.stdin:
            try:
                request = json.loads(line)
                tool = str(request.get("tool") or "")
                payload = request.get("args") if isinstance(request.get("args"), dict) else {}
                result = run_tool(tool, payload)
                response = {
                    "id": request.get("id"),
                    "ok": result.returncode == 0,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                    "returncode": result.returncode,
                }
            except Exception as e:
                response = {
                    "id": None,
                    "ok": False,
                    "stdout": "",
                    "stderr": str(e),
                    "returncode": 1,
                }
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()
        return 0

    if args.cmd == "edit-impact-hook":
        from .edit_impact_hook import main as edit_impact_main

        return edit_impact_main()

    if args.cmd == "policy":
        from .policy import evaluate

        try:
            event = json.loads(sys.stdin.read() or "{}")
        except Exception as e:
            print(json.dumps({"decision": "allow", "metadata": {"error": str(e)}}))
            return 0
        print(json.dumps(evaluate(event).to_json()))
        return 0

    if args.cmd == "render":
        out = Path(args.out)
        repo_root = Path(args.repo_root).resolve()
        if args.target == "opencode":
            from .adapters.opencode import render as render_opencode
            render_opencode(out, repo_root=repo_root, python=args.python, include_plugin=not args.no_plugin)
        elif args.target == "claude-code":
            from .adapters.claude_code import render as render_claude
            render_claude(out, repo_root=repo_root, python=args.python)
        return 0

    if args.cmd == "find-def":
        os.environ["SERENA_CWD"] = args.cwd

        from .runtime import run_tool

        payload = {
            "name_path_pattern": args.symbol,
            "relative_path": args.relative_path,
        }
        result = run_tool("read_def", payload)
        text = result.stdout or ""
        no_match = (
            result.returncode != 0
            or not text.strip()
            or text.strip().startswith("No definitions found")
        )
        if no_match:
            # No match or error — exit 1 with empty stdout
            if result.stderr:
                sys.stderr.write(result.stderr)
            return 1
        # Truncate
        if len(text) > args.max_chars:
            text = text[: args.max_chars] + "\n...[truncated - call read_def yourself for full result]"
        sys.stdout.write(text)
        return 0

    parser.error(f"unknown command: {args.cmd}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
