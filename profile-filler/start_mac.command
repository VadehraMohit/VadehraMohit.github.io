#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

echo "============================================"
echo "  Profile Filler — Local Launcher (macOS)"
echo "============================================"

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: Python 3 was not found."
  echo "Install Python 3.11+ from https://www.python.org/downloads/ and try again."
  read -r -p "Press Enter to close..."
  exit 1
fi

if [ ! -d ".venv" ]; then
  echo "Creating local Python virtual environment (.venv)..."
  python3 -m venv .venv
fi

if [ ! -f ".venv/.deps_installed" ] || [ "requirements.txt" -nt ".venv/.deps_installed" ]; then
  echo "Installing required Python packages..."
  .venv/bin/python -m pip install --upgrade pip >/dev/null
  .venv/bin/python -m pip install -r requirements.txt
  touch ".venv/.deps_installed"
fi

echo "Launching Profile Filler on http://127.0.0.1:8000 ..."
.venv/bin/python run.py
