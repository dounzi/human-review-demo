"""Persistance des commandes."""
import sqlite3
from datetime import datetime, timezone

from app.models import Order, OrderStatus


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_to_order(row: sqlite3.Row) -> Order:
    return Order(
        id=row["id"],
        customer=row["customer"],
        amount_cts=row["amount_cts"],
        status=OrderStatus(row["status"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class OrderRepository:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def insert(self, customer: str, amount_cts: int) -> Order:
        now = _now()
        cur = self.conn.execute(
            "INSERT INTO orders (customer, amount_cts, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (customer, amount_cts, OrderStatus.PENDING.value, now, now),
        )
        return self.get(cur.lastrowid)

    def get(self, order_id: int) -> Order | None:
        row = self.conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        return _row_to_order(row) if row else None

    def update_status(self, order_id: int, status: OrderStatus) -> Order:
        self.conn.execute(
            "UPDATE orders SET status = ?, updated_at = ? WHERE id = ?",
            (status.value, _now(), order_id),
        )
        return self.get(order_id)
