# Frontend Dashboard (Phase 10)

## Overview

Dark-first Next.js (App Router) + TypeScript + Tailwind CSS dashboard integrated directly with the FastAPI backend. Displays real persisted repositories, tasks, executions, diffs (Monaco Editor), sandbox test runs, debugging history, independent code reviews, human approvals, and GitHub pull requests. No mock or fabricated metrics are displayed.

## Setup

```bash
cd frontend
cp .env.example .env.local
npm install
npm run dev
```

## Environment Variables (`frontend/.env.local`)

- `NEXT_PUBLIC_API_BASE_URL` — FastAPI base URL used by browser requests (default `http://127.0.0.1:8000`).
- `BACKEND_API_URL` — Server-side FastAPI URL used by Next.js Route Handlers.
- `APPROVAL_API_TOKEN` — **Server-side only** token (never prefix with `NEXT_PUBLIC_`). Injected by Next.js Route Handlers (`app/api/tasks/[id]/approval/route.ts`, `reject/route.ts`, `pull-request/route.ts`) so the token is never exposed to client-side JavaScript or browser storage.

## Real-Time Streaming (SSE)

- Backend endpoint: `GET /api/tasks/{execution_id}/stream` (`text/event-stream`).
- Hook: `frontend/hooks/useTaskStream.ts`.
- Uses `EventSource` with `Last-Event-ID` deduplication and automatic fallback to 3-second polling if SSE disconnects before reaching a terminal status.

## Build & Verification

```bash
cd frontend
npm run typecheck
npm run test
npm run build
```

## Hardware Considerations

- `@monaco-editor/react` is lazy-loaded via `next/dynamic(..., { ssr: false })` to keep initial bundle size and RAM usage low on 8 GB Apple Silicon Macs.
- Avoid running `next dev`, Ollama, and heavy Docker tests simultaneously.
