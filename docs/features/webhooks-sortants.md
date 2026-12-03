# Webhooks sortants

> Statut : livré en décembre 2026 (PRs #1 à #6) · Responsable : dounzi

## En une phrase
Quand une commande change de statut, chaque partenaire abonné à ce statut reçoit un POST HTTP signé, livré de façon asynchrone et réessayé en cas d'échec, sans que l'API ne dépende de la disponibilité des partenaires.

## Vue d'ensemble

```
POST /orders/{id}/status                                   (app/api.py)
  └─ OrderService.change_status                             (app/service.py)
       └─ with conn:  ── une seule transaction ──────────────────────────────┐
            ├─ OrderRepository.update_status         UPDATE orders           │
            └─ WebhookOutbox.enqueue_status_change   INSERT webhook_deliveries (1 par abonné)
                                                     (app/webhooks/outbox.py)

python -m app.worker [--once]                               (app/worker.py)
  └─ deliver_due(conn, client, clock)                       (app/webhooks/delivery.py)
       ├─ WebhookRepository.due_deliveries   status = pending ET next_attempt_at <= maintenant
       ├─ build_headers + sign               HMAC-SHA256 de "<timestamp>.<corps>"
       ├─ client.post(url)
       └─ 2xx → delivered · réessayable → pending (+ backoff) · sinon / épuisé → failed

POST /webhooks · GET /webhooks · DELETE /webhooks/{id}      (app/api.py → app/webhooks/subscriptions.py)
```

Points d'entrée : les routes `/webhooks` (gestion des abonnements), la route existante `POST /orders/{id}/status` (qui alimente l'outbox) et la commande `python -m app.worker` (qui la vide).

