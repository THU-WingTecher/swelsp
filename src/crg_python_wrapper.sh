#!/bin/bash
set -e

if ! command -v python3 >/dev/null 2>&1; then
  apt-get update -qq >/dev/null 2>&1
  apt-get install -y -qq python3-minimal python3-pip >/dev/null 2>&1
elif ! python3 -m pip --version >/dev/null 2>&1; then
  apt-get update -qq >/dev/null 2>&1
  apt-get install -y -qq python3-pip >/dev/null 2>&1
fi

exec python3 "$@"
