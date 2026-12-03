"""Gestion des abonnements aux webhooks."""
import secrets
import sqlite3

import httpx

from app.models import OrderStatus
from app.webhooks.models import Subscription
from app.webhooks.repository import WebhookRepository

SECRET_PREFIX = "whsec_"


class InvalidSubscription(ValueError):
    pass


class SubscriptionNotFound(Exception):
    pass


def generate_secret() -> str:
    return SECRET_PREFIX + secrets.token_hex(32)


def validate_url(url: str) -> None:
    """Rejette dès l'abonnement toute URL que le client HTTP refuserait à l'envoi.

    On valide avec httpx lui-même : une URL acceptée ici mais refusée par httpx
    ferait échouer chaque livraison. Validation volontairement limitée au format
    (le SSRF n'est pas traité, voir les risques de la feature).
    """
    try:
        parsed = httpx.URL(url)
        parsed.host.encode("idna")  # hôte invalide (label > 63 car., caractères interdits)
    except (httpx.InvalidURL, ValueError, UnicodeError) as exc:
        raise InvalidSubscription(f"URL invalide : {exc}") from None
    if parsed.scheme not in ("http", "https") or not parsed.host:
        raise InvalidSubscription("l'URL doit être en http ou https")
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise InvalidSubscription("port hors de la plage 1-65535")


class SubscriptionService:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.repo = WebhookRepository(conn)

    def subscribe(self, url: str, statuses: set[OrderStatus]) -> Subscription:
        """Crée un abonnement. Le secret retourné ne sera plus jamais exposé ensuite (D4)."""
        validate_url(url)
        if not statuses:
            raise InvalidSubscription("au moins un statut déclencheur est requis")
        if OrderStatus.PENDING in statuses:
            # Aucune transition ne mène à « pending » : l'abonnement ne se déclencherait jamais.
            raise InvalidSubscription("le statut pending ne peut pas déclencher de webhook")
        with self.conn:
            return self.repo.insert_subscription(url, generate_secret(), frozenset(statuses))

    def list(self) -> list[Subscription]:
        return self.repo.list_subscriptions()

    def unsubscribe(self, sub_id: int) -> None:
        with self.conn:
            if not self.repo.delete_subscription(sub_id):
                raise SubscriptionNotFound(sub_id)
