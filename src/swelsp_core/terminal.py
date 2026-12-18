"""Human-readable SWELSP calls for a Bash result panel.

Run: python -m swelsp_core.terminal read_def < arguments.json
Status is on stderr; original tool stdout and exit code are preserved.
This opt-in entry point does not change CLI/MCP or install Claude hooks.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time


def main(argv=None, *, tool_runner=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tool')
    args = parser.parse_args(argv)
    color = sys.stderr.isatty() and 'NO_COLOR' not in os.environ and os.environ.get('TERM') != 'dumb'

    def status(text, tone='36'):
        # Avoid echoing untrusted tool arguments or command strings into the UI.
        prefix, suffix = (f'\033[{tone}m', '\033[0m') if color else ('', '')
        print(f'{prefix}{text}{suffix}', file=sys.stderr, flush=True)

    try:
        payload = json.loads(sys.stdin.read() or '{}')
        if not isinstance(payload, dict):
            raise ValueError('arguments must be a JSON object')
    except (ValueError, UnicodeError) as exc:
        status(f'[SWELSP ERROR] Invalid arguments: {exc}', '31')
        return 2

    # Tool name is displayed as escaped JSON to avoid terminal control sequences.
    label = json.dumps(args.tool, ensure_ascii=True)
    status(f'[SWELSP RUN] {label}')
    started = time.monotonic()
    try:
        if tool_runner is None:
            from .runtime import run_tool
            tool_runner = run_tool
        result = tool_runner(args.tool, payload)
    except KeyboardInterrupt:
        status('[SWELSP CANCELLED] interrupted', '33')
        return 130
    except Exception as exc:
        status(f'[SWELSP ERROR] {type(exc).__name__}: {str(exc)!r}', '31')
        return 1

    elapsed = time.monotonic() - started
    if result.stdout:
        sys.stdout.write(result.stdout)
        sys.stdout.flush()
    if result.stderr:
        sys.stderr.write(result.stderr)
        if not result.stderr.endswith('\n'):
            sys.stderr.write('\n')
    lines = len(result.stdout.splitlines())
    size = len(result.stdout.encode('utf-8'))
    state = 'DONE' if result.returncode == 0 else 'ERROR'
    status(f'[SWELSP {state}] {label} | {elapsed:.2f}s | {lines} lines | {size} bytes | exit {result.returncode}', '32' if result.returncode == 0 else '31')
    return result.returncode


if __name__ == '__main__':
    raise SystemExit(main())
