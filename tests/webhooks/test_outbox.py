import json
from unittest.mock import patch

import pytest

from app.db import connect
from app.models import OrderStatus
from app.service import InvalidTransition, OrderService
from app.webhooks.repository import WebhookRepository


@pytest.fixture
def conn():
    return connect()


def deliveries(conn):
    return conn.execute("SELECT * FROM webhook_deliveries ORDER BY id").fetchall()


def test_status_change_enqueues_for_matching_subscribers_only(conn):
    repo = WebhookRepository(conn)
    paid_sub = repo.insert_subscription("https://a.example", "s", frozenset({OrderStatus.PAID}))
    repo.insert_subscription("https://b.example", "s", frozenset({OrderStatus.SHIPPED}))
    conn.commit()
    service = OrderService(conn)
    order = service.create_order("alice", 1500)

    service.change_status(order.id, OrderStatus.PAID)

    rows = deliveries(conn)
    assert [r["subscription_id"] for r in rows] == [paid_sub.id]
    payload = json.loads(rows[0]["payload"])
    assert payload["event"] == "order.status_changed"
    assert payload["previous_status"] == "pending"
    assert payload["order"] == {"id": order.id, "customer": "alice", "amount_cts": 1500, "status": "paid"}
    assert rows[0]["status"] == "pending" and rows[0]["attempts"] == 0


def test_invalid_transition_enqueues_nothing(conn):
    WebhookRepository(conn).insert_subscription("https://a.example", "s", frozenset({OrderStatus.DELIVERED}))
    conn.commit()
    service = OrderService(conn)
    order = service.create_order("alice", 1500)
    with pytest.raises(InvalidTransition):
        service.change_status(order.id, OrderStatus.DELIVERED)
    assert deliveries(conn) == []


def test_outbox_failure_rolls_back_status_change(conn):
    WebhookRepository(conn).insert_subscription("https://a.example", "s", frozenset({OrderStatus.PAID}))
    conn.commit()
    service = OrderService(conn)
    order = service.create_order("alice", 1500)
    with patch.object(service.outbox.repo, "insert_delivery", side_effect=RuntimeError("disque plein")):
        with pytest.raises(RuntimeError):
            service.change_status(order.id, OrderStatus.PAID)
    assert service.get_order(order.id).status == OrderStatus.PENDING


def test_event_type_is_identical_in_column_and_payload(conn):
    WebhookRepository(conn).insert_subscription("https://a.example", "s", frozenset({OrderStatus.PAID}))
    conn.commit()
    service = OrderService(conn)
    service.change_status(service.create_order("alice", 1500).id, OrderStatus.PAID)
    row = deliveries(conn)[0]
    assert json.loads(row["payload"])["event"] == row["event_type"] == "order.status_changed"
