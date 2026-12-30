import { NextRequest, NextResponse } from "next/server";

const BACKEND_URL = (process.env.BACKEND_API_URL || process.env.NEXT_PUBLIC_API_BASE_URL || "http://127.0.0.1:8000").replace(/\/$/, "");

export async function POST(
  req: NextRequest,
  context: { params: Promise<{ id: string }> }
) {
  const { id } = await context.params;
  const token = process.env.APPROVAL_API_TOKEN || "";
  if (!token) {
    return NextResponse.json(
      { detail: "APPROVAL_API_TOKEN is not configured on the frontend server." },
      { status: 403 }
    );
  }

  let body: unknown;
  try {
    body = await req.json();
  } catch {
    return NextResponse.json({ detail: "Invalid JSON request body." }, { status: 400 });
  }

  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    "X-Approval-Token": token,
  };
  const backendToken = (process.env.BACKEND_API_TOKEN || "").trim();
  if (backendToken) {
    headers["X-Backend-Token"] = backendToken;
  }

  const upstream = await fetch(`${BACKEND_URL}/api/tasks/${encodeURIComponent(id)}/approval`, {
    method: "POST",
    headers,
    body: JSON.stringify(body),
    cache: "no-store",
  });

  const data = await upstream.json().catch(() => ({ detail: "Upstream error" }));
  return NextResponse.json(data, { status: upstream.status });
}
