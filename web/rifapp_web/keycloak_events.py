"""Reads Keycloak's event log (failed logins), which Keycloak itself keeps for only 7 days.

Needs a confidential client with a service account that has realm-management's view-events role
(see docs/auth.md, "Login stats"). Without KEYCLOAK_STATS_CLIENT_ID this does nothing.
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone

import httpx

from .config import Settings

MEXICO_CITY_OFFSET = timedelta(hours=-6)  # no daylight saving time since 2022
EVENT_TYPES = ("LOGIN_ERROR",)


class KeycloakEventsError(Exception):
    pass


def fetch_event_counts(settings: Settings, days: int = 7, client: httpx.Client | None = None
                       ) -> dict[tuple[str, str], int]:
    """(local day, event type) -> count for the last `days` days."""
    base = settings.keycloak_internal_url
    realm = settings.keycloak_realm
    http = client or httpx.Client(timeout=5)
    try:
        token = http.post(f"{base}/realms/{realm}/protocol/openid-connect/token", data={
            "grant_type": "client_credentials",
            "client_id": settings.keycloak_stats_client_id,
            "client_secret": settings.keycloak_stats_client_secret,
        })
        token.raise_for_status()
        date_from = (datetime.now(timezone.utc) + MEXICO_CITY_OFFSET - timedelta(days=days)).date().isoformat()
        events = http.get(
            f"{base}/admin/realms/{realm}/events",
            params=[("dateFrom", date_from), ("max", "10000"), *[("type", t) for t in EVENT_TYPES]],
            headers={"Authorization": f"Bearer {token.json()['access_token']}"},
        )
        events.raise_for_status()
    except (httpx.HTTPError, KeyError, ValueError) as e:
        raise KeycloakEventsError(str(e)) from e
    finally:
        if client is None:
            http.close()
    counts: Counter = Counter()
    for event in events.json():
        moment = datetime.fromtimestamp(event["time"] / 1000, timezone.utc) + MEXICO_CITY_OFFSET
        counts[(moment.date().isoformat(), event["type"])] += 1
    # Days with no events still get a 0, so a day that had events earlier is corrected.
    today = (datetime.now(timezone.utc) + MEXICO_CITY_OFFSET).date()
    for i in range(days + 1):
        for kind in EVENT_TYPES:
            counts.setdefault(((today - timedelta(days=i)).isoformat(), kind), 0)
    return dict(counts)
