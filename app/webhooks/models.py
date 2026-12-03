"""Modèle des webhooks sortants."""
from dataclasses import dataclass, field
from enum import Enum

from app.models import OrderStatus


class DeliveryStatus(str, Enum):
    PENDING = "pending"      # en attente d'un (nouvel) essai
    DELIVERED = "delivered"  # le partenaire a répondu 2xx
    FAILED = "failed"        # abandon définitif (erreur non réessayable ou essais épuisés)


@dataclass(frozen=True)
class Subscription:
    id: int
    url: str
    secret: str = field(repr=False)  # jamais dans les logs ni les traces (D4)
    statuses: frozenset[OrderStatus]
    created_at: str


@dataclass(frozen=True)
class Delivery:
    """Une livraison à effectuer, avec ce qu'il faut pour l'envoyer."""
    id: int
    subscription_id: int
    url: str
    secret: str = field(repr=False)
    event_type: str
    payload: str
    attempts: int
