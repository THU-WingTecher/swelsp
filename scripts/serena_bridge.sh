#!/usr/bin/env bash
set -euo pipefail
# Start serena bridge for a worktree, with health check.
# Usage: ./scripts/serena_bridge.sh <worktree_path> [log_path]

WORKTREE="${1:?Usage: serena_bridge.sh <worktree_path> [log_path]}"
LOG="${2:-/tmp/serena-bridge.log}"

WORKSPACE="$(cd "$(dirname "$0")/.." && pwd)"

# Read paths from configs/paths.toml (simple grep, no toml parser needed)
# Values not starting with '/' are relative to the repo root; env vars override paths.toml.
_toml_path() { local v; v=$(grep "^$1 *=" "$WORKSPACE/configs/paths.toml" | head -1 | cut -d'"' -f2); case "$v" in /*|"") echo "$v" ;; *) echo "$WORKSPACE/$v" ;; esac; }
SERENA_PY="${SERENA_PY:-$(_toml_path serena_python)}"
SERENA_SRC="${SWELSP_SRC:-$(_toml_path src)}"
SERENA_FORK_SRC="$WORKSPACE/vendor/serena-fork/src"
VENV_PY="${SWELSP_VENV_PY:-$(_toml_path swelsp_venv_python)}"
SERENA_VENDOR_FORK="${SERENA_VENDOR_FORK:-1}"

SOCK="/tmp/serena-$(basename "$WORKTREE")-$$.sock"

echo "[serena] starting bridge for $WORKTREE ..."
echo "[serena] socket: $SOCK"
echo "[serena] log: $LOG"

if [[ "$SERENA_VENDOR_FORK" == "1" || "$SERENA_VENDOR_FORK" == "true" ]]; then
    if [ ! -f "$SERENA_FORK_SRC/serena/__init__.py" ]; then
        echo "[serena] ERROR: serena-fork package not found at $SERENA_FORK_SRC/serena/__init__.py"
        echo "[serena] Is the submodule initialized? Run: git submodule update --init vendor/serena-fork"
        exit 1
    fi
    export PYTHONPATH="$SERENA_SRC:$SERENA_FORK_SRC${PYTHONPATH:+:$PYTHONPATH}"
    # Flow-typed JS: default flow binary for repos with .flowconfig;
    # the adapter prefers the repo's own node_modules/.bin/flow when present.
    export SERENA_FLOW_BIN="${SERENA_FLOW_BIN:-flow}"
    # Fresh language detection per bridge start: .serena caches the detected
    # language list (project.yml); a worktree reused across code versions
    # would silently keep a stale language config (e.g. pre-Flow-adapter
    # detection). Instance worktrees are fresh anyway; this guards scratch/
    # reused ones. Set SWELSP_KEEP_SERENA_CACHE=1 to skip.
    if [ -z "${SWELSP_KEEP_SERENA_CACHE:-}" ] && [ -d "$WORKTREE/.serena" ]; then
        rm -rf "$WORKTREE/.serena"
    fi
else
    export PYTHONPATH="$SERENA_SRC${PYTHONPATH:+:$PYTHONPATH}"
fi
"$SERENA_PY" -m serena_agent.bridge "$WORKTREE" "$SOCK" > "$LOG" 2>&1 &
PID=$!

# Wait for socket
for i in $(seq 1 120); do
    if [ -S "$SOCK" ]; then
        echo "[serena] socket ready (${i}s)"
        # Warm-up gate: poll a real symbol query until the language
        # server actually ANSWERS — the old single fire-and-forget probe let
        # the task start against a still-indexing/failed LS (lucene-12626:
        # first read_def timed out, LS manager then reported failed startup,
        # agent gave up with an empty patch). Only a raw overview containing valid symbols counts as ready.
        # Empty answers and textual fallback remain diagnostic failures.
        # SWELSP_LS_WARMUP_TIMEOUT seconds (default 900); 0 disables the gate.
        WARMUP_TIMEOUT="${SWELSP_LS_WARMUP_TIMEOUT:-900}"
        WARMUP_DEADLINE=$(( $(date +%s) + WARMUP_TIMEOUT ))
        WARMUP_OK=0
        # Scope the probe to ONE source file: a workspace-wide find_symbol on
        # a monorepo walks every file and can take minutes even when the LS
        # is healthy — single-file documentSymbols is the true ready signal.
        # NB: find-def has no --timeout flag (the old probe passed one and
        # died with an argparse error that `|| true` swallowed — the health
        # check had been a silent no-op); bound it with timeout(1) instead.
        # Pick a file of the repo's DOMINANT source language — probing a
        # stray file of a minority language (a .py helper in a Java repo)
        # cold-starts a second language server instead of testing the one
        # the agent will actually use.
        # NB: this script runs under `set -euo pipefail`, so the selection
        # pipelines must never use early-exit consumers (`head -1` SIGPIPEs
        # the producer -> rc=141) or bare no-match grep (rc=1) — either one
        # silently kills the whole script right after 'socket ready', which
        # is exactly what took down the first 5 instances of the 8ca2f9d
        # m10 batch on large repos. awk reads all input and exits 0.
        PROBE_LIST=$("$VENV_PY" -m serena_agent.warmup --root "$WORKTREE" || true)
        DOM_EXT=$(printf '%s\n' "$PROBE_LIST" | sed 's|.*\.||' | sort | uniq -c | sort -rn | awk 'NR==1{print $2}' || true)
        PROBE_REL=$(printf '%s\n' "$PROBE_LIST" | awk -v e="$DOM_EXT" 'e != "" && $0 ~ ("\\." e "$") && !f {print; f=1}' || true)
        [ -n "$PROBE_REL" ] || PROBE_REL="."
        # Rotate source files: an empty module is not proof of semantic readiness.
        mapfile -t PROBE_FILES < <(printf '%s\n' "$PROBE_LIST" | awk -v e="$DOM_EXT" '$0 ~ ("\\." e "$")')
        PROBE_INDEX=0
        while [ "$WARMUP_TIMEOUT" -gt 0 ] && [ "${#PROBE_FILES[@]}" -gt 0 ]; do
            PROBE_REL="${PROBE_FILES[$((PROBE_INDEX % ${#PROBE_FILES[@]}))]}"
            PROBE_INDEX=$((PROBE_INDEX + 1))
            WARMUP_OUT=$("$VENV_PY" -m serena_agent.warmup --root "$WORKTREE" \
                --socket "$SOCK" --file "$PROBE_REL" 2>&1) && WARMUP_RC=0 || WARMUP_RC=$?
            echo "[serena] warm-up probe: $WARMUP_OUT"
            if [ "$WARMUP_RC" -eq 0 ]; then
                WARMUP_OK=1
                echo "[serena] warm-up: LS ready (valid symbols; probe file: $PROBE_REL)"
                break
            fi
            if [ "$(date +%s)" -ge "$WARMUP_DEADLINE" ]; then break; fi
            sleep 1
        done
        if [ "$WARMUP_TIMEOUT" -gt 0 ] && [ "$WARMUP_OK" -ne 1 ]; then
            echo "[serena] WARNING: LS warm-up did not reach ready state within ${WARMUP_TIMEOUT}s; proceeding degraded"
        fi
        if [ "$WARMUP_TIMEOUT" -eq 0 ]; then
            echo "[serena] WARNING: semantic warm-up disabled; proceeding degraded"
        fi
        # A probe answer does not mean the project index is built. On large Java
        # repositories (e.g. Lucene) the probe returns a clean no-match reply
        # minutes before the language server is ready, so the agent starts while
        # indexing and every semantic call times out. Java therefore waits a
        # second stage. The marker is "Service is ready": it appears in the same
        # second as "Project is ready", and some projects print only the former,
        # so waiting for "Project is ready" alone could wait out the full timeout.
        #
        # The trigger is whether PROBE_LIST contains a .java file (based on file
        # existence, so no race with a fast probe), then the eclipse_jdtls log
        # line confirms JDTLS started. Without that confirmation within 60s the
        # language server did not pick JDTLS, so the wait ends early.
        HAS_JAVA=$(printf '%s\n' "$PROBE_LIST" | grep -c '\.java$' || true)
        if [ "$WARMUP_OK" -eq 1 ] && { [ "$HAS_JAVA" -gt 0 ] || grep -q "eclipse_jdtls" "$LOG" 2>/dev/null; }; then
            PR_WAIT="${SWELSP_LS_PROJECT_READY_WAIT:-900}"
            if [ "$PR_WAIT" -gt 0 ]; then
                PR_START=$(date +%s)
                PR_DEADLINE=$(( PR_START + PR_WAIT ))
                JDTLS_CONFIRMED=0
                echo "[serena] Stage 2: Java files detected (count=$HAS_JAVA, DOM_EXT=$DOM_EXT), waiting for JDTLS project index..."
                while :; do
                    if grep -q "Service is ready" "$LOG" 2>/dev/null; then
                        echo "[serena] project index ready (+$(( $(date +%s) - PR_START ))s after probe)"
                        break
                    fi
                    if [ "$JDTLS_CONFIRMED" -eq 0 ]; then
                        if grep -q "eclipse_jdtls" "$LOG" 2>/dev/null; then
                            JDTLS_CONFIRMED=1
                            echo "[serena] JDTLS adapter confirmed in log (+$(( $(date +%s) - PR_START ))s), waiting for project index..."
                        elif [ "$(( $(date +%s) - PR_START ))" -ge 60 ]; then
                            echo "[serena] NOTE: Java files present but JDTLS not in log after 60s; LS chose a different adapter, skipping index wait"
                            break
                        fi
                    fi
                    if [ "$(date +%s)" -ge "$PR_DEADLINE" ]; then
                        echo "[serena] NOTE: project index not signalled within ${PR_WAIT}s; proceeding on probe answer"
                        break
                    fi
                    sleep 5
                done
            fi
        fi
        echo "[serena] health check done. PID=$PID SOCKET=$SOCK"
        echo "export SERENA_SOCKET=$SOCK"
        echo "export SERENA_PID=$PID"
        echo "export SERENA_CWD=$WORKTREE"
        exit 0
    fi
    if ! kill -0 "$PID" 2>/dev/null; then
        echo "[serena] ERROR: bridge exited early (rc=$?)"
        tail -20 "$LOG"
        exit 1
    fi
    sleep 0.5
done

echo "[serena] ERROR: timeout waiting for socket"
kill "$PID" 2>/dev/null
exit 1
