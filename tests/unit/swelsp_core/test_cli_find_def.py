"""Tests for `swelsp find-def` subcommand."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

# Resolve swelsp_core via the venv that owns it
PYTHON = __import__("sys").executable
SRC_DIR = Path(__file__).resolve().parents[3] / "src"  # tests/unit/swelsp_core -> repo root -> src

FIXTURE_CWD = str(SRC_DIR / "swelsp_core")
FIXTURE_SYMBOL = "_default_python"   # function defined in swelsp_core/cli.py


def _run_cli(*args: str, cwd: str | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
    full_env = os.environ.copy()
    full_env["PYTHONNOUSERSITE"] = "1"
    if env:
        full_env.update(env)
    return subprocess.run(
        [PYTHON, "-m", "swelsp_core.cli", *args],
        cwd=cwd or str(SRC_DIR),
        env=full_env,
        capture_output=True,
        text=True,
        timeout=10,
    )


def test_find_def_known_symbol_returns_body():
    """find-def with a known symbol returns its source on stdout, exit 0."""
    r = _run_cli("find-def", "--symbol", FIXTURE_SYMBOL, "--cwd", FIXTURE_CWD)
    assert r.returncode == 0, f"stderr: {r.stderr}"
    assert "_default_python" in r.stdout
    assert len(r.stdout.strip()) > 0


def test_find_def_unknown_symbol_exits_1():
    """find-def with a nonexistent symbol exits 1 with empty stdout."""
    r = _run_cli("find-def", "--symbol", "this_symbol_does_not_exist_xyz_42", "--cwd", FIXTURE_CWD)
    assert r.returncode == 1
    assert r.stdout.strip() == ""


def test_find_def_max_chars_truncates():
    """--max-chars truncates the output and appends the marker."""
    r = _run_cli("find-def", "--symbol", FIXTURE_SYMBOL, "--cwd", FIXTURE_CWD, "--max-chars", "30")
    assert r.returncode == 0
    # 30 chars + the truncation marker line
    assert "[truncated - call read_def yourself for full result]" in r.stdout
    # Body before the marker should be ≤ 30 chars + newline
    head = r.stdout.split("\n...[truncated")[0]
    assert len(head) <= 30, f"head was {len(head)} chars: {head!r}"


# A private protocol fixture keeps CLI tests independent of a user's bridge/socket.
import json
import socket
import threading
import ast
import pytest


@pytest.fixture(autouse=True)
def private_bridge(tmp_path, monkeypatch):
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    path = str(tmp_path/'bridge.sock')
    server.bind(path)
    server.listen()
    server.settimeout(.1)
    stop = threading.Event()
    source = Path(FIXTURE_CWD)/'cli.py'
    node = next(n for n in ast.parse(source.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == FIXTURE_SYMBOL)
    def serve():
        while not stop.is_set():
            try:
                conn, _ = server.accept()
            except socket.timeout:
                continue
            with conn:
                request = json.loads(conn.makefile('r').readline())
                name = request['args'].get('name_path_pattern')
                output = [{'name_path':FIXTURE_SYMBOL, 'kind':12, 'relative_path':'cli.py',
                           'body_location':{'start_line':node.lineno-1,'end_line':node.end_lineno-1}}] if name == FIXTURE_SYMBOL else []
                conn.sendall((json.dumps({'ok':True,'output':json.dumps(output)})+'\n').encode())
    monkeypatch.setenv('SERENA_SOCKET',path)
    worker=threading.Thread(target=serve)
    worker.start()
    yield
    stop.set()
    worker.join(timeout=2)
    server.close()
