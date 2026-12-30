import { NextRequest, NextResponse } from "next/server";
import { isAllowedProxyRoute } from "@/lib/proxyAllowlist";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

function getBackendUrl(): string {
  return (process.env.BACKEND_API_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
}

async function handleProxy(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> }
): Promise<Response> {
  const { path } = await context.params;
  const joined = (path || []).join("/");

  if (!isAllowedProxyRoute(req.method, joined)) {
    return NextResponse.json(
      { detail: "Proxy route or method is not permitted." },
      { status: 403 }
    );
  }

  const backendUrl = getBackendUrl();
  const targetUrl = `${backendUrl}/api/${joined}`;
  const isSSE = joined.endsWith("/stream");

  const headers: Record<string, string> = {};
  if (!isSSE) {
    headers["Content-Type"] = req.headers.get("content-type") || "application/json";
  } else {
    headers["Accept"] = "text/event-stream";
  }

  const backendToken = (process.env.BACKEND_API_TOKEN || "").trim();
  if (backendToken) {
    headers["X-Backend-Token"] = backendToken;
  }

  const correlationId = req.headers.get("x-correlation-id");
  if (correlationId) {
    headers["X-Correlation-ID"] = correlationId;
  }

  const lastEventId = req.headers.get("last-event-id");
  if (lastEventId) {
    headers["Last-Event-ID"] = lastEventId;
  }

  let body: string | undefined;
  if (req.method === "POST") {
    body = await req.text();
  }

  let upstream: Response;
  try {
    upstream = await fetch(targetUrl, {
      method: req.method,
      headers,
      body,
      cache: "no-store",
      signal: req.signal,
    });
  } catch {
    return NextResponse.json(
      { detail: "DevPilot AI backend is unavailable or unreachable through tunnel." },
      { status: 503 }
    );
  }

  if (isSSE && upstream.ok && upstream.body) {
    return new Response(upstream.body, {
      status: 200,
      headers: {
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache, no-transform",
        Connection: "keep-alive",
        "X-Accel-Buffering": "no",
      },
    });
  }

  const responseText = await upstream.text();
  const outHeaders = new Headers();
  outHeaders.set(
    "Content-Type",
    upstream.headers.get("content-type") || "application/json"
  );
  const corr = upstream.headers.get("x-correlation-id");
  if (corr) outHeaders.set("X-Correlation-ID", corr);

  return new Response(responseText, {
    status: upstream.status,
    headers: outHeaders,
  });
}

export async function GET(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> }
): Promise<Response> {
  return handleProxy(req, context);
}

export async function POST(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> }
): Promise<Response> {
  return handleProxy(req, context);
}
