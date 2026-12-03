from fastapi.testclient import TestClient

from app.api import create_app


def client():
    return TestClient(create_app())


def test_subscribe_returns_secret_once():
    c = client()
    r = c.post("/webhooks", json={"url": "https://p.example/hook", "statuses": ["paid", "shipped"]})
    assert r.status_code == 201
    body = r.json()
    assert body["secret"].startswith("whsec_")
    assert body["statuses"] == ["paid", "shipped"]
    listed = c.get("/webhooks").json()
    assert [s["id"] for s in listed] == [body["id"]]
    assert "secret" not in listed[0]


def test_subscribe_rejects_non_http_url():
    r = client().post("/webhooks", json={"url": "ftp://p.example", "statuses": ["paid"]})
    assert r.status_code == 422


def test_subscribe_requires_a_status():
    r = client().post("/webhooks", json={"url": "https://p.example", "statuses": []})
    assert r.status_code == 422


def test_unsubscribe():
    c = client()
    sub_id = c.post("/webhooks", json={"url": "https://p.example", "statuses": ["paid"]}).json()["id"]
    assert c.delete(f"/webhooks/{sub_id}").status_code == 204
    assert c.get("/webhooks").json() == []
    assert c.delete(f"/webhooks/{sub_id}").status_code == 404


import pytest


@pytest.mark.parametrize("url", [
    "http://[::1/h",                 # IPv6 mal formée
    "http://a.example:abc/",         # port non numérique
    "http://exé\x00.com/",           # caractère non imprimable
    "http://" + "a" * 64 + ".example/",  # label DNS > 63 caractères
])
def test_subscribe_rejects_urls_the_http_client_would_refuse(url):
    assert client().post("/webhooks", json={"url": url, "statuses": ["paid"]}).status_code == 422


def test_subscribe_rejects_pending_status():
    r = client().post("/webhooks", json={"url": "https://p.example", "statuses": ["pending"]})
    assert r.status_code == 422


def test_listing_masks_credentials_and_query():
    c = client()
    c.post("/webhooks", json={"url": "https://user:pw@p.example/h?token=abc", "statuses": ["paid"]})
    url = c.get("/webhooks").json()[0]["url"]
    assert "pw" not in url and "abc" not in url and url.startswith("https://")


def test_subscribe_rejects_out_of_range_port():
    r = client().post("/webhooks", json={"url": "http://a.example:99999/", "statuses": ["paid"]})
    assert r.status_code == 422


def test_listing_survives_an_invalid_stored_url(tmp_path):
    from app.db import connect
    from app.models import OrderStatus
    from app.webhooks.repository import WebhookRepository

    db = str(tmp_path / "orders.db")
    c = TestClient(create_app(db))
    c.post("/webhooks", json={"url": "https://ok.example/h#frag-secret", "statuses": ["paid"]})
    # Simule une donnée ancienne invalide, écrite avant la validation actuelle.
    with connect(db) as raw:
        WebhookRepository(raw).insert_subscription("http://a.example:abc/", "s", frozenset({OrderStatus.PAID}))
    listed = c.get("/webhooks")
    assert listed.status_code == 200
    urls = [s["url"] for s in listed.json()]
    assert "<url invalide>" in urls and all("frag-secret" not in u for u in urls)
