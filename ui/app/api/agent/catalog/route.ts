import { NextResponse } from "next/server";

const BACKEND_URL = process.env.AGENT_API_URL ?? "http://127.0.0.1:8000";

export async function GET() {
  const upstream = await fetch(`${BACKEND_URL}/catalog/summary`, { cache: "no-store" });
  const text = await upstream.text();
  return new NextResponse(text, {
    status: upstream.status,
    headers: { "Content-Type": "application/json" },
  });
}
