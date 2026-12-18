"""Synthetic shop data and the ledger of actions the agent has carried out.

The ledger is keyed by run id, so a node that is retried or resumed after a
crash cannot refund or reply twice.
"""
import json
from typing import Protocol

ORDERS = {
    "A100": {"customer": "Asha", "total": 1499.0, "status": "delivered", "days_since_delivery": 3},
    "A101": {"customer": "Ravi", "total": 8999.0, "status": "delivered", "days_since_delivery": 5},
    "A102": {"customer": "Meera", "total": 799.0, "status": "in_transit", "days_since_delivery": None},
    "A103": {"customer": "John", "total": 2499.0, "status": "delivered", "days_since_delivery": 45},
    "A104": {"customer": "Sara", "total": 349.0, "status": "delivered", "days_since_delivery": 1},
}

POLICY = {
    "return_window_days": 30,
    "escalate_refund_above": 5000.0,
}


def find_order(order_id: str | None) -> dict | None:
    order = ORDERS.get((order_id or "").upper())
    return {"order_id": order_id.upper(), **order} if order else None


class Ledger(Protocol):
    def apply(self, run_id: str, action: dict) -> bool: ...
    def get(self, run_id: str) -> dict | None: ...


class MemoryLedger:
    def __init__(self):
        self.rows: dict[str, dict] = {}

    def apply(self, run_id: str, action: dict) -> bool:
        if run_id in self.rows:
            return False
        self.rows[run_id] = action
        return True

    def get(self, run_id: str) -> dict | None:
        return self.rows.get(run_id)


class PostgresLedger:
    def __init__(self, pool):
        self.pool = pool
        with pool.connection() as conn:
            conn.execute(
                "create table if not exists actions("
                "run_id text primary key, action jsonb not null, created_at timestamptz default now())"
            )

    def apply(self, run_id: str, action: dict) -> bool:
        with self.pool.connection() as conn:
            cursor = conn.execute(
                "insert into actions(run_id, action) values (%s, %s) on conflict do nothing",
                (run_id, json.dumps(action)),
            )
            return cursor.rowcount == 1

    def get(self, run_id: str) -> dict | None:
        with self.pool.connection() as conn:
            row = conn.execute("select action from actions where run_id = %s", (run_id,)).fetchone()
        if row is None:
            return None
        return row["action"] if isinstance(row, dict) else row[0]
