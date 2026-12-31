"use client";

import { useEffect, useRef, useState } from "react";

interface BrowseEvent {
  event: string;
  step?: number;
  [key: string]: unknown;
}

interface Line {
  tone: "info" | "ok" | "warn" | "bad";
  text: string;
}

const DEFAULT_STEPS =
  "1. Open my order history page.\n2. Read each order on the page: order id, product title, price and status.\n3. Go to the next page and repeat, up to 3 pages.";

const START_URLS: Record<string, string> = {
  amazon_in: "https://www.amazon.in/gp/css/order-history",
  flipkart: "https://www.flipkart.com/account/orders",
};

function describe(e: BrowseEvent): Line | null {
  switch (e.event) {
    case "browse_started":
      return { tone: "info", text: `Started with model ${String(e.model)}` };
    case "model_fallback":
      return { tone: "warn", text: String(e.message) };
    case "browse_open":
      return { tone: "info", text: `Opened ${String(e.url)}` };
    case "browse_action": {
      const d = (e.detail ?? {}) as Record<string, unknown>;
      const extra = d.url ?? d.id ?? d.reason ?? "";
      return { tone: "info", text: `${String(e.action)}${extra !== "" ? ` ${String(extra)}` : ""}` };
    }
    case "needs_login":
      return { tone: "warn", text: String(e.message) };
    case "login_detected_done":
      return { tone: "ok", text: "Login detected, continuing" };
    case "browse_extracted":
      return { tone: "ok", text: `Read ${String(e.new_rows)} rows (${String(e.total_rows)} total)` };
    case "blocked_action":
      return { tone: "bad", text: `Blocked a risky click: “${String(e.target)}” (read-only mode)` };
    case "blocked_domain":
      return { tone: "bad", text: `Blocked a site outside the allowlist: ${String(e.url)}` };
    case "indirect_injection_blocked":
      return { tone: "warn", text: "Suspicious instructions in the page were removed" };
    case "browse_step_limit":
      return { tone: "warn", text: "Reached the step limit" };
    case "browse_stopped":
      return { tone: "warn", text: "Stopped" };
    case "browse_failed":
      return {
        tone: "bad",
        text: `Failed: ${String(e.message ?? e.reason)}`,
      };
    case "browse_finished":
      return Number(e.saved) > 0
        ? { tone: "ok", text: `Saved ${String(e.saved)} ${String(e.kind)} record(s) to the local catalog` }
        : { tone: "warn", text: String(e.message ?? "Nothing saved") };
    default:
      return null;
  }
}

const dot = { info: "bg-sky-400", ok: "bg-emerald-400", warn: "bg-amber-400", bad: "bg-rose-400" };

export function BrowsePanel({
  apiBaseUrl = "/api/agent",
  userRole = "support_agent",
  onFinished,
}: {
  apiBaseUrl?: string;
  userRole?: string;
  onFinished?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [instructions, setInstructions] = useState(DEFAULT_STEPS);
  const [source, setSource] = useState("amazon_in");
  const [kind, setKind] = useState("order");
  const [running, setRunning] = useState(false);
  const [lines, setLines] = useState<Line[]>([]);
  const abortRef = useRef<AbortController | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => () => abortRef.current?.abort(), []);
  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
  }, [lines]);

  const push = (l: Line) => setLines((p) => [...p, l]);

  async function run() {
    const controller = new AbortController();
    abortRef.current = controller;
    setLines([]);
    setRunning(true);
    try {
      const res = await fetch(`${apiBaseUrl}/browse`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          instructions,
          source,
          kind,
          start_url: START_URLS[source],
          user_role: userRole,
        }),
        signal: controller.signal,
      });
      if (!res.ok || !res.body) {
        const detail = await res.json().catch(() => null);
        throw new Error(detail?.detail ?? `Browse request failed (${res.status}).`);
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const parts = buf.split("\n");
        buf = parts.pop() ?? "";
        for (const raw of parts) {
          const line = raw.trim();
          if (!line.startsWith("data:")) continue;
          try {
            const ev = JSON.parse(line.slice(5)) as BrowseEvent;
            const d = describe(ev);
            if (d) push(d);
          } catch {
            /* ignore malformed frame */
          }
        }
      }
    } catch (err) {
      if ((err as Error).name !== "AbortError") push({ tone: "bad", text: (err as Error).message });
    } finally {
      setRunning(false);
      onFinished?.();
    }
  }

  return (
    <section className="rounded-2xl border border-slate-800 bg-slate-950 text-slate-100 shadow-xl">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center justify-between px-4 py-3 text-left"
      >
        <span>
          <span className="block text-[15px] font-medium">Browse a live site</span>
          <span className="block text-xs text-slate-500">Read-only. You log in yourself in the browser window.</span>
        </span>
        <span className="text-slate-500">{open ? "−" : "+"}</span>
      </button>

      {open && (
        <div className="space-y-3 border-t border-slate-800 p-4 text-sm">
          <div className="flex gap-2">
            <select
              value={source}
              onChange={(e) => setSource(e.target.value)}
              disabled={running}
              className="flex-1 rounded-md border border-slate-700 bg-slate-900 px-2 py-1.5"
              aria-label="Site"
            >
              <option value="amazon_in">Amazon India</option>
              <option value="flipkart">Flipkart</option>
            </select>
            <select
              value={kind}
              onChange={(e) => setKind(e.target.value)}
              disabled={running}
              className="flex-1 rounded-md border border-slate-700 bg-slate-900 px-2 py-1.5"
              aria-label="Data kind"
            >
              <option value="order">Orders</option>
              <option value="cart">Cart</option>
              <option value="wishlist">Wishlist</option>
            </select>
          </div>

          <textarea
            value={instructions}
            onChange={(e) => setInstructions(e.target.value)}
            disabled={running}
            rows={5}
            placeholder="Describe the steps, one per line"
            className="w-full resize-y rounded-md border border-slate-700 bg-slate-900 px-3 py-2 text-[13px] focus:border-sky-500 focus:outline-none"
          />

          {running ? (
            <button
              type="button"
              onClick={() => abortRef.current?.abort()}
              className="w-full rounded-lg border border-slate-600 px-3 py-2 hover:bg-slate-800"
            >
              Stop
            </button>
          ) : (
            <button
              type="button"
              onClick={run}
              disabled={instructions.trim().length < 5}
              className="w-full rounded-lg bg-sky-600 px-3 py-2 font-medium text-white hover:bg-sky-500 disabled:opacity-40"
            >
              Open browser and run
            </button>
          )}

          {lines.length > 0 && (
            <ol className="max-h-56 space-y-1.5 overflow-y-auto rounded-lg bg-slate-900 p-3 text-[13px] text-slate-300">
              {lines.map((l, i) => (
                <li key={i} className="flex items-start gap-2">
                  <span className={`mt-1.5 inline-block h-2 w-2 shrink-0 rounded-full ${dot[l.tone]}`} />
                  <span className="break-words">{l.text}</span>
                </li>
              ))}
              <div ref={endRef} />
            </ol>
          )}
        </div>
      )}
    </section>
  );
}
