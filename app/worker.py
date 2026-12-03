"""Worker de livraison des webhooks (D6).

    python -m app.worker --db orders.db            # boucle infinie
    python -m app.worker --db orders.db --once     # un seul passage (cron)

Un seul worker à la fois : deux workers simultanés peuvent envoyer deux fois la
même livraison (risque accepté, voir docs/features/webhooks-sortants.md).
"""
import argparse
import logging
import sqlite3
import time

import httpx

from app.db import connect
from app.webhooks.delivery import deliver_due

log = logging.getLogger("webhooks.worker")


def run_once(conn: sqlite3.Connection, client: httpx.Client) -> None:
    report = deliver_due(conn, client)
    if report.delivered or report.retried or report.failed:
        log.info("livrés=%d réessais=%d échecs=%d", report.delivered, report.retried, report.failed)


def main(argv: list[str] | None = None, client: httpx.Client | None = None) -> None:
    parser = argparse.ArgumentParser(description="Livre les webhooks en attente.")
    parser.add_argument("--db", default="orders.db", help="chemin de la base SQLite")
    parser.add_argument("--once", action="store_true", help="un seul passage puis sortie")
    parser.add_argument("--interval", type=float, default=5.0, help="secondes entre deux passages")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

    conn = connect(args.db)
    client = client or httpx.Client()
    try:
        if args.once:
            run_once(conn, client)  # en cas d'erreur, le code de sortie non nul alerte le cron
            return
        while True:
            try:
                run_once(conn, client)
            except Exception:
                # ex. base verrouillée : on journalise et on réessaie au passage suivant
                log.exception("passage du worker en échec")
            time.sleep(args.interval)
    finally:
        client.close()
        conn.close()


if __name__ == "__main__":
    main()
