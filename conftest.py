import sys
from pathlib import Path

root = Path(__file__).resolve().parent
for p in [str(root / "src"), str(root), str(root / "scripts")]:   # scripts/ holds analysis/, ops/, tools/
    if p not in sys.path:
        sys.path.insert(0, p)
