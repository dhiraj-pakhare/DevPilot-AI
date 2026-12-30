#!/usr/bin/env bash
set -euo pipefail

HOST="127.0.0.1"
PORT="${API_PORT:-8000}"
URL="http://${HOST}:${PORT}/api/health"

AUTH_ARGS=()
if [[ -n "${BACKEND_API_TOKEN:-}" ]]; then
  AUTH_ARGS=(-H "X-Backend-Token: ${BACKEND_API_TOKEN}")
fi

echo "Checking DevPilot AI backend at ${URL}..."
RESPONSE="$(curl --noproxy 127.0.0.1 -sS -w "\n%{http_code}" "${AUTH_ARGS[@]}" "${URL}")"
HTTP_CODE="$(echo "${RESPONSE}" | tail -n1)"
BODY="$(echo "${RESPONSE}" | sed '$d')"

if [[ "${HTTP_CODE}" != "200" ]]; then
  echo "Backend health check FAILED (HTTP ${HTTP_CODE}): ${BODY}" >&2
  exit 1
fi

echo "Backend health check OK (HTTP 200): ${BODY}"
