from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Literal

SavedKind = Literal["wishlist", "cart"]
DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "catalog_store.db"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def redact_order_id(source: str, raw_order_id: str) -> str:
    cleaned = raw_order_id.strip()
    if not cleaned:
        return "UNKNOWN"
    # Keep short merchant-like IDs readable; hash long/email-like strings
    if len(cleaned) <= 32 and "@" not in cleaned:
        return cleaned
    digest = hashlib.sha256(f"{source}:{cleaned}".encode("utf-8")).hexdigest()[:12]
    return f"{source}_{digest}"


@dataclass
class CatalogStore:
    db_path: Path = DEFAULT_DB_PATH

    def __post_init__(self) -> None:
        self.db_path = Path(self.db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS orders (
                    order_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    title TEXT NOT NULL,
                    amount REAL NOT NULL DEFAULT 0.0,
                    currency TEXT NOT NULL DEFAULT 'INR',
                    status TEXT NOT NULL DEFAULT 'unknown',
                    days_since_delivery INTEGER,
                    synced_at TEXT NOT NULL,
                    PRIMARY KEY (source, order_id)
                );

                CREATE TABLE IF NOT EXISTS saved_items (
                    item_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    kind TEXT NOT NULL CHECK (kind IN ('wishlist', 'cart')),
                    title TEXT NOT NULL,
                    price_snapshot REAL NOT NULL DEFAULT 0.0,
                    currency TEXT NOT NULL DEFAULT 'INR',
                    captured_at TEXT NOT NULL,
                    PRIMARY KEY (source, kind, item_id)
                );

                CREATE TABLE IF NOT EXISTS sync_runs (
                    source TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    record_count INTEGER NOT NULL,
                    synced_at TEXT NOT NULL,
                    PRIMARY KEY (source, kind)
                );
                """
            )

    def upsert_orders(self, rows: Iterable[dict[str, Any]], mode: str = "export_csv") -> int:
        now = utc_now_iso()
        by_source: dict[str, int] = {}
        count = 0

        with self._connect() as conn:
            for r in rows:
                source = str(r.get("source", "unknown")).strip().lower()
                raw_oid = str(r.get("order_id") or r.get("order id") or "").strip()
                if not raw_oid:
                    continue
                order_id = redact_order_id(source, raw_oid)
                title = str(r.get("title") or r.get("product_name") or "Item").strip()[:200]
                amount = float(r.get("amount") or 0.0)
                currency = str(r.get("currency") or "INR").strip().upper()
                status = str(r.get("status") or "unknown").strip().lower()
                days = r.get("days_since_delivery")
                days_int = int(days) if days is not None and str(days).isdigit() else None

                conn.execute(
                    """
                    INSERT INTO orders (order_id, source, title, amount, currency, status, days_since_delivery, synced_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source, order_id) DO UPDATE SET
                        title = excluded.title,
                        amount = excluded.amount,
                        currency = excluded.currency,
                        status = excluded.status,
                        days_since_delivery = COALESCE(excluded.days_since_delivery, orders.days_since_delivery),
                        synced_at = excluded.synced_at
                    """,
                    (order_id, source, title, amount, currency, status, days_int, now),
                )
                by_source[source] = by_source.get(source, 0) + 1
                count += 1

            for source, n in by_source.items():
                conn.execute(
                    """
                    INSERT INTO sync_runs (source, kind, mode, record_count, synced_at)
                    VALUES (?, 'order', ?, ?, ?)
                    ON CONFLICT(source, kind) DO UPDATE SET
                        mode = excluded.mode,
                        record_count = excluded.record_count,
                        synced_at = excluded.synced_at
                    """,
                    (source, mode, n, now),
                )
        return count

    def replace_saved_items(
        self,
        source: str,
        kind: SavedKind,
        rows: Iterable[dict[str, Any]],
        mode: str = "snapshot_json",
    ) -> int:
        source_norm = source.strip().lower()
        now = utc_now_iso()
        items = list(rows)

        with self._connect() as conn:
            # Cart/wishlist snapshots represent current state, so replace stale rows for that (source, kind)
            conn.execute(
                "DELETE FROM saved_items WHERE source = ? AND kind = ?",
                (source_norm, kind),
            )
            for idx, r in enumerate(items):
                title = str(r.get("title") or r.get("product_name") or "Saved item").strip()[:200]
                raw_id = str(r.get("item_id") or r.get("asin") or f"{kind}_{idx}")
                item_id = hashlib.sha256(f"{source_norm}:{kind}:{raw_id}:{title}".encode("utf-8")).hexdigest()[:16]
                price = float(r.get("price_snapshot") if r.get("price_snapshot") is not None else (r.get("amount") or 0.0))
                currency = str(r.get("currency") or "INR").strip().upper()

                conn.execute(
                    """
                    INSERT INTO saved_items (item_id, source, kind, title, price_snapshot, currency, captured_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (item_id, source_norm, kind, title, price, currency, now),
                )

            conn.execute(
                """
                INSERT INTO sync_runs (source, kind, mode, record_count, synced_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source, kind) DO UPDATE SET
                    mode = excluded.mode,
                    record_count = excluded.record_count,
                    synced_at = excluded.synced_at
                """,
                (source_norm, kind, mode, len(items), now),
            )
        return len(items)

    def list_orders(self, source: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        sql = "SELECT order_id, source, title, amount, currency, status, days_since_delivery, synced_at FROM orders"
        params: list[Any] = []
        if source:
            sql += " WHERE source = ?"
            params.append(source.strip().lower())
        sql += " ORDER BY synced_at DESC LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def list_saved_items(
        self,
        source: str | None = None,
        kind: SavedKind | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        sql = "SELECT item_id, source, kind, title, price_snapshot, currency, captured_at FROM saved_items"
        clauses: list[str] = []
        params: list[Any] = []
        if source:
            clauses.append("source = ?")
            params.append(source.strip().lower())
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY captured_at DESC LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def has_saved_item(self, item_id: str) -> bool:
        """True if the id belongs to a wishlist/cart snapshot (never refundable)."""
        with self._connect() as conn:
            row = conn.execute("SELECT 1 FROM saved_items WHERE item_id = ? LIMIT 1", (item_id,)).fetchone()
            return row is not None

    def sync_status(self, source: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT source, kind, mode, record_count, synced_at FROM sync_runs"
        params: list[Any] = []
        if source:
            sql += " WHERE source = ?"
            params.append(source.strip().lower())
        sql += " ORDER BY source, kind"
        with self._connect() as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]