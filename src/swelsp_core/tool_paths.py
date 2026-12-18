"""Locate the bridge client in a source checkout or an installed wheel."""
import os
from pathlib import Path
import sys


def serena_bin() -> Path:
    override = os.environ.get("SWELSP_SERENA_BIN")
    if override:
        return Path(override)
    source_bin = Path(__file__).resolve().parent.parent / "bin"
    return source_bin if (source_bin / "serena-call").is_file() else Path(sys.executable).parent
