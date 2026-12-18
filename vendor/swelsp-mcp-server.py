#!/usr/bin/env python3
"""Workspace-local MCP server shim — imports swelsp_core from src/."""
from __future__ import annotations

import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import os  # noqa: E402
if os.environ.get("SWELSP_MCP_DEBUG_LOG"):
    from swelsp_core.mcp_server_logged import main  # noqa: E402
else:
    from swelsp_core.mcp_server import main  # noqa: E402


if __name__ == "__main__":
    main()
