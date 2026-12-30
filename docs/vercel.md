# Vercel Frontend Deployment (Phase 12)

## Setup (Vercel Hobby — ₹0)

1. Import this Git repository into Vercel.
2. Set **Root Directory** to `frontend`.
3. Keep the default **Next.js** framework preset:
   - Build Command: `npm run build`
   - Install Command: `npm install`
4. Configure **Server-Side Environment Variables** in Vercel Project Settings (do **NOT** prefix any of these with `NEXT_PUBLIC_`):

| Variable | Description |
| --- | --- |
| `BACKEND_API_URL` | Current Cloudflare Tunnel HTTPS URL (e.g. `https://<id>.trycloudflare.com`) |
| `BACKEND_API_TOKEN` | Must match `BACKEND_API_TOKEN` in local backend `.env` |
| `APPROVAL_API_TOKEN` | Must match `APPROVAL_API_TOKEN` in local backend `.env` |

## Why There Are No `NEXT_PUBLIC_*` Variables

All browser requests go same-origin to `/api/proxy/[...path]` or `/api/tasks/[id]/{approval,reject,pull-request}`. The Next.js server-side Route Handlers enforce an explicit path/method allowlist and attach `X-Backend-Token` (and `X-Approval-Token` for approval/PR mutations) before forwarding to FastAPI. This guarantees:
- Zero tokens appear in browser JavaScript bundles.
- The Cloudflare Tunnel backend URL stays server-side.
- CORS exposure is minimized.

## Hobby Plan Notes

- Vercel Serverless Functions have execution duration limits; long-running LLM/Docker operations may time out on Hobby if run synchronously through the proxy. Keep tasks scoped and monitor tunnel latency.
- If the local Mac is asleep or offline, `/api/proxy` returns HTTP `503` and the UI displays an explicit backend-offline state with no fabricated metrics.
