#!/usr/bin/env bash
set -euo pipefail

PORT="${API_PORT:-8000}"

if ! command -v cloudflared >/dev/null 2>&1; then
  echo "Error: 'cloudflared' is not installed. Install it via Homebrew: brew install cloudflared" >&2
  exit 1
fi

echo "Starting Cloudflare Quick Tunnel to http://127.0.0.1:${PORT}"
echo "WARNING: Quick Tunnel URLs are temporary and change on restart."
echo "Only port ${PORT} (FastAPI) is exposed. Ollama (11434) and Docker socket are NOT exposed."
exec cloudflared tunnel --url "http://127.0.0.1:${PORT}"
