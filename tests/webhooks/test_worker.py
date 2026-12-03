import httpx
from fastapi.testclient import TestClient

from app.api import create_app
from app.db import connect
from app.worker import main, run_once


def test_end_to_end_status_change_is_delivered(tmp_path):
    db = str(tmp_path / "orders.db")
    api = TestClient(create_app(db))
    api.post("/webhooks", json={"url": "https://p.example/hook", "statuses": ["paid"]})
    oid = api.post("/orders", json={"customer": "bob", "amount_cts": 990}).json()["id"]
    api.post(f"/orders/{oid}/status", json={"status": "paid"})

    received = []
    transport = httpx.MockTransport(lambda req: received.append(req) or httpx.Response(204))
    with httpx.Client(transport=transport) as client:
        conn = connect(db)
        run_once(conn, client)
        run_once(conn, client)  # rien de plus à envoyer

    assert len(received) == 1
    assert received[0].url == "https://p.example/hook"


def test_main_once(tmp_path):
    db = str(tmp_path / "orders.db")
    api = TestClient(create_app(db))
    api.post("/webhooks", json={"url": "https://p.example/hook", "statuses": ["paid"]})
    oid = api.post("/orders", json={"customer": "bob", "amount_cts": 990}).json()["id"]
    api.post(f"/orders/{oid}/status", json={"status": "paid"})

    received = []
    client = httpx.Client(transport=httpx.MockTransport(lambda req: received.append(req) or httpx.Response(200)))
    main(["--db", db, "--once"], client=client)
    assert len(received) == 1


def test_loop_survives_a_failing_pass(tmp_path, monkeypatch):
    """En mode boucle, une exception est journalisée et le passage suivant a lieu."""
    import pytest

    import app.worker as worker

    calls = []

    def flaky(conn, client):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database is locked")
        if len(calls) == 3:
            raise KeyboardInterrupt  # sortie de la boucle pour le test

    monkeypatch.setattr(worker, "run_once", flaky)
    monkeypatch.setattr(worker.time, "sleep", lambda s: None)
    with pytest.raises(KeyboardInterrupt):
        worker.main(["--db", str(tmp_path / "o.db")], client=httpx.Client())
    assert len(calls) == 3


def test_once_mode_propagates_errors(tmp_path, monkeypatch):
    """En --once, l'erreur remonte : le cron voit un code de sortie non nul."""
    import pytest

    import app.worker as worker

    def boom(conn, client):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(worker, "run_once", boom)
    with pytest.raises(RuntimeError):
        worker.main(["--db", str(tmp_path / "o.db"), "--once"], client=httpx.Client())
