#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "==============================================="
echo "  signal-watch :: Local Dev Stack Launcher     "
echo "==============================================="

if [ ! -d "$REPO_ROOT/backend/.venv" ]; then
  echo "[setup] Creating Python virtual environment in backend/.venv..."
  python3 -m venv "$REPO_ROOT/backend/.venv"
  "$REPO_ROOT/backend/.venv/bin/pip" install -r "$REPO_ROOT/backend/requirements.txt"
fi

if [ ! -d "$REPO_ROOT/frontend/node_modules" ]; then
  echo "[setup] Installing frontend dependencies..."
  npm --prefix "$REPO_ROOT/frontend" install
fi

if [ ! -f "$REPO_ROOT/.env" ] && [ -f "$REPO_ROOT/.env.example" ]; then
  cp "$REPO_ROOT/.env.example" "$REPO_ROOT/.env"
  echo "[info] Created .env from .env.example (Mock Mode ready; add API keys for Live Mode)."
fi

cleanup() {
  echo ""
  echo "[stop] Shutting down signal-watch servers..."
  kill "${BACKEND_PID:-}" "${FRONTEND_PID:-}" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

(
  cd "$REPO_ROOT/backend"
  "$REPO_ROOT/backend/.venv/bin/uvicorn" app.main:app --reload --host 127.0.0.1 --port 8000
) &
BACKEND_PID=$!

(
  cd "$REPO_ROOT/frontend"
  npm run dev -- --host 127.0.0.1 --port 5173
) &
FRONTEND_PID=$!

echo ""
echo "  Dashboard : http://localhost:5173"
echo "  API Docs  : http://localhost:8000/docs"
echo "  Press Ctrl+C to stop both servers."
echo ""

wait
