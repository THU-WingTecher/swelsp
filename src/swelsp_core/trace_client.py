"""Client for the SWELSP trace-analysis tool, independent of agent frameworks."""
import os
from swelsp_core.tool_paths import serena_bin
import subprocess


def analyze_trace(body: str, socket_path: str, worktree: str, *, timeout: int = 90,
                  executable: str | None = None) -> tuple[int, str]:
    command = executable or str(serena_bin() / "serena-call")
    proc = subprocess.run([command, "analyze_trace"], input=body,
                          capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, "SERENA_SOCKET": str(socket_path), "SERENA_CWD": str(worktree)})
    return proc.returncode, proc.stdout
