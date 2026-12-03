from fastapi.testclient import TestClient

from app.api import create_app


def test_order_lifecycle():
    client = TestClient(create_app())
    r = client.post("/orders", json={"customer": "bob", "amount_cts": 990})
    assert r.status_code == 201
    oid = r.json()["id"]
    assert client.post(f"/orders/{oid}/status", json={"status": "paid"}).status_code == 200
    assert client.post(f"/orders/{oid}/status", json={"status": "pending"}).status_code == 409
    assert client.get("/orders/999").status_code == 404
