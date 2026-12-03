import pytest

from app.db import connect
from app.models import OrderStatus
from app.webhooks.models import DeliveryStatus
from app.webhooks.repository import WebhookRepository

T0 = "2026-01-01T10:00:00.000000+00:00"
T1 = "2026-01-01T10:05:00.000000+00:00"


@pytest.fixture
def repo():
    return WebhookRepository(connect())


def test_subscription_roundtrip(repo):
    sub = repo.insert_subscription("https://p.example/hook", "s3cr3t", frozenset({OrderStatus.PAID, OrderStatus.SHIPPED}))
    assert repo.get_subscription(sub.id) == sub
    assert sub.statuses == {OrderStatus.PAID, OrderStatus.SHIPPED}


def test_subscriptions_for_status_filters(repo):
    paid = repo.insert_subscription("https://a.example", "s", frozenset({OrderStatus.PAID}))
    repo.insert_subscription("https://b.example", "s", frozenset({OrderStatus.SHIPPED}))
    assert [s.id for s in repo.subscriptions_for_status(OrderStatus.PAID)] == [paid.id]


def test_due_deliveries_respects_schedule(repo):
    sub = repo.insert_subscription("https://a.example", "s", frozenset({OrderStatus.PAID}))
    d0 = repo.insert_delivery(sub.id, "order.status_changed", "{}", T0)
    repo.insert_delivery(sub.id, "order.status_changed", "{}", T1)
    due = repo.due_deliveries(T0, limit=10)
    assert [d.id for d in due] == [d0]
    assert due[0].url == "https://a.example" and due[0].secret == "s"


def test_finished_deliveries_are_no_longer_due(repo):
    sub = repo.insert_subscription("https://a.example", "s", frozenset({OrderStatus.PAID}))
    ok = repo.insert_delivery(sub.id, "e", "{}", T0)
    ko = repo.insert_delivery(sub.id, "e", "{}", T0)
    repo.mark_delivered(ok, attempts=1)
    repo.mark_failed(ko, attempts=1, error="HTTP 400")
    assert repo.due_deliveries(T1, limit=10) == []
    assert repo.get_delivery_row(ko)["status"] == DeliveryStatus.FAILED.value


def test_delete_subscription_cascades_to_deliveries(repo):
    sub = repo.insert_subscription("https://a.example", "s", frozenset({OrderStatus.PAID}))
    d = repo.insert_delivery(sub.id, "e", "{}", T0)
    assert repo.delete_subscription(sub.id)
    assert repo.get_delivery_row(d) is None


def test_unknown_stored_status_is_ignored(repo):
    sub = repo.insert_subscription("https://a.example", "s", frozenset({OrderStatus.PAID}))
    repo.conn.execute("UPDATE webhook_subscriptions SET statuses = 'paid,refunded' WHERE id = ?", (sub.id,))
    assert repo.get_subscription(sub.id).statuses == {OrderStatus.PAID}


def test_secret_not_in_repr(repo):
    sub = repo.insert_subscription("https://a.example", "whsec_xyz", frozenset({OrderStatus.PAID}))
    assert "whsec_xyz" not in repr(sub)
