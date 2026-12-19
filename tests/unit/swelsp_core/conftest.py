"""Pytest configuration: start a Serena bridge daemon for find-def tests."""
from __future__ import annotations

import os
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

SRC_DIR = Path(__file__).resolve().parents[3] / "src"  # tests/unit/swelsp_core -> repo root -> src
SERENA_PY = Path(os.environ.get("SERENA_PY", "~/.local/share/uv/tools/serena-agent/bin/python")).expanduser()
FIXTURE_PROJECT = str(SRC_DIR / "swelsp_core")


@pytest.fixture(scope="session", autouse=True)
def serena_bridge():
    """Start the Serena bridge daemon and set SERENA_SOCKET for the session."""
    if os.environ.get("SERENA_SOCKET"):
        # Already provided by the caller — use it as-is.
        yield
        return

    if not SERENA_PY.exists():
        pytest.skip(f"Serena python not found at {SERENA_PY}")

    socket_fd, socket_path = tempfile.mkstemp(suffix=".sock", prefix="serena-test-")
    os.close(socket_fd)
    os.unlink(socket_path)  # mkstemp creates the file; we need a path, not a file

    env = os.environ.copy()
    # The fork must be on PYTHONPATH: a uv tool environment may provide
    # **upstream** Serena, and with only src the bridge would load it.
    # bridge.py's _verify_serena_fork() then fails fast, the fixture cannot
    # start, and the whole suite is silently skipped instead of failing.
    # scripts/serena_bridge.sh exports this path explicitly; so does the fixture.
    fork_src = SRC_DIR.parent / "vendor" / "serena-fork" / "src"
    existing_pp = env.get("PYTHONPATH", "")
    parts = [str(SRC_DIR)]
    if fork_src.is_dir():
        parts.append(str(fork_src))
    if existing_pp:
        parts.append(existing_pp)
    env["PYTHONPATH"] = ":".join(parts)

    log_path = Path(socket_path).with_suffix(".log")
    log_handle = open(str(log_path), "w")
    proc = subprocess.Popen(
        [str(SERENA_PY), "-m", "serena_agent.bridge", FIXTURE_PROJECT, socket_path],
        env=env,
        stdout=log_handle,
        stderr=log_handle,
        start_new_session=True,
    )

    # Wait for socket to appear (up to 30s)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if Path(socket_path).exists():
            break
        if proc.poll() is not None:
            log_handle.close()
            log_content = log_path.read_text()[-1500:] if log_path.exists() else "<no log>"
            pytest.skip(f"Serena bridge exited early (rc={proc.returncode}). Log:\n{log_content}")
        time.sleep(0.3)
    else:
        proc.terminate()
        log_handle.close()
        pytest.skip("Serena bridge did not start within 30s")

    os.environ["SERENA_SOCKET"] = socket_path

    yield

    # Teardown
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
    log_handle.close()
    for p in (Path(socket_path), log_path):
        try:
            p.unlink(missing_ok=True)
        except Exception:
            pass
    del os.environ["SERENA_SOCKET"]
