"""Enregistrement des événements à livrer (outbox transactionnelle, D2).

Les méthodes `enqueue*` DOIVENT être appelées à l'intérieur de la transaction qui
modifie la donnée métier : si la transaction échoue, aucune livraison n'existe ;
si elle réussit, les livraisons existent forcément. Aucun appel réseau ici.

Ajouter un type d'événement :
1. une constante EVENT_* ci-dessous ;
2. une méthode `enqueue_<evenement>` qui choisit les abonnés et appelle `enqueue` ;
3. l'appeler depuis le service métier, dans sa transaction.
Aujourd'hui les abonnements ne filtrent que sur le statut de commande : un événement
qui n'est pas un changement de statut demandera d'élargir ce filtre (voir la doc).
"""
import json
import sqlite3

from app.clock import now_iso
from app.models import Order, OrderStatus
from app.webhooks.models import Subscription
from app.webhooks.repository import WebhookRepository

EVENT_STATUS_CHANGED = "order.status_changed"


def build_payload(event_type: str, occurred_at: str, data: dict) -> str:
    """Seul endroit qui fabrique un corps de webhook : le type d'événement du corps
    est ainsi toujours celui de la colonne event_type (et de l'en-tête X-Webhook-Event)."""
    return json.dumps(
        {"event": event_type, "occurred_at": occurred_at, **data},
        separators=(",", ":"),
        ensure_ascii=False,
    )


class WebhookOutbox:
    def __init__(self, conn: sqlite3.Connection):
        self.repo = WebhookRepository(conn)

    def enqueue(self, event_type: str, data: dict, subscribers: list[Subscription]) -> list[int]:
        """Crée une livraison immédiatement due par abonné. Le payload est figé ici :
        chaque retry renverra exactement les mêmes octets."""
        now = now_iso()
        payload = build_payload(event_type, now, data)
        return [self.repo.insert_delivery(sub.id, event_type, payload, next_attempt_at=now) for sub in subscribers]

    def enqueue_status_change(self, order: Order, previous: OrderStatus) -> list[int]:
        data = {
            "previous_status": previous.value,
            "order": {
                "id": order.id,
                "customer": order.customer,
                "amount_cts": order.amount_cts,
                "status": order.status.value,
            },
        }
        return self.enqueue(EVENT_STATUS_CHANGED, data, self.repo.subscriptions_for_status(order.status))
