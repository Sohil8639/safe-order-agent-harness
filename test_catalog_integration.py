"""RBAC, freshness pauses, PII redaction and sync-resume checks for the catalog tools."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import api
import llm_agent
from catalog_store import CatalogStore
from ingest_exports import load_orders_csv, load_snapshot_json
from job_store import RunStore
from llm_agent import check_catalog_freshness, run_live_agent_stream
from security import CATALOG_READ_TOOLS, is_tool_authorized, redact_payload


# ---------------------------------------------------------------- helpers
def age(store: CatalogStore, source: str, kind: str, hours: float) -> None:
    ts = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    with sqlite3.connect(store.db_path) as conn:
        conn.execute("UPDATE sync_runs SET synced_at = ? WHERE source = ? AND kind = ?", (ts, source, kind))


def events(gen) -> list[dict]:
    out = []
    for chunk in gen:
        for line in chunk.splitlines():
            if line.startswith("data:"):
                out.append(json.loads(line[5:]))
    return out


def fake_llm(monkeypatch, script):
    """script: list of ('tool', name, args) or ('text', content), consumed one per LLM call."""
    queue = list(script)

    class Msg:
        def __init__(self, kind, a=None, b=None):
            self.content = b if kind == "text" else ""
            self.tool_calls = (
                None
                if kind == "text"
                else [SimpleNamespace(id="call_1", function=SimpleNamespace(name=a, arguments=json.dumps(b)))]
            )

        def model_dump(self, exclude_none=True):
            return {"role": "assistant", "content": self.content or ""}

    def create(**_kw):
        item = queue.pop(0)
        if item[0] == "text":
            return SimpleNamespace(choices=[SimpleNamespace(message=Msg("text", b=item[1]))])
        return SimpleNamespace(choices=[SimpleNamespace(message=Msg("tool", item[1], item[2]))])

    monkeypatch.setattr(
        llm_agent, "client", SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    )


@pytest.fixture
def catalog(tmp_path):
    store = CatalogStore(db_path=tmp_path / "catalog.db")
    store.upsert_orders(
        [{"source": "amazon_in", "order_id": "402-1234567-1234567", "title": "Cable, mail me at a@b.com", "amount": 499}]
    )
    store.replace_saved_items("amazon_in", "cart", [{"item_id": "C1", "title": "Charger", "price_snapshot": 1999}])
    store.replace_saved_items("amazon_in", "wishlist", [{"item_id": "W1", "title": "Lens", "price_snapshot": 50000}])
    return store


@pytest.fixture
def runs(tmp_path):
    return RunStore(db_path=tmp_path / "runs.db")


# ---------------------------------------------------------------- RBAC
@pytest.mark.parametrize("tool", sorted(CATALOG_READ_TOOLS))
@pytest.mark.parametrize("role", ["viewer", "support_agent", "admin"])
def test_catalog_read_tools_allowed_for_known_roles(role, tool):
    assert is_tool_authorized(role, tool)


def test_unknown_role_gets_no_catalog_access_and_viewer_cannot_refund():
    assert not is_tool_authorized("guest", "list_catalog_orders")
    assert not is_tool_authorized("viewer", "issue_refund")
    assert is_tool_authorized("support_agent", "issue_refund")


def test_viewer_refund_is_blocked_in_stream(monkeypatch, catalog, runs):
    fake_llm(monkeypatch, [("tool", "issue_refund", {"order_id": "ORD-101", "amount": 10, "idempotency_key": "k"})])
    evs = events(run_live_agent_stream("refund it", user_role="viewer", catalog=catalog, store=runs))
    assert any(e["event"] == "blocked_unauthorized" for e in evs)


# ---------------------------------------------------------------- freshness
def test_freshness_missing_and_wrong_kind_present():
    assert check_catalog_freshness([], ["order"]) == "missing_export"
    rows = [{"kind": "order", "synced_at": datetime.now(timezone.utc).isoformat()}]
    assert check_catalog_freshness(rows, ["cart"]) == "missing_export"  # other kinds must not mask it
    assert check_catalog_freshness(rows, ["order"]) is None


@pytest.mark.parametrize(
    "kind,hours,expected",
    [
        ("cart", 23, None),
        ("cart", 25, "stale_snapshot"),
        ("wishlist", 6 * 24, None),
        ("wishlist", 8 * 24, "stale_snapshot"),
        ("order", 29 * 24, None),
        ("order", 31 * 24, "stale_snapshot"),
    ],
)
def test_freshness_thresholds(kind, hours, expected):
    ts = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
    assert check_catalog_freshness([{"kind": kind, "synced_at": ts}], [kind]) == expected


def test_stale_cart_pauses_and_persists_run(monkeypatch, catalog, runs):
    age(catalog, "amazon_in", "cart", 48)
    rid = runs.create_run("show my cart", run_id="r1")
    fake_llm(monkeypatch, [("tool", "list_saved_items", {"kind": "cart"})])

    evs = events(run_live_agent_stream("show my cart", run_id=rid, store=runs, catalog=catalog))

    paused = [e for e in evs if e["event"] == "paused_for_sync"]
    assert paused and paused[0]["reason"] == "stale_snapshot" and paused[0]["kinds"] == ["cart"]
    assert not any(e["event"] == "tool_result" for e in evs)  # never guessed
    saved = runs.get_run(rid)
    assert saved["status"] == "paused_for_sync" and saved["pending_action"]["type"] == "sync"


def test_missing_export_pauses(monkeypatch, tmp_path, runs):
    empty = CatalogStore(db_path=tmp_path / "empty.db")
    fake_llm(monkeypatch, [("tool", "list_catalog_orders", {})])
    evs = events(run_live_agent_stream("list my orders", catalog=empty, store=runs))
    assert [e["reason"] for e in evs if e["event"] == "paused_for_sync"] == ["missing_export"]


def test_fresh_data_returns_rows_and_saved_items_are_non_refundable(monkeypatch, catalog, runs):
    fake_llm(monkeypatch, [("tool", "list_saved_items", {"kind": "wishlist"}), ("text", "You have one wishlist item.")])
    evs = events(run_live_agent_stream("show my wishlist", catalog=catalog, store=runs))
    result = next(e for e in evs if e["event"] == "tool_result")["result"]
    assert result["count"] == 1 and result["items"][0]["refundable"] is False


def test_sync_status_tool_never_pauses(monkeypatch, tmp_path, runs):
    empty = CatalogStore(db_path=tmp_path / "empty.db")
    fake_llm(monkeypatch, [("tool", "catalog_sync_status", {}), ("text", "Nothing synced yet.")])
    evs = events(run_live_agent_stream("what is synced?", catalog=empty, store=runs))
    assert not any(e["event"] == "paused_for_sync" for e in evs)


def test_refund_of_saved_item_is_refused(monkeypatch, catalog, runs):
    item_id = catalog.list_saved_items(kind="cart")[0]["item_id"]
    fake_llm(
        monkeypatch,
        [("tool", "issue_refund", {"order_id": item_id, "amount": 5000, "idempotency_key": "k9"}), ("text", "Cannot refund.")],
    )
    evs = events(run_live_agent_stream("refund my cart item", catalog=catalog, store=runs))
    assert not any(e["event"] == "paused_for_hitl" for e in evs)
    assert next(e for e in evs if e["event"] == "tool_result")["result"]["error"] == "not_refundable"


# ---------------------------------------------------------------- PII redaction
def test_ingest_strips_pii_columns_but_keeps_long_order_ids(tmp_path):
    csv_path = tmp_path / "o.csv"
    csv_path.write_text(
        "order_id,title,amount,buyer_name,email,phone\n"
        "402-1234567-1234567,Cable (ping x@y.com),100,Sohil,x@y.com,9876543210\n",
        encoding="utf-8-sig",
    )
    row = load_orders_csv(csv_path, "amazon_in")[0]
    assert row["order_id"] == "402-1234567-1234567"
    assert "x@y.com" not in row["title"] and "REDACTED_EMAIL" in row["title"]
    assert "buyer_name" not in row and "email" not in row


def test_snapshot_json_drops_secret_keys(tmp_path):
    p = tmp_path / "c.json"
    p.write_text(json.dumps([{"item_id": "1", "title": "X", "password": "hunter2", "otp": "123456"}]), encoding="utf-8-sig")
    rec = load_snapshot_json(p, "amazon_in")[0]
    assert "password" not in rec and "otp" not in rec


def test_catalog_tool_output_is_redacted_but_ids_intact(monkeypatch, tmp_path, runs):
    store = CatalogStore(db_path=tmp_path / "c.db")
    store.upsert_orders([{"source": "s", "order_id": "402-1234567-1234567", "title": "Mail me at a@b.com", "amount": 1}])
    fake_llm(monkeypatch, [("tool", "list_catalog_orders", {}), ("text", "done")])
    evs = events(run_live_agent_stream("list my orders", catalog=store, store=runs))
    order = next(e for e in evs if e["event"] == "tool_result")["result"]["orders"][0]
    assert order["order_id"] == "402-1234567-1234567"
    assert "a@b.com" not in order["title"]


def test_redact_payload_covers_secrets_and_email():
    out = redact_payload({"note": "a@b.com sk_abcdefghijklmnop"})
    assert "a@b.com" not in out["note"] and "sk_abcdefghijklmnop" not in out["note"]


# ---------------------------------------------------------------- API: confirm + resume + approve
@pytest.fixture
def client(monkeypatch, catalog, runs):
    monkeypatch.setattr(api, "run_store", runs)
    monkeypatch.setattr(api, "CatalogStore", lambda: catalog)
    monkeypatch.setattr(llm_agent, "CatalogStore", lambda: catalog)
    return TestClient(api.app)


def test_confirm_then_resume_flow(monkeypatch, client, catalog, runs):
    age(catalog, "amazon_in", "cart", 48)
    fake_llm(monkeypatch, [("tool", "list_saved_items", {"kind": "cart"})])
    res = client.post("/stream-agent", json={"goal": "show my cart"})
    rid = res.headers["X-Run-Id"]
    assert runs.get_run(rid)["status"] == "paused_for_sync"

    # still stale -> stays paused, resume is refused
    still = client.post(f"/sync/{rid}/confirm").json()
    assert still["status"] == "still_stale" and still["reason"] == "stale_snapshot"
    assert client.post(f"/sync/{rid}/resume").status_code == 409

    # user re-imports (simulated by refreshing the snapshot), then confirms
    catalog.replace_saved_items("amazon_in", "cart", [{"item_id": "C1", "title": "Charger", "price_snapshot": 1999}])
    assert client.post(f"/sync/{rid}/confirm").json()["status"] == "ready_to_resume"

    fake_llm(monkeypatch, [("tool", "list_saved_items", {"kind": "cart"}), ("text", "One cart item.")])
    resumed = client.post(f"/sync/{rid}/resume")
    assert resumed.headers["X-Run-Id"] == rid
    body = resumed.text
    assert "resumed_after_sync" in body and "tool_result" in body and "paused_for_sync" not in body


def test_confirm_unknown_and_wrong_state(client, runs):
    assert client.post("/sync/nope/confirm").status_code == 404
    rid = runs.create_run("g", run_id="done1")
    runs.update_run(rid, "completed")
    assert client.post(f"/sync/{rid}/confirm").status_code == 409


def test_streamed_hitl_run_can_be_approved_once(monkeypatch, client, runs):
    fake_llm(monkeypatch, [("tool", "issue_refund", {"order_id": "ORD-101", "amount": 2500, "idempotency_key": "idem-1"})])
    rid = client.post("/stream-agent", json={"goal": "refund ORD-101"}).headers["X-Run-Id"]
    assert runs.get_run(rid)["status"] == "awaiting_approval"

    ok = client.post(f"/approve/{rid}", json={"approved": True})
    assert ok.status_code == 200 and "Approved" in ok.json()["final_answer"]
    assert client.post(f"/approve/{rid}", json={"approved": True}).status_code == 409  # no double refund


def test_rejecting_hitl_issues_no_refund(monkeypatch, client, runs):
    from tools import REFUND_LEDGER

    fake_llm(monkeypatch, [("tool", "issue_refund", {"order_id": "ORD-101", "amount": 2500, "idempotency_key": "idem-rej"})])
    rid = client.post("/stream-agent", json={"goal": "refund ORD-101"}).headers["X-Run-Id"]
    out = client.post(f"/approve/{rid}", json={"approved": False}).json()
    assert out["status"] == "rejected" and "idem-rej" not in REFUND_LEDGER


def test_unknown_source_filter_does_not_cause_false_pause(monkeypatch, catalog, runs):
    fake_llm(monkeypatch, [("tool", "list_catalog_orders", {"source": "imported"}), ("text", "ok")])
    evs = events(run_live_agent_stream("show my imported orders", catalog=catalog, store=runs))
    assert not any(e["event"] == "paused_for_sync" for e in evs)
    assert next(e for e in evs if e["event"] == "tool_result")["result"]["count"] == 1


def test_catalog_summary_endpoint_reports_freshness(client, catalog):
    age(catalog, "amazon_in", "cart", 48)
    body = client.get("/catalog/summary").json()
    cart = next(s for s in body["sync"] if s["kind"] == "cart")
    assert cart["fresh"] is False and cart["reason"] == "stale_snapshot"
    assert body["orders"] and body["saved_items"]
