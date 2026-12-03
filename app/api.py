"""API HTTP des commandes."""
import asyncio

import httpx
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from app.db import connect
from app.models import OrderStatus
from app.service import InvalidTransition, OrderNotFound, OrderService
from app.webhooks.models import Subscription
from app.webhooks.subscriptions import InvalidSubscription, SubscriptionNotFound, SubscriptionService


class CreateOrder(BaseModel):
    customer: str = Field(min_length=1)
    amount_cts: int = Field(gt=0)


class ChangeStatus(BaseModel):
    status: OrderStatus


class CreateSubscription(BaseModel):
    url: str
    statuses: list[OrderStatus] = Field(min_length=1)


def _masked_url(url: str) -> str:
    """Masque identifiants, paramètres et fragment de l'URL dans les listings (ils
    peuvent contenir des jetons). Un jeton placé dans le chemin n'est pas masqué."""
    try:
        parsed = httpx.URL(url)
    except Exception:
        # Donnée ancienne invalide : ne jamais faire échouer tout le listing pour une ligne.
        return "<url invalide>"
    if parsed.userinfo:
        parsed = parsed.copy_with(username="***", password=None)
    if parsed.query:
        parsed = parsed.copy_with(query=b"***")
    if parsed.fragment:
        parsed = parsed.copy_with(fragment="***")
    return str(parsed)


def _subscription_view(sub: Subscription, with_secret: bool = False) -> dict:
    view = {
        "id": sub.id,
        "url": sub.url if with_secret else _masked_url(sub.url),
        "statuses": sorted(s.value for s in sub.statuses),
        "created_at": sub.created_at,
    }
    if with_secret:
        view["secret"] = sub.secret
    return view


def create_app(db_path: str = ":memory:") -> FastAPI:
    # Une seule connexion SQLite est partagée par tous les threads de FastAPI, et
    # `with conn:` commite ou annule la transaction de la CONNEXION, pas du thread :
    # deux requêtes entrelacées pourraient annuler ou valider le travail l'une de
    # l'autre. On sérialise donc les requêtes (débit suffisant pour SQLite).
    # Le verrou est attendu dans la boucle asyncio (middleware async) et non dans un
    # thread du pool : attendre dans le pool l'épuiserait et figerait l'API dès
    # 40 requêtes simultanées (la requête qui tient le verrou n'aurait plus de thread).
    # Ce verrou suppose une seule boucle asyncio par application (cas d'uvicorn) :
    # dans les tests concurrents, utiliser `with TestClient(app) as client`.
    # Avec plusieurs processus uvicorn, chacun a son verrou : c'est alors SQLite
    # qui arbitre entre processus.
    db_lock = asyncio.Lock()
    app = FastAPI(title="Orders")

    @app.middleware("http")
    async def serialize_requests(request: Request, call_next):
        async with db_lock:
            return await call_next(request)
    conn = connect(db_path)
    service = OrderService(conn)
    subscriptions = SubscriptionService(conn)

    @app.post("/orders", status_code=201)
    def create_order(body: CreateOrder):
        return service.create_order(body.customer, body.amount_cts)

    @app.get("/orders/{order_id}")
    def get_order(order_id: int):
        try:
            return service.get_order(order_id)
        except OrderNotFound:
            raise HTTPException(404, "commande introuvable")

    @app.post("/orders/{order_id}/status")
    def change_status(order_id: int, body: ChangeStatus):
        try:
            return service.change_status(order_id, body.status)
        except OrderNotFound:
            raise HTTPException(404, "commande introuvable")
        except InvalidTransition as e:
            raise HTTPException(409, str(e))

    @app.post("/webhooks", status_code=201)
    def subscribe(body: CreateSubscription):
        try:
            sub = subscriptions.subscribe(body.url, set(body.statuses))
        except InvalidSubscription as e:
            raise HTTPException(422, str(e))
        # Seule réponse qui contient le secret (D4).
        return _subscription_view(sub, with_secret=True)

    @app.get("/webhooks")
    def list_subscriptions():
        return [_subscription_view(s) for s in subscriptions.list()]

    @app.delete("/webhooks/{sub_id}", status_code=204)
    def unsubscribe(sub_id: int):
        try:
            subscriptions.unsubscribe(sub_id)
        except SubscriptionNotFound:
            raise HTTPException(404, "abonnement introuvable")

    return app
