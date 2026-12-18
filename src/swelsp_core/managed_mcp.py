"""Own a private bridge for one MCP process; initialize MCP before starting LSPs."""
from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

from .runtime import ToolResult, run_tool


def main(project: str) -> None:
    from .mcp_server import main as serve

    root = Path(project).resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f"Not a project directory: {root}")
    os.environ['SERENA_CWD'] = str(root)
    os.environ['PATH'] = str(Path(sys.executable).parent) + os.pathsep + os.environ.get('PATH', '')
    # Do not inherit machine-specific Java defaults from the experimental bridge.
    os.environ.setdefault('SERENA_LS_SPECIFIC_SETTINGS', '{}')
    bridge = None
    failure = None

    def stop(signum, frame):
        raise SystemExit(128 + signum)

    previous = {sig: signal.signal(sig, stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    with tempfile.TemporaryDirectory(prefix='swelsp-', dir='/tmp') as directory:
        sock = Path(directory) / 'bridge.sock'
        os.environ['SERENA_SOCKET'] = str(sock)

        def call(tool, arguments):
            nonlocal bridge, failure
            if failure:
                return ToolResult(returncode=1, stderr=failure)
            try:
                if bridge is None:
                    bridge = subprocess.Popen(
                        [sys.executable, '-m', 'serena_agent.bridge', str(root), str(sock)],
                        stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr,
                        start_new_session=True,
                    )
                    deadline = time.monotonic() + 120
                    while not sock.exists():
                        if bridge.poll() is not None:
                            raise RuntimeError(f'Serena exited ({bridge.returncode}); see MCP server stderr')
                        if time.monotonic() >= deadline:
                            raise TimeoutError('Serena startup exceeded 120s; see MCP server stderr')
                        time.sleep(.1)
                if bridge.poll() is not None:
                    raise RuntimeError('Serena bridge stopped; reconnect the MCP server')
                return run_tool(tool, arguments)
            except (OSError, RuntimeError, TimeoutError) as exc:
                failure = str(exc)
                return ToolResult(returncode=1, stderr=failure)

        try:
            serve(tool_runner=call)
        finally:
            if bridge is not None:
                # Only our session/process group, including LSP descendants.
                for sig in (signal.SIGTERM, signal.SIGKILL):
                    try:
                        os.killpg(bridge.pid, sig)
                    except ProcessLookupError:
                        break
                    if sig == signal.SIGTERM:
                        try:
                            bridge.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            pass
                bridge.wait()
            for sig, handler in previous.items():
                signal.signal(sig, handler)
