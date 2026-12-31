import { NextRequest, NextResponse } from "next/server";

const BACKEND_URL = process.env.AGENT_API_URL ?? "http://127.0.0.1:8000";

export async function POST(
  req: NextRequest,
  context: { params: Promise<{ runId: string }> }
) {
  const { runId } = await context.params;
  const body = await req.text();

  const upstream = await fetch(
    `${BACKEND_URL}/approve/${encodeURIComponent(runId)}`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body,
      cache: "no-store",
    }
  );

  const text = await upstream.text();
  return new NextResponse(text, {
    status: upstream.status,
    headers: { "Content-Type": "application/json" },
  });
}
