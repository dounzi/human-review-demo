"""Persistance des abonnements et de l'outbox de livraisons.

Les méthodes n'ouvrent pas de transaction : c'est l'appelant qui décide
(l'outbox doit être écrite dans la transaction du changement de statut).
"""
import logging
import sqlite3

from app.clock import now_iso
from app.models import OrderStatus
from app.webhooks.models import Delivery, DeliveryStatus, Subscription


log = logging.getLogger(__name__)


def _decode_statuses(raw: str) -> frozenset[OrderStatus]:
    """Ignore les statuts inconnus (ex. renommés depuis) plutôt que de faire échouer
    tout changement de statut de commande à cause d'un vieil abonnement."""
    statuses = set()
    for value in raw.split(","):
        try:
            statuses.add(OrderStatus(value))
        except ValueError:
            log.warning("statut inconnu %r ignoré dans un abonnement webhook", value)
    return frozenset(statuses)


def _encode_statuses(statuses: frozenset[OrderStatus]) -> str:
    return ",".join(sorted(s.value for s in statuses))


def _row_to_subscription(row: sqlite3.Row) -> Subscription:
    return Subscription(
        id=row["id"],
        url=row["url"],
        secret=row["secret"],
        statuses=_decode_statuses(row["statuses"]),
        created_at=row["created_at"],
    )


class WebhookRepository:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    # --- abonnements -----------------------------------------------------

    def insert_subscription(self, url: str, secret: str, statuses: frozenset[OrderStatus]) -> Subscription:
        cur = self.conn.execute(
            "INSERT INTO webhook_subscriptions (url, secret, statuses, created_at) VALUES (?, ?, ?, ?)",
            (url, secret, _encode_statuses(statuses), now_iso()),
        )
        return self.get_subscription(cur.lastrowid)

    def get_subscription(self, sub_id: int) -> Subscription | None:
        row = self.conn.execute("SELECT * FROM webhook_subscriptions WHERE id = ?", (sub_id,)).fetchone()
        return _row_to_subscription(row) if row else None

    def list_subscriptions(self) -> list[Subscription]:
        rows = self.conn.execute("SELECT * FROM webhook_subscriptions ORDER BY id").fetchall()
        return [_row_to_subscription(r) for r in rows]

    def delete_subscription(self, sub_id: int) -> bool:
        """Supprime l'abonnement et, par cascade, TOUTES ses livraisons (historique delivered/failed compris)."""
        cur = self.conn.execute("DELETE FROM webhook_subscriptions WHERE id = ?", (sub_id,))
        return cur.rowcount > 0

    def subscriptions_for_status(self, status: OrderStatus) -> list[Subscription]:
        # Filtrage en Python : le nombre d'abonnés reste faible ; à revoir (table de
        # liaison) si on dépasse quelques centaines d'abonnements.
        return [s for s in self.list_subscriptions() if status in s.statuses]

    # --- outbox ----------------------------------------------------------

    def insert_delivery(self, subscription_id: int, event_type: str, payload: str, next_attempt_at: str) -> int:
        now = now_iso()
        cur = self.conn.execute(
            "INSERT INTO webhook_deliveries (subscription_id, event_type, payload, status, attempts,"
            " next_attempt_at, created_at, updated_at) VALUES (?, ?, ?, ?, 0, ?, ?, ?)",
            (subscription_id, event_type, payload, DeliveryStatus.PENDING.value, next_attempt_at, now, now),
        )
        return cur.lastrowid

    def due_deliveries(self, now: str, limit: int) -> list[Delivery]:
        rows = self.conn.execute(
            "SELECT d.id, d.subscription_id, s.url, s.secret, d.event_type, d.payload, d.attempts"
            " FROM webhook_deliveries d JOIN webhook_subscriptions s ON s.id = d.subscription_id"
            " WHERE d.status = ? AND d.next_attempt_at <= ?"
            " ORDER BY d.next_attempt_at, d.id LIMIT ?",
            (DeliveryStatus.PENDING.value, now, limit),
        ).fetchall()
        return [Delivery(**dict(r)) for r in rows]

    def get_delivery_row(self, delivery_id: int) -> sqlite3.Row | None:
        """Lecture brute d'une livraison, pour le diagnostic et les tests."""
        return self.conn.execute("SELECT * FROM webhook_deliveries WHERE id = ?", (delivery_id,)).fetchone()

    def mark_delivered(self, delivery_id: int, attempts: int) -> None:
        self._finish(delivery_id, DeliveryStatus.DELIVERED, attempts, None)

    def mark_failed(self, delivery_id: int, attempts: int, error: str) -> None:
        self._finish(delivery_id, DeliveryStatus.FAILED, attempts, error)

    def schedule_retry(self, delivery_id: int, attempts: int, next_attempt_at: str, error: str) -> None:
        self.conn.execute(
            "UPDATE webhook_deliveries SET attempts = ?, next_attempt_at = ?, last_error = ?, updated_at = ?"
            " WHERE id = ?",
            (attempts, next_attempt_at, error, now_iso(), delivery_id),
        )

    def _finish(self, delivery_id: int, status: DeliveryStatus, attempts: int, error: str | None) -> None:
        self.conn.execute(
            "UPDATE webhook_deliveries SET status = ?, attempts = ?, next_attempt_at = NULL, last_error = ?,"
            " updated_at = ? WHERE id = ?",
            (status.value, attempts, error, now_iso(), delivery_id),
        )
