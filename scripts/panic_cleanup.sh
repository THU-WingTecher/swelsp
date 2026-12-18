#!/usr/bin/env bash
set -euo pipefail
# Manual panic button for runaway cc_run.py-family processes (current user only,
# never touches other users' processes).
#
# Default: reap orphaned serena bridges whose worktree is already gone --
# reuses cc_run.py's sweep_orphan_bridges() directly so detection logic
# never drifts out of sync between the two.
#
# Pass --all to also kill every live serena_agent.bridge for this user,
# including ones backing a still-running cc_run.py invocation.

WS="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

"$WS/.venv/bin/python" -c "
import sys
sys.path.insert(0, '$WS/experiments/harness/claudecode')
from cc_run import sweep_orphan_bridges
sweep_orphan_bridges()
"
echo "[panic] orphaned serena bridges (missing worktree) swept."

if [[ "${1:-}" == "--all" ]]; then
    echo "[panic] --all: killing every serena_agent.bridge for this user, including active runs..."
    pkill -9 -u "$(id -u)" -f serena_agent.bridge && echo "  killed" || echo "  none found"
fi

# orphan Gradle daemons. kill_bridge kills the bridge/jdtls but NOT
# the Gradle daemons buildship spawned; a daemon whose in-flight sync was
# orphaned keeps holding locks under ~/.gradle, and every later jdt.ls
# Gradle sync (any Java/Gradle instance, e.g. lucene) queues behind those
# locks for 30+ minutes while queries time out. Sweep daemons whose parent
# is gone (PPID 1) — an idle daemon respawns in seconds when needed.
echo "[panic] sweeping orphan Gradle daemons (PPID 1)..."
for pid in $(pgrep -f "GradleDaemo[n]"); do
    ppid=$(ps -o ppid= -p "$pid" 2>/dev/null | tr -d ' ')
    if [ "$ppid" = "1" ]; then
        kill -9 "$pid" 2>/dev/null && echo "  killed orphan gradle daemon $pid"
    fi
done
echo "[panic] gradle daemon sweep done."