Stockage : deux tables SQLite définies dans `app/db.py`, `webhook_subscriptions` et `webhook_deliveries` (l'outbox).

## Composants

| Module / fichier | Responsabilité | Dépend de |
|---|---|---|
| `app/webhooks/models.py` | `Subscription`, `Delivery`, `DeliveryStatus` | `app/models.py` |
| `app/webhooks/repository.py` | SQL des abonnements et de l'outbox ; **n'ouvre jamais de transaction** | `app/clock.py` |
| `app/webhooks/subscriptions.py` | Validation d'URL, génération du secret, abonnement/désabonnement | repository, httpx |
| `app/webhooks/outbox.py` | Construction du payload et insertion des livraisons ; **aucun appel réseau** | repository |
| `app/webhooks/delivery.py` | Signature, envoi, classification des erreurs, backoff | repository, httpx |
| `app/worker.py` | Boucle / passage unique, gestion des erreurs de passage | delivery |
| `app/api.py` | Routes `/webhooks`, masquage des URL, sérialisation des requêtes | subscriptions |
| `app/clock.py` | Format de date unique (ISO UTC, microsecondes) | — |

## Décisions de conception

Le détail (contexte, options, raisons) est dans l'historique de la feature ; voici ce qu'il faut savoir avant de modifier le code.

| # | Choix | Alternative écartée | Pourquoi |
|---|---|---|---|
| D1 | Abonnements par API, en base, filtrés par statut | URL unique en configuration | Plusieurs partenaires, sans redéploiement |
| D2 | **Outbox transactionnelle** + worker | Appel HTTP dans la requête | Aucun événement perdu ou fantôme ; l'API ne dépend pas des partenaires |
| D3 | 1 envoi + 5 réessais (1 min, 5 min, 30 min, 2 h, 12 h) | Un seul essai | Absorber les pannes passagères sans marteler un partenaire en panne longue |
| D4 | Signature HMAC-SHA256 avec un secret par abonnement, renvoyé **uniquement** à la création | Pas de signature | Standard de fait (Stripe, GitHub) ; le timestamp permet au partenaire de refuser les rejeux |
| D5 | `X-Webhook-Id` = id de la livraison, identique à chaque réessai | — | Le partenaire déduplique (la garantie est « au moins une fois ») |
| D6 | Worker en simple commande | File de messages (Redis…) | Pas d'infrastructure en plus ; testable de façon déterministe |
| D7 | Requêtes HTTP sérialisées par un verrou asyncio | Connexion par requête | La connexion SQLite est partagée : sans verrou, une requête peut annuler la transaction d'une autre |
| D8 | Désabonnement = suppression en cascade, **historique compris** | Suppression logique | Simplicité ; à revoir si l'historique devient nécessaire |
| D9 | `/webhooks` non authentifié | Jeton d'admin | Cohérent avec le reste de l'API de démo ; risque connu |

## Invariants et hypothèses

| Invariant | Garanti par |
|---|---|
| Une livraison existe **si et seulement si** le changement de statut a été commité | Appel de `enqueue_status_change` dans le `with self.conn:` de `OrderService.change_status` ; test `test_outbox_failure_rolls_back_status_change` |
| Aucune requête n'interfère avec la transaction d'une autre | Middleware `serialize_requests` dans `create_app` ; test `test_requests_are_serialized_without_deadlock` |
| Le corps envoyé est identique à chaque réessai | Payload figé à l'insertion (`WebhookOutbox.enqueue`) ; test `test_retries_reuse_same_id_and_body` |
| `next_attempt_at <= now` en comparaison de chaînes = comparaison chronologique | Toutes les dates passent par `clock.iso()` (format fixe) |
| Le champ `event` du corps = colonne `event_type` = en-tête `X-Webhook-Event` | Un seul constructeur : `build_payload` |
| Le timestamp signé est celui de l'envoi réel | `deliver_due` relit `clock()` avant chaque POST |
| Une livraison en erreur ne bloque jamais les suivantes | `try/except` par livraison dans `deliver_due` |
| Le secret n'apparaît ni dans les listings, ni dans les logs, ni dans `repr` | `_subscription_view`, `field(repr=False)` |
| Un seul worker tourne à la fois | **Non garanti** : responsabilité de l'exploitation (voir « Ne fait pas ») |

## Comment étendre

### Ajouter un nouveau type d'événement lié au statut (ex. `order.cancelled` avec un payload spécifique)
1. `app/webhooks/outbox.py` : ajouter une constante `EVENT_ORDER_CANCELLED = "order.cancelled"` et une méthode `enqueue_order_cancelled(order)` qui construit `data` puis appelle `self.enqueue(EVENT_..., data, self.repo.subscriptions_for_status(OrderStatus.CANCELLED))`.
2. `app/service.py` : l'appeler **dans** le `with self.conn:` de la méthode métier concernée.
3. Tests : s'inspirer de `tests/webhooks/test_outbox.py` (y compris le test de rollback).

⚠️ Piège : appeler `enqueue_*` hors de la transaction métier casse l'invariant n°1 (événement perdu ou fantôme). Ne jamais appeler un partenaire depuis une requête API.

### Ajouter un événement qui n'est pas un changement de statut (ex. `order.created`)
Les abonnements ne savent filtrer que sur un `OrderStatus`. Il faut d'abord généraliser le filtre :
1. Schéma (`app/db.py`) : remplacer ou compléter la colonne `statuses` par une liste d'événements (`events`), avec une migration des abonnements existants.
2. `Subscription` (`models.py`), `_decode_statuses`/`_encode_statuses` et `subscriptions_for_status` (`repository.py`) : filtrer par type d'événement.
3. `CreateSubscription` (`api.py`) et `SubscriptionService.subscribe` : accepter et valider les événements.
4. Puis suivre la recette précédente.

### Changer la politique de réessai
Modifier la table `BACKOFF` dans `app/webhooks/delivery.py` (le nombre d'envois en découle : `MAX_ATTEMPTS = 1 + len(BACKOFF)`), et les valeurs attendues **écrites en dur** dans `tests/webhooks/test_delivery.py` (`EXPECTED_DELAYS`, `EXPECTED_SENDS`). Les livraisons déjà planifiées gardent leur `next_attempt_at`.

Pour changer ce qui est réessayable : `is_retryable` (codes HTTP) et le tuple `UNSENDABLE` (erreurs avant envoi, jamais réessayées).

### Changer le transport HTTP (proxy, mTLS, timeouts)
Le client `httpx.Client` est injecté : le construire différemment dans `app/worker.py:main`. `REQUEST_TIMEOUT_S` est dans `delivery.py`.

### Passer à plusieurs workers
Sélectionner et verrouiller les livraisons de façon atomique (sur PostgreSQL : `SELECT … FOR UPDATE SKIP LOCKED` dans `due_deliveries`), ou utiliser un verrou applicatif. Aujourd'hui, deux workers peuvent envoyer deux fois la même livraison.

### Passer de SQLite à une vraie base
Remplacer le verrou de `create_app` (D7) par une connexion par requête (dépendance FastAPI), puis vérifier que `change_status` ouvre bien une transaction explicite.

## Ce que la feature ne fait pas (volontairement)
- Pas d'événement à la création de commande ; s'abonner à `pending` est refusé (jamais déclenché).
- Pas de rejeu manuel d'une livraison en échec, pas de rotation de secret, pas d'interface d'administration.
- Pas d'authentification sur `/webhooks` (D9).
- Pas de protection SSRF au-delà du format d'URL : une URL peut viser le réseau interne. Les redirections ne sont pas suivies (un 3xx = échec définitif).
- Pas de conservation de l'historique au désabonnement (D8).
- Pas de garantie « exactement une fois » : un crash entre l'envoi et l'enregistrement du résultat, ou deux workers simultanés, produisent un doublon (dédupliquable grâce à `X-Webhook-Id`).

## Tests
`python3 -m pytest -q` — tests de la feature dans `tests/webhooks/` :
- `test_repository.py` : persistance, cascade, statuts inconnus ;
- `test_subscriptions_api.py` : validation d'URL, secret, masquage ;
- `test_outbox.py` : écriture transactionnelle, rollback ;
- `test_delivery.py` : signature (HMAC recalculé indépendamment), planning complet D3, classification des erreurs, idempotence ;
- `test_worker.py` : bout en bout, robustesse de la boucle, `--once` ;
- `tests/test_concurrency.py` : sérialisation sans interblocage (60 requêtes simultanées).

## Historique
- 2026-12 — création : PRs #1 (mécanique) à #6 (livraison et worker).
