#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

echo "============================================"
echo "  JobHunt - One-Command Setup & Launcher"
echo "============================================"

has_python311() {
  command -v "$1" >/dev/null 2>&1 && "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null
}

PY=""
for cmd in python3 python3.12 python3.11 python; do
  if has_python311 "$cmd"; then
    PY="$cmd"
    break
  fi
done

if [ -z "$PY" ]; then
  echo "Python 3.11+ not found. Attempting to install..."
  if command -v brew >/dev/null 2>&1; then
    brew install python@3.12
    PY="$(brew --prefix)/opt/python@3.12/bin/python3.12"
  elif command -v apt-get >/dev/null 2>&1; then
    sudo apt-get update && sudo apt-get install -y python3 python3-venv python3-pip
    PY="python3"
  elif command -v dnf >/dev/null 2>&1; then
    sudo dnf install -y python3 python3-pip
    PY="python3"
  else
    echo "Please install Python 3.11+ from https://www.python.org/downloads/ and re-run ./start.sh"
    exit 1
  fi
fi

if ! has_python311 "$PY"; then
  echo "Python 3.11+ is required. Please install Python 3.11+ and re-run ./start.sh"
  exit 1
fi

if [ ! -x "venv/bin/python" ]; then
  echo "Creating virtual environment..."
  "$PY" -m venv venv
fi

if ! venv/bin/python -c "import fastapi, uvicorn, multipart, pymysql, pypdf, pymupdf, openpyxl, httpx, playwright" 2>/dev/null; then
  echo "Installing dependencies from requirements.txt..."
  venv/bin/python -m pip install --upgrade pip
  venv/bin/python -m pip install -r requirements.txt
fi

# Remove unused compiled test extensions shipped by greenlet (never loaded by JobHunt).
find venv -path "*/site-packages/greenlet/tests/*" \( -name "*.so" -o -name "*.pyd" \) -delete 2>/dev/null || true

if ! venv/bin/python -c "import os; from playwright.sync_api import sync_playwright; p=sync_playwright().start(); ex=p.chromium.executable_path; p.stop(); raise SystemExit(0 if os.path.exists(ex) else 1)" 2>/dev/null; then
  echo "Downloading Chromium browser for Playwright..."
  venv/bin/python -m playwright install chromium
fi

echo ""
echo "Starting JobHunt UI at http://127.0.0.1:8000 ..."
venv/bin/python main.py ui --open
