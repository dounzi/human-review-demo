"""Livraison des webhooks en attente (consommateur de l'outbox).

Cycle d'une livraison :
    pending ──2xx──────────────────────────────► delivered
       │  ──erreur réessayable, essais restants─► pending (next_attempt_at reculé)
       └──erreur définitive ou essais épuisés──► failed

Les redirections (3xx) ne sont pas suivies et comptent comme un échec définitif :
suivre une redirection enverrait le webhook vers une URL non validée.

Garantie : « au moins une fois ». Si le processus s'arrête entre l'envoi HTTP et
l'enregistrement du résultat, la livraison sera renvoyée ; le partenaire
déduplique grâce à X-Webhook-Id (D5).
"""
import hashlib
import hmac
import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx

from app.clock import iso, utc_now
from app.webhooks.models import Delivery
from app.webhooks.repository import WebhookRepository

# Délais avant chaque nouvel essai (D3). 1 envoi initial + len(BACKOFF) essais au maximum.
BACKOFF = [
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
    timedelta(hours=12),
]
MAX_ATTEMPTS = 1 + len(BACKOFF)
REQUEST_TIMEOUT_S = 10.0
RETRYABLE_4XX = {408, 429}
# Erreurs levées avant tout envoi : la requête ne pourra jamais partir, inutile de réessayer.
UNSENDABLE = (httpx.InvalidURL, httpx.UnsupportedProtocol, UnicodeError, ValueError)

log = logging.getLogger(__name__)


def sign(secret: str, timestamp: int, body: bytes) -> str:
    """Signature HMAC-SHA256 de "<timestamp>.<body>" (D4)."""
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return "sha256=" + mac.hexdigest()


def build_headers(delivery: Delivery, body: bytes, now: datetime) -> dict[str, str]:
    ts = int(now.timestamp())
    return {
        "Content-Type": "application/json",
        "X-Webhook-Id": str(delivery.id),        # stable d'un essai à l'autre (D5)
        "X-Webhook-Event": delivery.event_type,
        "X-Webhook-Timestamp": str(ts),
        "X-Webhook-Signature": sign(delivery.secret, ts, body),
    }


def is_retryable(status_code: int | None) -> bool:
    """None = pas de réponse (erreur réseau, timeout)."""
    return status_code is None or status_code >= 500 or status_code in RETRYABLE_4XX


@dataclass
class DeliveryReport:
    delivered: int = 0
    retried: int = 0
    failed: int = 0


def deliver_due(
    conn: sqlite3.Connection,
    client: httpx.Client,
    clock: Callable[[], datetime] = utc_now,
    limit: int = 100,
) -> DeliveryReport:
    """Tente toutes les livraisons échues. Chaque résultat est commité aussitôt.

    L'horloge est relue avant chaque envoi : le timestamp signé est celui de
    l'envoi réel, pas celui du début du lot (un partenaire lent ne doit pas
    faire vieillir les signatures des livraisons suivantes au-delà de la
    tolérance anti-rejeu du destinataire). Une livraison en erreur ne bloque
    jamais les suivantes.
    """
    repo = WebhookRepository(conn)
    report = DeliveryReport()
    for delivery in repo.due_deliveries(iso(clock()), limit):
        attempt = delivery.attempts + 1
        body = delivery.payload.encode()
        status_code: int | None = None
        retryable = True
        try:
            sent_at = clock()
            response = client.post(
                delivery.url, content=body, headers=build_headers(delivery, body, sent_at), timeout=REQUEST_TIMEOUT_S
            )
            status_code = response.status_code
            error = None if 200 <= status_code < 300 else f"HTTP {status_code}"
            retryable = is_retryable(status_code)
        except UNSENDABLE as exc:
            error, retryable = f"{type(exc).__name__}: {exc}", False
        except httpx.HTTPError as exc:  # réseau, timeout : réessayable
            error = f"{type(exc).__name__}: {exc}"
        except Exception as exc:  # imprévu : on réessaie plus tard plutôt que de tout arrêter
            log.exception("erreur inattendue sur la livraison %s", delivery.id)
            error = f"{type(exc).__name__}: {exc}"

        with conn:
            if error is None:
                repo.mark_delivered(delivery.id, attempt)
                report.delivered += 1
            elif retryable and attempt < MAX_ATTEMPTS:
                next_at = clock() + BACKOFF[attempt - 1]
                repo.schedule_retry(delivery.id, attempt, iso(next_at), error)
                report.retried += 1
            else:
                repo.mark_failed(delivery.id, attempt, error)
                report.failed += 1
    return report
