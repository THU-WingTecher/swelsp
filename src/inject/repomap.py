"""Aider repo-map MCP tool for baseline runs."""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path


_OUTPUT_MODE = "frame"
_SERVER: "_RepoMapServer | None" = None


def _debug(message: str) -> None:
    path = os.environ.get("REPO_MAP_DEBUG_LOG")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(message + "\n")
    except OSError:
        pass


class _RepoMapIO:
    def read_text(self, fname: str) -> str:
        try:
            return Path(fname).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return ""

    def tool_output(self, *_args, **_kwargs) -> None:
        return None

    def tool_warning(self, *_args, **_kwargs) -> None:
        return None

    def tool_error(self, *_args, **_kwargs) -> None:
        return None


class _TokenCounter:
    def token_count(self, text: str) -> int:
        # Aider only needs a monotonic budget estimate here. Four chars/token is
        # close enough for prompt sizing and avoids binding this baseline to a
        # particular model tokenizer.
        return max(1, len(text) // 4)


def _tracked_files(worktree: Path) -> list[Path]:
    manifest = os.environ.get("REPO_MAP_TRACKED_FILES")
    if manifest:
        data = json.loads(Path(manifest).read_text())
        if not isinstance(data, list):
            raise TypeError(f"REPO_MAP_TRACKED_FILES must contain a JSON list: {manifest}")
        files: list[Path] = []
        for item in data:
            if not isinstance(item, str) or not item:
                continue
            path = Path(item)
            if not path.is_absolute():
                path = worktree / path
            if path.is_file():
                files.append(path)
        return files

    out = subprocess.run(
        ["git", "ls-files"],
        cwd=str(worktree),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [
        worktree / line
        for line in out.splitlines()
        if line and (worktree / line).is_file()
    ]


def _query_idents(query: str) -> set[str]:
    import re
    return {part for part in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", query or "") if len(part) > 1}


def build_repo_map(
    worktree: Path,
    *,
    map_tokens: int = 8192,
    query: str = "",
    relative_path: str = "",
) -> str:
    """Build an Aider repo-map for the checked-out repository."""
    return _RepoMapServer(worktree, map_tokens=map_tokens).build(
        map_tokens=map_tokens,
        query=query,
        relative_path=relative_path,
    )


class _RepoMapServer:
    """Long-lived repo-map builder for one MCP server process."""

    def __init__(self, worktree: Path, *, map_tokens: int) -> None:
        try:
            from aider.repomap import RepoMap
        except ModuleNotFoundError as exc:
            raise RuntimeError(
                "aider-chat is required for --repo-map runs. Install the project "
                "dependencies or add aider-chat to the active harness environment."
            ) from exc

        self.worktree = worktree
        self.files = _tracked_files(worktree)
        self._repo_map = RepoMap(
            map_tokens=map_tokens,
            root=str(worktree),
            main_model=_TokenCounter(),
            io=_RepoMapIO(),
            repo_content_prefix=(
                "Repository map (Aider repo-map baseline). This is a static, "
                "read-only structural overview of files and key symbols:\n\n"
            ),
            max_context_window=max(map_tokens + 4096, map_tokens * 2),
            refresh="auto",
        )
        self._skip_incompatible_queries()
        self._prebuilt = False
        self._prebuild_thread: threading.Thread | None = None
        self._lock = threading.RLock()

    def _skip_incompatible_queries(self) -> None:
        try:
            from tree_sitter import QueryError
        except Exception:
            return

        original = self._repo_map.get_tags_raw

        def wrapped(fname: str, rel_fname: str):
            try:
                result = original(fname, rel_fname)
                if result is None:
                    return
                yield from result
            except QueryError as exc:
                _debug(f"skip query error fname={fname} rel={rel_fname} error={exc}")
                return

        self._repo_map.get_tags_raw = wrapped

    def _set_budget(self, map_tokens: int) -> None:
        self._repo_map.max_map_tokens = map_tokens
        self._repo_map.max_context_window = max(map_tokens + 4096, map_tokens * 2)

    def prebuild(self) -> None:
        with self._lock:
            if self._prebuilt or not self.files:
                return
            start = time.time()
            self.build(map_tokens=self._repo_map.max_map_tokens, query="", relative_path="")
            self._prebuilt = True
            _debug(f"prebuild files={len(self.files)} seconds={time.time() - start:.3f}")

    def prebuild_async(self) -> None:
        if self._prebuilt or not self.files:
            return
        if self._prebuild_thread and self._prebuild_thread.is_alive():
            return
        self._prebuild_thread = threading.Thread(
            target=self.prebuild,
            name="aider-repo-map-prebuild",
            daemon=True,
        )
        self._prebuild_thread.start()
        _debug("prebuild started async")

    def build(self, *, map_tokens: int, query: str = "", relative_path: str = "") -> str:
        with self._lock:
            if not self.files:
                return ""
            self._set_budget(map_tokens)
            mentioned_fnames = {relative_path} if relative_path else set()
            mentioned_idents = _query_idents(query)
            old_cwd = Path.cwd()
            try:
                os.chdir(self.worktree)
                return self._repo_map.get_repo_map(
                    [],
                    [str(path) for path in self.files],
                    mentioned_fnames=mentioned_fnames,
                    mentioned_idents=mentioned_idents,
                ) or ""
            finally:
                os.chdir(old_cwd)


TOOL_SPEC = {
    "name": "repo_map",
    "description": (
        "Build and return an Aider repo-map for the current repository. Use this "
        "during code discovery to get a compact structural map of relevant files, "
        "classes, functions, and signatures. Provide query keywords/symbols from "
        "the bug report to personalize the PageRank ranking."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Bug keywords, error text, symbol names, or APIs to focus the repo-map ranking.",
            },
            "relative_path": {
                "type": "string",
                "description": "Optional file path to emphasize in the repo-map ranking.",
            },
            "map_tokens": {
                "type": "integer",
                "description": "Approximate token budget for the returned repo-map. Default 4096.",
            },
        },
    },
}


def _send(obj: dict) -> None:
    data = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    _debug(f"send id={obj.get('id')} keys={list(obj)}")
    if _OUTPUT_MODE == "line":
        sys.stdout.buffer.write(data + b"\n")
        sys.stdout.buffer.flush()
        return
    sys.stdout.buffer.write(f"Content-Length: {len(data)}\r\n\r\n".encode("ascii"))
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def _read_framed_messages():
    global _OUTPUT_MODE
    stream = sys.stdin.buffer
    while True:
        first = stream.readline()
        if not first:
            return
        if first.strip().startswith(b"{"):
            _OUTPUT_MODE = "line"
            try:
                msg = json.loads(first)
                _debug(f"recv line method={msg.get('method')} id={msg.get('id')}")
                yield msg
            except json.JSONDecodeError:
                continue
            continue

        headers = {}
        _OUTPUT_MODE = "frame"
        line = first
        while line.strip():
            try:
                key, value = line.decode("ascii").split(":", 1)
            except ValueError:
                break
            headers[key.lower()] = value.strip()
            line = stream.readline()
            if not line:
                return

        try:
            length = int(headers["content-length"])
        except (KeyError, ValueError):
            continue
        body = stream.read(length)
        if not body:
            return
        try:
            msg = json.loads(body)
            _debug(f"recv frame method={msg.get('method')} id={msg.get('id')}")
            yield msg
        except json.JSONDecodeError:
            _debug("json decode error")
            continue


def _tool_call(arguments: dict) -> str:
    server = _server()
    query = str(arguments.get("query") or "")
    rel = str(arguments.get("relative_path") or "")
    try:
        map_tokens = int(arguments.get("map_tokens") or os.environ.get("REPO_MAP_TOKENS") or 4096)
    except (TypeError, ValueError):
        map_tokens = 4096
    text = server.build(map_tokens=map_tokens, query=query, relative_path=rel)
    return (
        "# Aider repo-map\n"
        f"query={query!r} relative_path={rel or '(none)'} map_tokens={map_tokens}\n\n"
        f"{text.strip() or '(repo-map empty)'}"
    )


def _read_stdin_json() -> dict:
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise TypeError("repo_map input must be a JSON object")
    return data


def _call_main() -> int:
    arguments = _read_stdin_json()
    with open(os.devnull, "w", encoding="utf-8") as devnull:
        with contextlib.redirect_stdout(devnull), contextlib.redirect_stderr(devnull):
            text = _tool_call(arguments)
    sys.stdout.write(text.rstrip() + "\n")
    return 0


def _prebuild_main(*, json_output: bool) -> int:
    start = time.time()
    with open(os.devnull, "w", encoding="utf-8") as devnull:
        with contextlib.redirect_stdout(devnull), contextlib.redirect_stderr(devnull):
            server = _server()
            files = len(server.files)
            server.prebuild()
    seconds = time.time() - start
    payload = {"ok": True, "files": files, "seconds": seconds, "cwd": str(_repo_map_cwd())}
    if json_output:
        sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
    else:
        sys.stdout.write(
            f"repo-map prebuilt files={files} seconds={seconds:.3f} cwd={payload['cwd']}\n"
        )
    return 0


def _repo_map_cwd() -> Path:
    return Path(
        os.environ.get("REPO_MAP_CWD")
        or os.environ.get("SERENA_CWD")
        or os.getcwd()
    )


def _server() -> _RepoMapServer:
    global _SERVER
    if _SERVER is None:
        try:
            map_tokens = int(os.environ.get("REPO_MAP_TOKENS") or 4096)
        except (TypeError, ValueError):
            map_tokens = 4096
        _SERVER = _RepoMapServer(_repo_map_cwd(), map_tokens=map_tokens)
        _debug(f"server initialized cwd={_SERVER.worktree} files={len(_SERVER.files)}")
    return _SERVER


def _prebuild_enabled() -> bool:
    value = os.environ.get("REPO_MAP_PREBUILD", "1").strip().lower()
    return value not in {"0", "false", "no", "off"}


def mcp_main() -> None:
    instructions = (
        "Aider repo-map provides compact repository-structure context. Call "
        "repo_map with bug-report keywords, symbol names, or error text before "
        "broad source-code discovery. Use the returned file/symbol map to choose "
        "which real files to inspect before editing."
    )
    for msg in _read_framed_messages():
        msg_id = msg.get("id")
        if msg_id is None:
            _debug(f"skip notification method={msg.get('method')}")
            continue
        method = msg.get("method", "")
        if method == "initialize":
            if _prebuild_enabled():
                _server().prebuild_async()
            _send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "aider-repo-map", "version": "0.1.0"},
                    "instructions": instructions,
                },
            })
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": [TOOL_SPEC]}})
        elif method == "tools/call":
            params = msg.get("params") or {}
            name = str(params.get("name") or "")
            arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if name != "repo_map":
                _send({
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32602, "message": f"Unknown tool: {name}"},
                })
                continue
            try:
                text = _tool_call(arguments)
                _send({
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {"content": [{"type": "text", "text": text}], "isError": False},
                })
            except Exception as exc:  # noqa: BLE001
                _send({
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {"content": [{"type": "text", "text": str(exc)}], "isError": True},
                })
        else:
            _send({
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            })


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aider-repo-map")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("mcp", help="Run Aider repo-map MCP stdio server")
    sub.add_parser("call", help="Read repo_map JSON arguments from stdin and print text")
    prebuild_parser = sub.add_parser("prebuild", help="Warm Aider repo-map tag cache")
    prebuild_parser.add_argument("--json", action="store_true", help="Emit a JSON status object")
    args = parser.parse_args(argv)
    if args.cmd == "mcp":
        _debug("mcp start")
        try:
            mcp_main()
        except Exception as exc:
            _debug(f"fatal {type(exc).__name__}: {exc}")
            raise
        finally:
            _debug("mcp stop")
        return 0
    if args.cmd == "call":
        return _call_main()
    if args.cmd == "prebuild":
        return _prebuild_main(json_output=args.json)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
