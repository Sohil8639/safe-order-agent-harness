"use client";

import { useCallback, useEffect, useState } from "react";

interface SyncRow {
  source: string;
  kind: string;
  mode: string;
  record_count: number;
  synced_at: string;
  fresh: boolean;
  reason: string | null;
}
interface Summary {
  sync: SyncRow[];
  orders: { order_id: string; source: string; title: string; amount: number; currency: string; status: string }[];
  saved_items: { item_id: string; source: string; kind: string; title: string; price_snapshot: number; currency: string }[];
}

const money = (n: number, c: string) => `${c === "INR" ? "₹" : `${c} `}${Number(n).toLocaleString("en-IN")}`;

function ago(iso: string) {
  const m = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  if (m < 60) return `${m} min ago`;
  if (m < 2880) return `${Math.round(m / 60)} h ago`;
  return `${Math.round(m / 1440)} days ago`;
}

export function CatalogPanel({ apiBaseUrl = "/api/agent", refreshKey = 0 }: { apiBaseUrl?: string; refreshKey?: number }) {
  const [data, setData] = useState<Summary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`${apiBaseUrl}/catalog`, { cache: "no-store" });
      if (!res.ok) throw new Error(`Could not load imported data (${res.status}).`);
      setData(await res.json());
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [apiBaseUrl]);

  useEffect(() => {
    load();
  }, [load, refreshKey]);

  return (
    <aside className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-2xl border border-slate-800 bg-slate-950 text-slate-100 shadow-xl">
      <div className="flex items-center justify-between border-b border-slate-800 px-4 py-3">
        <div>
          <div className="text-[15px] font-medium">Imported data</div>
          <div className="text-xs text-slate-500">Local, PII-redacted. No store logins.</div>
        </div>
        <button
          type="button"
          onClick={load}
          disabled={loading}
          className="rounded-md border border-slate-700 px-2 py-1 text-xs text-slate-300 hover:bg-slate-900 disabled:opacity-40"
        >
          {loading ? "…" : "Refresh"}
        </button>
      </div>

      <div className="flex-1 space-y-5 overflow-y-auto p-4 text-sm">
        {error && <p className="rounded-lg border border-rose-900 bg-rose-950/50 p-2 text-rose-200">{error}</p>}

        {data && (
          <>
            <section>
              <h3 className="mb-2 text-[11px] font-medium uppercase tracking-wide text-slate-500">Sources</h3>
              {data.sync.length === 0 && <p className="text-slate-400">Nothing imported yet.</p>}
              <ul className="space-y-1.5">
                {data.sync.map((s) => (
                  <li
                    key={`${s.source}-${s.kind}`}
                    className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-900 px-3 py-2"
                  >
                    <div>
                      <div className="text-slate-100">
                        {s.source} <span className="capitalize text-slate-400">· {s.kind}</span>
                      </div>
                      <div className="text-xs text-slate-500">
                        {s.record_count} records · {ago(s.synced_at)}
                      </div>
                    </div>
                    <span
                      className={`rounded-full px-2 py-0.5 text-[11px] ${
                        s.fresh ? "bg-emerald-950 text-emerald-300" : "bg-amber-950 text-amber-300"
                      }`}
                    >
                      {s.fresh ? "fresh" : "stale"}
                    </span>
                  </li>
                ))}
              </ul>
            </section>

            <section>
              <h3 className="mb-2 text-[11px] font-medium uppercase tracking-wide text-slate-500">
                Orders ({data.orders.length})
              </h3>
              <ul className="space-y-1.5">
                {data.orders.map((o) => (
                  <li key={`${o.source}-${o.order_id}`} className="rounded-lg border border-slate-800 bg-slate-900 px-3 py-2">
                    <div className="flex justify-between gap-2">
                      <span className="truncate text-slate-100">{o.title}</span>
                      <span className="shrink-0 text-slate-200">{money(o.amount, o.currency)}</span>
                    </div>
                    <div className="text-xs text-slate-500">
                      {o.order_id} · {o.source} · {o.status}
                    </div>
                  </li>
                ))}
              </ul>
            </section>

            <section>
              <h3 className="mb-2 text-[11px] font-medium uppercase tracking-wide text-slate-500">
                Cart &amp; wishlist ({data.saved_items.length})
              </h3>
              <ul className="space-y-1.5">
                {data.saved_items.map((i) => (
                  <li key={`${i.source}-${i.kind}-${i.item_id}`} className="rounded-lg border border-slate-800 bg-slate-900 px-3 py-2">
                    <div className="flex justify-between gap-2">
                      <span className="truncate text-slate-100">{i.title}</span>
                      <span className="shrink-0 text-slate-200">{money(i.price_snapshot, i.currency)}</span>
                    </div>
                    <div className="text-xs text-slate-500">
                      {i.kind} · {i.source} · not refundable
                    </div>
                  </li>
                ))}
              </ul>
            </section>
          </>
        )}
      </div>
    </aside>
  );
}
