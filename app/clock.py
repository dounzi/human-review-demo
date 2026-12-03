"""Horloge du service.

Toutes les dates sont stockées en ISO 8601 UTC avec microsecondes : ce format
fixe garantit que l'ordre alphabétique des chaînes est l'ordre chronologique,
ce dont dépendent les requêtes « livraisons échues » (next_attempt_at <= now).
"""
from datetime import datetime, timezone


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds")


def now_iso() -> str:
    return iso(utc_now())
