# Cloudflare Tunnel Integration (Phase 12)

## Purpose

Cloudflare Tunnel creates an outbound-only encrypted connection from your Mac to Cloudflare's edge so Vercel can reach your local FastAPI backend **without** opening router ports or exposing your home IP.

Official documentation: https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/

## What Is Exposed (and What Is NOT)

- **Exposed:** `http://127.0.0.1:8000` (FastAPI only, protected by `BACKEND_API_TOKEN`).
- **NOT exposed:**
  - Ollama (`127.0.0.1:11434`)
  - Docker socket (`/var/run/docker.sock`)
  - Arbitrary local ports or filesystem paths

## Option A — Cloudflare Quick Tunnel (Zero-Cost, No Domain Required)

1. Install `cloudflared` on macOS:
   ```bash
   brew install cloudflared
   ```
2. Start the backend first (`./infrastructure/scripts/start_backend.sh`).
3. Start the Quick Tunnel:
   ```bash
   ./infrastructure/scripts/start_tunnel.sh
   ```
4. Copy the temporary `https://<random>.trycloudflare.com` URL printed in stdout and set it as `BACKEND_API_URL` in Vercel (server-side environment variable).

**Important limitations of Quick Tunnels:**
- URLs are **temporary** and change whenever `cloudflared` restarts (requiring an update to Vercel's `BACKEND_API_URL`).
- Quick Tunnels are intended for development/testing and do not provide SLA guarantees.
- Official Quick Tunnel docs: https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/do-more-with-tunnels/trycloudflare/

## Option B — Named Tunnel (Stable URL)

A stable custom hostname requires a free Cloudflare account and a domain managed on Cloudflare DNS. Do **not** purchase a domain unless you specifically want a permanent hostname.

## SSE Streaming Notes

- The backend returns `Cache-Control: no-cache`, `Connection: keep-alive`, and `X-Accel-Buffering: no`.
- The Next.js proxy pipes `upstream.body` directly without buffering.
- If a tunnel drops idle SSE connections, `useTaskStream` automatically falls back to 3-second polling through `/api/proxy`.
