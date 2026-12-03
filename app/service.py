"""Règles métier des commandes."""
import sqlite3

from app.models import TRANSITIONS, Order, OrderStatus
from app.repository import OrderRepository
from app.webhooks.outbox import WebhookOutbox


class OrderNotFound(Exception):
    pass


class InvalidTransition(Exception):
    def __init__(self, current: OrderStatus, target: OrderStatus):
        super().__init__(f"transition interdite : {current.value} -> {target.value}")
        self.current = current
        self.target = target


class OrderService:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.repo = OrderRepository(conn)
        self.outbox = WebhookOutbox(conn)

    def create_order(self, customer: str, amount_cts: int) -> Order:
        if amount_cts <= 0:
            raise ValueError("le montant doit être positif")
        with self.conn:
            return self.repo.insert(customer, amount_cts)

    def get_order(self, order_id: int) -> Order:
        order = self.repo.get(order_id)
        if order is None:
            raise OrderNotFound(order_id)
        return order

    def change_status(self, order_id: int, target: OrderStatus) -> Order:
        with self.conn:
            order = self.get_order(order_id)
            if target not in TRANSITIONS[order.status]:
                raise InvalidTransition(order.status, target)
            updated = self.repo.update_status(order_id, target)
            # Même transaction que l'UPDATE : statut et livraisons sont écrits ensemble (D2).
            self.outbox.enqueue_status_change(updated, previous=order.status)
            return updated
