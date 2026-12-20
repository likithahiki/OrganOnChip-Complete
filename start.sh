#!/usr/bin/env sh
# Organ-on-Chip System - one-command start (macOS / Linux):  ./start.sh [--lan]
set -e
cd "$(dirname "$0")"
VENV_PY="backend/.venv/bin/python"
if [ ! -x "$VENV_PY" ]; then
  for v in python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$v" >/dev/null 2>&1; then
      echo "[start] creating backend/.venv with $v"
      "$v" -m venv backend/.venv && break
    fi
  done
fi
if [ ! -x "$VENV_PY" ]; then
  echo "[start] PROBLEM: Python 3.10+ not found. Install Python 3.13 and run ./start.sh again."
  exit 1
fi
exec "$VENV_PY" tools/launch.py "$@"
