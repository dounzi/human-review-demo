import threading
import time
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.api import create_app
from app.repository import OrderRepository

# Plus de requêtes simultanées que de threads dans le pool d'anyio (40), pour
# détecter un interblocage si le verrou était attendu dans ce pool.
N = 60


def test_requests_are_serialized_without_deadlock():
    # Contexte `with` : une seule boucle asyncio pour tous les appels, comme sous uvicorn.
    with TestClient(create_app()) as client:
        _run_scenario(client)


def _run_scenario(client):
    ids = [client.post("/orders", json={"customer": f"c{i}", "amount_cts": 100}).json()["id"] for i in range(N)]

    active, peak, guard = 0, 0, threading.Lock()
    original = OrderRepository.update_status

    def slow_update(self, order_id, status):
        nonlocal active, peak
        with guard:
            active += 1
            peak = max(peak, active)
        time.sleep(0.005)
        try:
            return original(self, order_id, status)
        finally:
            with guard:
                active -= 1

    with patch.object(OrderRepository, "update_status", slow_update):
        threads = [
            threading.Thread(target=lambda i=i: client.post(f"/orders/{i}/status", json={"status": "paid"}), daemon=True)
            for i in ids
        ]
        for t in threads:
            t.start()
        deadline = time.monotonic() + 20
        for t in threads:
            t.join(timeout=max(0, deadline - time.monotonic()))
        assert not any(t.is_alive() for t in threads), "interblocage : des requêtes ne se terminent pas"

    assert peak == 1
    assert all(client.get(f"/orders/{i}").json()["status"] == "paid" for i in ids)
