"""Shared annotation-only guidance for agent adapters."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .spec import TOOL_NAMES
from .tool_manifest import resolve_tool_name

CODE_EXT = {
    ".py", ".pyi", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
    ".go", ".rs", ".rb", ".java", ".kt", ".scala", ".c", ".cc",
    ".cpp", ".h", ".hpp",
}
SWELSP_TOOLS = set(TOOL_NAMES)


@dataclass(frozen=True)
class PolicyResult:
    decision: str
    reason: str = ""
    metadata: dict[str, Any] | None = None

    def to_json(self) -> dict[str, Any]:
        out = {"decision": self.decision}
        if self.reason:
            out["reason"] = self.reason
        if self.metadata is not None:
            out["metadata"] = self.metadata
        return out


def _state_dir() -> Path:
    base = os.environ.get("SWELSP_STATE_DIR")
    if base:
        return Path(base)
    return Path.home() / ".cache" / "swelsp" / "policy-state"


def _state_path(cwd: str, session_id: str) -> Path:
    key = f"session::{session_id}" if session_id and session_id != "default" else f"project::{Path(cwd).resolve()}"
    digest = hashlib.sha256(key.encode()).hexdigest()[:24]
    return _state_dir() / f"{digest}.json"


def _read_state(cwd: str, session_id: str) -> dict[str, Any]:
    path = _state_path(cwd, session_id)
    try:
        return {"swelsp_calls": int(json.loads(path.read_text()).get("swelsp_calls", 0))}
    except Exception:
        return {"swelsp_calls": 0}


def _write_state(cwd: str, session_id: str, state: dict[str, Any]) -> None:
    path = _state_path(cwd, session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state))


def _reset_state(cwd: str, session_id: str) -> None:
    try:
        _state_path(cwd, session_id).unlink()
    except FileNotFoundError:
        pass
    _state_path(cwd, session_id).with_suffix(".annotation").unlink(missing_ok=True)


def _claim_annotation(cwd: str, session_id: str) -> bool:
    path = _state_path(cwd, session_id).with_suffix(".annotation")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x"):
            pass
        return True
    except FileExistsError:
        return False


def _search_symbol(tool: str, args: dict[str, Any]) -> str:
    pattern = str(args.get("pattern") or "") if tool.lower() == "grep" else ""
    if tool.lower() == "bash":
        try:
            tokens = shlex.split(_command_arg(args))
        except ValueError:
            return ""
        for index, token in enumerate(tokens):
            if Path(token).name not in {"rg", "grep", "egrep", "fgrep", "ag"}:
                continue
            rest = iter(tokens[index + 1:])
            for item in rest:
                if item in {"-g", "--glob", "--iglob", "-t", "--type", "-T", "--type-not", "--include", "--exclude", "--exclude-dir", "-A", "-B", "-C", "-m", "--max-count"}:
                    next(rest, None)
                elif item.startswith("-"):
                    continue
                else:
                    pattern = item
                    break
            break
    # Interpret only identifier-like hints, never arbitrary shell text as instructions.
    pattern = re.sub(r"\\[bBsSdDwW]", " ", pattern)
    for token in re.findall(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", pattern):
        if token not in {"def", "function", "class", "return", "async", "await"}:
            return token.rsplit(".", 1)[-1]
    return ""


def _relative(file_path: str, cwd: str) -> str:
    if not file_path:
        return file_path
    p = Path(file_path)
    if not p.is_absolute():
        return file_path
    try:
        rel = p.resolve().relative_to(Path(cwd).resolve())
        return rel.as_posix()
    except Exception:
        return file_path


def _file_arg(args: dict[str, Any]) -> str:
    for key in ("filePath", "file_path", "relative_path", "relativePath"):
        value = args.get(key)
        if isinstance(value, str):
            return value
    return ""


def _command_arg(args: dict[str, Any]) -> str:
    for key in ("command", "cmd"):
        value = args.get(key)
        if isinstance(value, str):
            return value
    return ""


def _is_code_file(file_path: str) -> bool:
    return Path(file_path).suffix.lower() in CODE_EXT


def _is_test_or_config(rel_path: str) -> bool:
    parts = re.split(r"[\\/]+", rel_path)
    base = parts[-1] if parts else rel_path
    if "tests" in parts or "test" in parts:
        return True
    if base.startswith("test_") or base.endswith("_test.py"):
        return True
    return base in {
        "setup.py", "conftest.py", "pyproject.toml", "tox.ini", "pytest.ini",
        "package.json", "tsconfig.json", "Cargo.toml", "go.mod",
    }


def _looks_like_code_search(command: str) -> bool:
    """Recognize common shell search/read commands without executing shell input."""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()<>\n")
        lexer.whitespace_split = True
        lexer.whitespace = " \t\r"  # Keep newlines as command boundaries.
        tokens = list(lexer)
    except ValueError:
        return False
    segments: list[list[str]] = [[]]
    for token in tokens:
        if token and all(c in ";&|()\n" for c in token):
            segments.append([])
        else:
            segments[-1].append(token)
    for segment in segments:
        # Environment assignments and common wrappers precede the command.
        while segment and (re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", segment[0])
                           or segment[0] in {"env", "command", "sudo"}):
            segment = segment[1:]
        if not segment:
            continue
        program, *args = segment
        program = Path(program).name
        if program == "git" and "grep" in args:
            program, args = "grep", args[args.index("grep") + 1:]
        if program not in {"rg", "grep", "egrep", "fgrep", "ag", "cat", "sed", "head", "tail", "awk"}:
            continue
        paths = [a for a in args if not a.startswith('-')]
        source_path = any(_is_code_file(a) or re.match(r"^(?:\./)?(?:src|lib|app|include|tests?)/", a) for a in paths)
        if source_path:
            return True
        if program in {"rg", "grep", "egrep", "fgrep", "ag"}:
            # Unscoped repository search is useful to annotate; explicit prose/log
            # files are not source targets. Read commands need a source path.
            non_code_file = any(Path(a).suffix.lower() in {'.md', '.txt', '.log', '.json', '.yaml', '.yml', '.csv'} for a in paths)
            if not non_code_file:
                return True
    return False


def _canonical_tool(tool: str) -> str:
    return resolve_tool_name(tool)


def _display_tool(tool: str) -> str:
    prefix = os.environ.get("SWELSP_POLICY_TOOL_PREFIX", "")
    return f"{prefix}{tool}"


def evaluate(event: dict[str, Any]) -> PolicyResult:
    phase = str(event.get("phase") or "before")
    tool = _canonical_tool(str(event.get("tool") or ""))
    args = event.get("args") if isinstance(event.get("args"), dict) else {}
    cwd = str(event.get("cwd") or os.getcwd())
    session_id = str(event.get("session_id") or event.get("sessionID") or "default")

    if phase == "session_start":
        _reset_state(cwd, session_id)
        return PolicyResult("allow", metadata={"reset": True})

    state = _read_state(cwd, session_id)

    if phase == "after":
        if tool in SWELSP_TOOLS:
            state["swelsp_calls"] += 1
            _write_state(cwd, session_id, state)
        return PolicyResult("allow", metadata=dict(state))

    if phase != "before" or state["swelsp_calls"]:
        return PolicyResult("allow", metadata=dict(state))

    relevant = tool.lower() in {"grep", "glob"}
    if tool.lower() == "read":
        rel = _relative(_file_arg(args), cwd)
        relevant = _is_code_file(rel) and not _is_test_or_config(rel)
    if tool.lower() == "bash":
        relevant = _looks_like_code_search(_command_arg(args))
    annotation = ""
    if relevant and _claim_annotation(cwd, session_id):
        symbol = _search_symbol(tool, args)
        call = f'{_display_tool("find_refs")}(name_path={json.dumps(symbol)})' if symbol else f'{_display_tool("find_refs")}(name_path="<symbol>")'
        annotation = (
            f"For callers or call-chain questions, start with {call}. "
            f"Use {_display_tool('read_def')}(name_path_pattern=<symbol>, relative_path=<file>) "
            f"for definitions and {_display_tool('get_code_overview')}(relative_path=<file>) for an outline. "
        )
        if os.environ.get("SWELSP_POLICY_TOOL_PREFIX") == "mcp__swelsp__":
            annotation += (
                "The installer preloads SWELSP schemas; call the tools directly. "
            )
        annotation += "This is a one-time suggestion; no tool is blocked."
    return PolicyResult("allow", reason=annotation, metadata=dict(state))
