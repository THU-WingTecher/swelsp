"""User-selected analysis scope; project configuration is never written."""
from __future__ import annotations

import atexit
import shutil
import json
import os
from pathlib import Path
import re
import shlex
import socket
import sys
import tempfile
import tomllib

CONFIG = ".swelsp/analysis-scope.json"
SKIP = {".git", ".swelsp", ".serena", "node_modules", ".venv", "venv", "__pycache__"}
DEFAULT_EXCLUDE = ["**/node_modules", "**/.venv", "**/venv", "**/__pycache__", "**/.git", "**/.swelsp", "**/.serena"]
JSON_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*[\s\S]*?\*/')


def read_jsonc(path: Path) -> dict:
    text = JSON_TOKEN.sub(lambda m: m[0] if m[0].startswith('"') else "", path.read_text())
    text = re.sub(r'"(?:\\.|[^"\\])*"|,(?=\s*[}\]])', lambda m: m[0] if m[0].startswith('"') else "", text)
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError(f"{path}: expected a configuration object")
    return value


def project_configs(project: Path) -> dict[Path, dict]:
    """Root Python configuration and JS/TS project configs, excluding dependencies."""
    configs = {}
    pyright = project / "pyrightconfig.json"
    if pyright.exists():
        configs[pyright] = read_jsonc(pyright)
    elif (project / "pyproject.toml").exists():
        data = tomllib.loads((project / "pyproject.toml").read_text()).get("tool", {}).get("pyright")
        if data is not None:
            configs[project / "pyproject.toml"] = data
    for directory, dirs, files in os.walk(project):
        dirs[:] = [d for d in dirs if d not in SKIP and not Path(directory, d).is_symlink()]
        for name in ("tsconfig.json", "jsconfig.json"):
            if name in files:
                path = Path(directory, name)
                configs[path] = read_jsonc(path)
    return configs


def restriction_lines(configs: dict[Path, dict], project: Path) -> list[str]:
    lines = []
    for path, data in configs.items():
        fields = {key: data[key] for key in ("include", "exclude", "files", "extends", "references") if key in data}
        if fields:
            lines.append(f"{path.relative_to(project)}: {json.dumps(fields, ensure_ascii=False)}")
    return lines


def load(project: Path) -> dict:
    path = project / CONFIG
    data = json.loads(path.read_text()) if path.exists() else {"mode": "project"}
    if data.get("mode") not in {"project", "full", "custom"}:
        raise ValueError(f"{path}: mode must be project, full or custom")
    if data["mode"] == "custom":
        includes = data.get("include")
        if not isinstance(includes, list) or not includes:
            raise ValueError("Custom scope requires at least one relative path/glob")
        for item in includes:
            if not isinstance(item, str) or not item.strip() or Path(item).is_absolute() or ".." in Path(item).parts:
                raise ValueError("Scope paths/globs must be nonempty and relative to the project, without '..'")
    return data


def configure(project: Path, mode: str | None = None, includes: list[str] | None = None,
              *, show: bool = False, keep_saved: bool = False) -> None:
    project = project.resolve(strict=True)
    if not project.is_dir():
        raise ValueError("Project must be a directory")
    current = load(project)
    constraints = restriction_lines(project_configs(project), project)
    print("Current SWELSP scope: " + json.dumps(current), file=sys.stderr)
    for line in constraints:
        print("Project analysis may be limited: " + line, file=sys.stderr)
    if show:
        return
    if mode is None:
        if keep_saved and (project / CONFIG).exists():
            print("Keeping saved scope; use scope --mode to change it.", file=sys.stderr)
            return
        if not sys.stdin.isatty():
            print("No interactive terminal: keeping project scope. Run 'swelsp scope --project PATH' to choose.", file=sys.stderr)
            return
        choice = input("LSP scope: [1] project configuration (default), [2] whole project, [3] custom: ").strip() or "1"
        if choice not in {"1", "2", "3"}:
            raise ValueError("Choose 1, 2 or 3; scope was not changed")
        mode = {"1": "project", "2": "full", "3": "custom"}[choice]
        if mode == "custom":
            includes = shlex.split(input("Project-relative paths/globs (space-separated): "))
    data = {"mode": mode}
    if mode == "custom":
        data["include"] = includes or []
        if not data["include"] or any(not x.strip() or Path(x).is_absolute() or ".." in Path(x).parts for x in data["include"]):
            raise ValueError("Custom scope needs relative paths/globs without '..'")
    elif includes:
        raise ValueError("--include requires --mode custom")
    path = project / CONFIG
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(f.name, path)
    print(f"Saved {path}. Restart the SWELSP MCP/bridge to apply. Full/custom overrides Python and JS/TS scope; other servers keep project settings.", file=sys.stderr)


def prepare(project: Path) -> tuple[dict[str, str], str]:
    """Build a private, read-only config view for Node-based Python/JS/TS servers.

    Node's preload redirects configuration reads only. Files stay at their original
    logical paths, preserving relative imports/extends/compiler options. Each bridge
    receives an immutable snapshot, so another session cannot replace its scope.
    """
    project = project.resolve()
    data = load(project)
    configs = project_configs(project)
    constraints = restriction_lines(configs, project)
    if data["mode"] == "project":
        note = "; ".join(constraints)
        return {}, ("LSP analysis scope: project configuration; " + note + ". References outside it may be absent.") if note else ""
    selected = data.get("include", ["."])
    python_config = configs.pop(project / "pyrightconfig.json", None)
    toml_config = configs.pop(project / "pyproject.toml", None)
    configs[project / "pyrightconfig.json"] = python_config if python_config is not None else (toml_config or {})
    if not any(project / name in configs for name in ("tsconfig.json", "jsconfig.json")):
        configs[project / "tsconfig.json"] = {"compilerOptions": {"allowJs": True}}
    runtime = project / ".swelsp"
    runtime.mkdir(exist_ok=True)
    snapshot = Path(tempfile.mkdtemp(prefix="scope-", dir=runtime))
    atexit.register(shutil.rmtree, snapshot, ignore_errors=True)
    mapping = {}
    for index, (path, original) in enumerate(configs.items()):
        content = dict(original)
        include = [os.path.relpath(project / p, path.parent) for p in selected]
        content.update(include=include, exclude=DEFAULT_EXCLUDE)
        if path.name != "pyrightconfig.json":
            content["files"] = []  # Override inherited explicit file lists too.
        target = snapshot / f"{index}.json"
        target.write_text(json.dumps(content))
        mapping[str(path)] = str(target)
    manifest = snapshot / "mapping.json"
    manifest.write_text(json.dumps(mapping))
    preload = Path(__file__).with_name("scope_overlay.cjs")
    options = os.environ.get("NODE_OPTIONS", "")
    options += " --require " + json.dumps(str(preload))
    env = {"NODE_OPTIONS": options.strip(), "SWELSP_SCOPE_OVERLAY": str(manifest)}
    note = f"LSP analysis scope: {data['mode']} ({', '.join(selected)}); Python/JS/TS overlay; dependency/cache directories excluded; imported files may also be analyzed."
    return env, note


def bridge_note() -> str:
    """Read the running bridge's snapshot, not a possibly newer saved choice."""
    path = os.environ.get("SERENA_SOCKET")
    if not path:
        return ""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(2)
            conn.connect(path)
            conn.sendall(b'{"tool":"__analysis_scope__"}\n')
            chunks = bytearray()
            while b"\n" not in chunks and len(chunks) < 65536:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                chunks.extend(chunk)
        response = json.loads(chunks)
        return str(response.get("output", "")) if response.get("ok") else ""
    except (OSError, ValueError):
        return ""
