import { NextRequest, NextResponse } from "next/server";

const BACKEND_URL = process.env.AGENT_API_URL ?? "http://127.0.0.1:8000";

export async function POST(
  _req: NextRequest,
  context: { params: Promise<{ runId: string }> }
) {
  const { runId } = await context.params;
  const upstream = await fetch(
    `${BACKEND_URL}/sync/${encodeURIComponent(runId)}/confirm`,
    { method: "POST", cache: "no-store" }
  );
  const text = await upstream.text();
  return new NextResponse(text, {
    status: upstream.status,
    headers: { "Content-Type": "application/json" },
  });
}
