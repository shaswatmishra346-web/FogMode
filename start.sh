#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

echo "========================================================"
echo "  Fog Mode — Connecting Train Monitor (Auto-Start)"
echo "========================================================"

if [ ! -f ".env" ] && [ -f ".env.example" ]; then
  cp .env.example .env
  echo "Created .env from .env.example. Edit .env anytime to add API/Twilio keys."
fi

PY_BIN="$(command -v python3 || command -v python || true)"
if [ -z "$PY_BIN" ]; then
  echo "ERROR: Python 3.11+ not found. Please install Python 3."
  exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "Creating virtual environment in .venv ..."
  "$PY_BIN" -m venv .venv
fi

echo "Checking required packages..."
.venv/bin/python -m pip install --quiet --disable-pip-version-check -r backend/requirements.txt

PORT="${PORT:-8000}"
if [ -f ".env" ]; then
  ENV_PORT="$(grep -E '^PORT=' .env | tail -n 1 | cut -d= -f2- | tr -d '[:space:]' || true)"
  if [ -n "$ENV_PORT" ]; then PORT="$ENV_PORT"; fi
fi

echo ""
echo "Starting Fog Mode on http://localhost:${PORT} ..."
(sleep 2 && (open "http://localhost:${PORT}" 2>/dev/null || xdg-open "http://localhost:${PORT}" 2>/dev/null || true)) &
exec .venv/bin/python -m uvicorn local_server:app --app-dir backend --host 127.0.0.1 --port "$PORT"
