#!/bin/bash
# The runner prepares this interpreter before starting the model. Never install
# packages in a tool call: network/proxy/root access is not a runtime contract.
set -eu
if [ -n "${SWELSP_CONTAINER_PYTHON:-}" ]; then
  python_bin="$SWELSP_CONTAINER_PYTHON"
else
  python_bin="$(command -v python3 || true)"
fi
if [ -z "$python_bin" ] || [ ! -x "$python_bin" ]; then
  echo "SWELSP_INFRA python_missing: prepare a Python >=3.12 runtime before generation" >&2
  exit 127
fi
# swelsp_core launches bin/serena-call via its /usr/bin/env python3 shebang.
# Both hops must use the prepared runtime, including when image PATH lacks Python.
export PATH="${python_bin%/*}:$PATH"
exec "$python_bin" "$@"
