import { NextRequest } from "next/server";

const BACKEND_URL = process.env.AGENT_API_URL ?? "http://127.0.0.1:8000";

export async function POST(
  _req: NextRequest,
  context: { params: Promise<{ runId: string }> }
) {
  const { runId } = await context.params;
  const upstream = await fetch(
    `${BACKEND_URL}/sync/${encodeURIComponent(runId)}/resume`,
    { method: "POST", cache: "no-store" }
  );

  const headers = new Headers();
  headers.set(
    "Content-Type",
    upstream.headers.get("Content-Type") ?? "text/event-stream; charset=utf-8"
  );
  headers.set("Cache-Control", "no-cache, no-transform");
  headers.set("X-Accel-Buffering", "no");
  const rid = upstream.headers.get("X-Run-Id");
  if (rid) headers.set("X-Run-Id", rid);

  return new Response(upstream.body, { status: upstream.status, headers });
}
