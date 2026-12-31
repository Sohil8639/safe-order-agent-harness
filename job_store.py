from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable


class RunStore:
    """SQLite-backed run state and idempotency lock store."""

    def __init__(self, db_path: Path = Path("runs_state/runs.db")) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    goal TEXT NOT NULL,
                    user_role TEXT NOT NULL,
                    status TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS idempotency_locks (
                    idempotency_key TEXT PRIMARY KEY,
                    owner_run_id TEXT NOT NULL,
                    state TEXT NOT NULL,
                    result_json TEXT,
                    lease_expires_at REAL NOT NULL
                )
                """
            )
            conn.commit()

    def create_run(self, goal: str, user_role: str = "support_agent", run_id: str | None = None) -> str:
        rid = run_id or f"run_{uuid.uuid4().hex[:12]}"
        now = time.time()
        payload = {"goal": goal, "events": [], "pending_action": None, "final_answer": None}
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO runs (run_id, goal, user_role, status, payload_json, updated_at)
                VALUES (?, ?, ?, 'queued', ?, ?)
                """,
                (rid, goal, user_role, json.dumps(payload), now),
            )
            conn.commit()
        return rid

    def update_run(
        self,
        run_id: str,
        status: str,
        *,
        event: dict[str, Any] | None = None,
        pending_action: dict[str, Any] | None = None,
        final_answer: str | None = None,
    ) -> None:
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT payload_json FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if not row:
                return
            payload = json.loads(row["payload_json"])
            if event is not None:
                payload["events"].append(event)
            if pending_action is not None:
                payload["pending_action"] = pending_action
            if final_answer is not None:
                payload["final_answer"] = final_answer

            conn.execute(
                """
                UPDATE runs
                SET status = ?, payload_json = ?, updated_at = ?
                WHERE run_id = ?
                """,
                (status, json.dumps(payload), now, run_id),
            )
            conn.commit()

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if not row:
                return None
            payload = json.loads(row["payload_json"])
            return {
                "run_id": row["run_id"],
                "goal": row["goal"],
                "user_role": row["user_role"],
                "status": row["status"],
                "updated_at": row["updated_at"],
                **payload,
            }

    def acquire_idempotency_lease(
        self,
        idempotency_key: str,
        owner_run_id: str,
        lease_ttl_sec: float = 30.0,
    ) -> tuple[bool, dict[str, Any] | None]:
        """
        Returns (acquired, existing_completed_receipt).
        - (True, None): lease acquired; caller may execute side effect.
        - (False, receipt): already completed; return cached receipt.
        - (False, None): another worker holds an active lease; do not double-execute.
        """
        now = time.time()
        expires_at = now + lease_ttl_sec
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM idempotency_locks WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()

            if row:
                if row["state"] == "completed" and row["result_json"]:
                    return False, json.loads(row["result_json"])
                if row["lease_expires_at"] > now:
                    return False, None
                # Stale lease recovery after worker crash/timeout
                conn.execute(
                    """
                    UPDATE idempotency_locks
                    SET owner_run_id = ?, state = 'in_flight', lease_expires_at = ?
                    WHERE idempotency_key = ?
                    """,
                    (owner_run_id, expires_at, idempotency_key),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO idempotency_locks (idempotency_key, owner_run_id, state, result_json, lease_expires_at)
                    VALUES (?, ?, 'in_flight', NULL, ?)
                    """,
                    (idempotency_key, owner_run_id, expires_at),
                )
            conn.commit()
            return True, None

    def complete_idempotency_lease(self, idempotency_key: str, result: dict[str, Any]) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE idempotency_locks
                SET state = 'completed', result_json = ?, lease_expires_at = ?
                WHERE idempotency_key = ?
                """,
                (json.dumps(result), time.time() + 86400, idempotency_key),
            )
            conn.commit()


class AsyncRunExecutor:
    """Lightweight thread-pool runner that persists progress into RunStore."""

    def __init__(self, store: RunStore) -> None:
        self.store = store

    def submit(
        self,
        goal: str,
        worker_fn: Callable[[str, RunStore], None],
        *,
        user_role: str = "support_agent",
        run_id: str | None = None,
    ) -> dict[str, Any]:
        rid = self.store.create_run(goal=goal, user_role=user_role, run_id=run_id)

        def _target() -> None:
            self.store.update_run(rid, "running")
            try:
                worker_fn(rid, self.store)
            except Exception as exc:  # pragma: no cover
                self.store.update_run(
                    rid,
                    "failed",
                    event={"event": "worker_error", "error": str(exc)},
                    final_answer=f"Run failed: {exc}",
                )

        t = threading.Thread(target=_target, daemon=True)
        t.start()
        return {"run_id": rid, "status": "queued"}