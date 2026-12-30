#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
BACKEND_DIR="${ROOT_DIR}/backend"
HOST="127.0.0.1"
PORT="${API_PORT:-8000}"

if [[ ! -x "${BACKEND_DIR}/.venv/bin/uvicorn" ]]; then
  echo "Error: backend/.venv/bin/uvicorn not found. Create the venv and install requirements first." >&2
  exit 1
fi

echo "Starting DevPilot AI backend on http://${HOST}:${PORT} (bound to loopback only)"
cd "${BACKEND_DIR}"
exec .venv/bin/uvicorn app.main:app --host "${HOST}" --port "${PORT}"
