from __future__ import annotations

import argparse
import csv
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from catalog_store import CatalogStore, DEFAULT_DB_PATH, SavedKind
from security import redact_text

PII_KEYS = {
    "email",
    "phone",
    "mobile",
    "address",
    "shipping_address",
    "buyer_name",
    "recipient",
    "card_last4",
    "payment_method",
    "cookie",
    "password",
    "otp",
    "token",
}


FREE_TEXT_KEYS = {"title", "product_name", "item", "status", "order status"}


def _parse_amount(raw: Any) -> float:
    if raw is None:
        return 0.0
    cleaned = re.sub(r"[^0-9.]", "", str(raw))
    return float(cleaned) if cleaned else 0.0


def _days_since(date_str: str | None) -> int | None:
    if not date_str:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%Y/%m/%d", "%d/%m/%Y"):
        try:
            dt = datetime.strptime(date_str.strip()[:10], fmt).replace(tzinfo=timezone.utc)
            return max(0, (datetime.now(timezone.utc) - dt).days)
        except ValueError:
            continue
    return None


def _strip_pii(record: dict[str, Any]) -> dict[str, Any]:
    """Drop PII columns and scrub emails/phones/cards hiding inside remaining text values."""
    # Only free-text fields are scrubbed: the card pattern would mangle long ids such as
    # Amazon's 17-digit "402-1234567-1234567" order numbers.
    return {
        k: redact_text(v) if isinstance(v, str) and k.strip().lower() in FREE_TEXT_KEYS else v
        for k, v in record.items()
        if k.strip().lower() not in PII_KEYS
    }


def load_orders_csv(path: Path, source: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for raw in reader:
            clean = _strip_pii({k.strip().lower(): v for k, v in raw.items() if k})
            order_id = clean.get("order_id") or clean.get("order id") or ""
            title = clean.get("title") or clean.get("product_name") or clean.get("item") or ""
            amount = _parse_amount(clean.get("amount") or clean.get("total") or clean.get("item total"))
            status = clean.get("status") or clean.get("order status") or "unknown"
            delivery_date = clean.get("delivery_date") or clean.get("order date") or ""
            rows.append(
                {
                    "source": source,
                    "order_id": order_id,
                    "title": title,
                    "amount": amount,
                    "currency": clean.get("currency") or "INR",
                    "status": status,
                    "days_since_delivery": clean.get("days_since_delivery") or _days_since(delivery_date),
                }
            )
    return rows


def load_snapshot_json(path: Path, source: str) -> list[dict[str, Any]]:
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    records = payload.get("items", payload) if isinstance(payload, dict) else payload
    if not isinstance(records, list):
        raise ValueError("JSON snapshot must be a list or contain an 'items' list.")

    out: list[dict[str, Any]] = []
    for raw in records:
        if not isinstance(raw, dict):
            continue
        clean = _strip_pii({k.strip().lower(): v for k, v in raw.items()})
        clean["source"] = source
        if "amount" in clean:
            clean["amount"] = _parse_amount(clean["amount"])
        if "price_snapshot" in clean:
            clean["price_snapshot"] = _parse_amount(clean["price_snapshot"])
        out.append(clean)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description="Import PII-redacted catalog exports into SQLite.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--source", required=True, help="e.g. amazon_in, flipkart, internal")
    parser.add_argument("--kind", required=True, choices=["order", "wishlist", "cart"])
    parser.add_argument("--file", required=True, type=Path, help="CSV (for orders) or JSON snapshot")
    args = parser.parse_args()

    store = CatalogStore(db_path=args.db)
    source = args.source.strip().lower()

    if args.kind == "order":
        if args.file.suffix.lower() == ".csv":
            rows = load_orders_csv(args.file, source)
            count = store.upsert_orders(rows, mode="export_csv")
        else:
            rows = load_snapshot_json(args.file, source)
            count = store.upsert_orders(rows, mode="receipt_json")
    else:
        kind: SavedKind = args.kind
        rows = load_snapshot_json(args.file, source)
        count = store.replace_saved_items(source, kind, rows, mode="snapshot_json")

    print(f"Imported {count} {args.kind} record(s) for '{source}' into {store.db_path}")


if __name__ == "__main__":
    main()
