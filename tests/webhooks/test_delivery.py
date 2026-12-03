import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.db import connect
from app.models import OrderStatus
from app.webhooks.delivery import deliver_due
from app.webhooks.repository import WebhookRepository

NOW = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
SECRET = "whsec_test"
# Valeurs attendues de D3, écrites en dur pour que le test ne dépende pas du code testé.
EXPECTED_DELAYS = [timedelta(minutes=m) for m in (1, 5, 30, 120, 720)]
EXPECTED_SENDS = 6


class Clock:
    def __init__(self, start=NOW, tick=timedelta(0)):
        self.t, self.tick = start, tick

    def __call__(self):
        current = self.t
        self.t += self.tick
        return current


class Recorder:
    """Transport HTTP factice : enregistre les requêtes et répond selon un scénario."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        r = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(r, Exception):
            raise r
        return httpx.Response(r)


@pytest.fixture
def setup():
    conn = connect()
    repo = WebhookRepository(conn)
    sub = repo.insert_subscription("https://p.example/hook", SECRET, frozenset({OrderStatus.PAID}))
    payload = json.dumps({"event": "order.status_changed", "order": {"id": 1}})
    delivery_id = repo.insert_delivery(sub.id, "order.status_changed", payload, "2026-01-01T09:59:00.000000+00:00")
    conn.commit()
    return conn, repo, delivery_id, payload


def run(conn, recorder, clock=None):
    with httpx.Client(transport=httpx.MockTransport(recorder)) as client:
        return deliver_due(conn, client, clock or Clock())


def test_success_marks_delivered_with_signed_request(setup):
    conn, repo, delivery_id, payload = setup
    rec = Recorder(200)
    assert run(conn, rec).delivered == 1
    row = repo.get_delivery_row(delivery_id)
    assert row["status"] == "delivered" and row["attempts"] == 1 and row["next_attempt_at"] is None

    req = rec.requests[0]
    assert req.content == payload.encode()
    assert req.headers["X-Webhook-Id"] == str(delivery_id)
    assert req.headers["X-Webhook-Event"] == "order.status_changed"
    ts = req.headers["X-Webhook-Timestamp"]
    assert ts == str(int(NOW.timestamp()))
    expected = hmac.new(SECRET.encode(), f"{ts}.".encode() + payload.encode(), hashlib.sha256).hexdigest()
    assert req.headers["X-Webhook-Signature"] == "sha256=" + expected


@pytest.mark.parametrize("code", [201, 204])
def test_any_2xx_is_success(setup, code):
    conn, repo, delivery_id, _ = setup
    run(conn, Recorder(code))
    assert repo.get_delivery_row(delivery_id)["status"] == "delivered"


def test_full_retry_schedule_then_failure(setup):
    """Suit D3 essai par essai : délais exacts, compteur, puis échec au 6e envoi."""
    conn, repo, delivery_id, _ = setup
    rec = Recorder(503)
    now = NOW
    for attempt in range(1, EXPECTED_SENDS):
        run(conn, rec, Clock(now))
        row = repo.get_delivery_row(delivery_id)
        assert row["status"] == "pending" and row["attempts"] == attempt and row["last_error"] == "HTTP 503"
        now = now + EXPECTED_DELAYS[attempt - 1]
        assert datetime.fromisoformat(row["next_attempt_at"]) == now
        # une seconde trop tôt : rien ne part
        assert run(conn, rec, Clock(now - timedelta(seconds=1))).retried == 0
    run(conn, rec, Clock(now))
    row = repo.get_delivery_row(delivery_id)
    assert row["status"] == "failed" and row["attempts"] == EXPECTED_SENDS
    assert len(rec.requests) == EXPECTED_SENDS


def test_retries_reuse_same_id_and_body(setup):
    conn, _, _, _ = setup
    rec = Recorder(503, 200)
    run(conn, rec, Clock(NOW))
    run(conn, rec, Clock(NOW + EXPECTED_DELAYS[0]))
    first, second = rec.requests
    assert first.headers["X-Webhook-Id"] == second.headers["X-Webhook-Id"]
    assert first.content == second.content
    assert first.headers["X-Webhook-Timestamp"] != second.headers["X-Webhook-Timestamp"]


@pytest.mark.parametrize("error", [httpx.ConnectError("refused"), httpx.ReadTimeout("slow")])
def test_network_errors_are_retried(setup, error):
    conn, repo, delivery_id, _ = setup
    assert run(conn, Recorder(error)).retried == 1
    row = repo.get_delivery_row(delivery_id)
    assert row["last_error"].startswith(type(error).__name__)
    assert datetime.fromisoformat(row["next_attempt_at"]) == NOW + EXPECTED_DELAYS[0]


@pytest.mark.parametrize("code", [408, 429])
def test_retryable_client_errors(setup, code):
    conn, repo, delivery_id, _ = setup
    run(conn, Recorder(code))
    row = repo.get_delivery_row(delivery_id)
    assert row["status"] == "pending" and row["attempts"] == 1 and row["last_error"] == f"HTTP {code}"
    assert datetime.fromisoformat(row["next_attempt_at"]) == NOW + EXPECTED_DELAYS[0]


@pytest.mark.parametrize("code", [301, 400, 401, 404])
def test_definitive_errors_fail_immediately(setup, code):
    conn, repo, delivery_id, _ = setup
    run(conn, Recorder(code))
    row = repo.get_delivery_row(delivery_id)
    assert row["status"] == "failed" and row["attempts"] == 1 and row["next_attempt_at"] is None


def test_definitive_error_after_a_retry(setup):
    conn, repo, delivery_id, _ = setup
    rec = Recorder(503, 400)
    run(conn, rec, Clock(NOW))
    run(conn, rec, Clock(NOW + EXPECTED_DELAYS[0]))
    row = repo.get_delivery_row(delivery_id)
    assert row["status"] == "failed" and row["attempts"] == 2 and row["last_error"] == "HTTP 400"


def test_invalid_url_fails_without_blocking_other_deliveries(setup):
    conn, repo, good_id, _ = setup
    # URL écrite directement en base : l'API la refuserait, mais une donnée ancienne peut exister.
    bad = repo.insert_subscription("http://a.example:abc/", SECRET, frozenset({OrderStatus.PAID}))
    bad_id = repo.insert_delivery(bad.id, "order.status_changed", "{}", "2026-01-01T09:00:00.000000+00:00")
    conn.commit()
    rec = Recorder(200)
    report = run(conn, rec)
    assert repo.get_delivery_row(bad_id)["status"] == "failed"
    assert repo.get_delivery_row(good_id)["status"] == "delivered"
    assert report.failed == 1 and report.delivered == 1


def test_unexpected_error_is_retried_and_does_not_stop_the_batch(setup):
    conn, repo, delivery_id, _ = setup
    other = repo.insert_delivery(1, "order.status_changed", "{}", "2026-01-01T09:59:30.000000+00:00")
    conn.commit()
    rec = Recorder(RuntimeError("bug"), 200)
    report = run(conn, rec)
    assert repo.get_delivery_row(delivery_id)["status"] == "pending"
    assert repo.get_delivery_row(other)["status"] == "delivered"
    assert report.retried == 1 and report.delivered == 1


def test_signature_timestamp_is_taken_at_send_time(setup):
    conn, repo, _, _ = setup
    repo.insert_delivery(1, "order.status_changed", "{}", "2026-01-01T09:59:30.000000+00:00")
    conn.commit()
    rec = Recorder(200)
    run(conn, rec, Clock(NOW, tick=timedelta(minutes=10)))
    stamps = [int(r.headers["X-Webhook-Timestamp"]) for r in rec.requests]
    assert stamps[1] - stamps[0] >= 600
