import pytest

from app.db import connect
from app.models import OrderStatus
from app.service import InvalidTransition, OrderNotFound, OrderService


@pytest.fixture
def service():
    return OrderService(connect())


def test_create_order_is_pending(service):
    order = service.create_order("alice", 1500)
    assert order.status == OrderStatus.PENDING


def test_rejects_non_positive_amount(service):
    with pytest.raises(ValueError):
        service.create_order("alice", 0)


def test_valid_transition(service):
    order = service.create_order("alice", 1500)
    assert service.change_status(order.id, OrderStatus.PAID).status == OrderStatus.PAID


def test_invalid_transition(service):
    order = service.create_order("alice", 1500)
    with pytest.raises(InvalidTransition):
        service.change_status(order.id, OrderStatus.DELIVERED)


def test_unknown_order(service):
    with pytest.raises(OrderNotFound):
        service.get_order(42)
