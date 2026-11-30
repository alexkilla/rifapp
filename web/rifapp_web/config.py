"""Settings, read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    app_url: str
    session_secret: str
    keycloak_url: str
    keycloak_internal_url: str
    keycloak_realm: str
    client_id: str
    client_secret: str
    database_path: str
    media_dir: str = "media"  # uploaded raffle pictures
    # Mercado Pago (card and OXXO). Empty access token: the option isn't offered.
    mp_access_token: str = ""
    mp_webhook_secret: str = ""  # Your integrations > Webhooks; empty skips the signature check
    reservation_hours: int = 48  # how long picked numbers are held while the buyer pays
    # Emails (lowercase) of the site's admins: they see /admin, approve organizers, and are organizers.
    admin_emails: tuple[str, ...] = ()
    # Whose raffles offer card and OXXO through the one Mercado Pago account: "admins" or "all".
    card_payments_for: str = "admins"
    # Optional: a Keycloak client allowed to read login events, for failed-login counts on /admin.
    keycloak_stats_client_id: str = ""
    keycloak_stats_client_secret: str = ""

    @property
    def issuer(self) -> str:
        return f"{self.keycloak_url}/realms/{self.keycloak_realm}"

    @property
    def metadata_url(self) -> str:
        # Fetched server-side, so it may use an internal hostname (e.g. http://keycloak:8080
        # inside docker compose). Keycloak still reports the public issuer.
        return f"{self.keycloak_internal_url}/realms/{self.keycloak_realm}/.well-known/openid-configuration"

    @property
    def secure_cookies(self) -> bool:
        return self.app_url.startswith("https://")


def load_settings() -> Settings:
    keycloak_url = os.environ.get("KEYCLOAK_URL", "http://localhost:8080").rstrip("/")
    return Settings(
        app_url=os.environ.get("APP_URL", "http://localhost:8000").rstrip("/"),
        session_secret=os.environ.get("SESSION_SECRET", "dev-only-change-me"),
        keycloak_url=keycloak_url,
        keycloak_internal_url=os.environ.get("KEYCLOAK_INTERNAL_URL", keycloak_url).rstrip("/"),
        keycloak_realm=os.environ.get("KEYCLOAK_REALM", "rifapp"),
        client_id=os.environ.get("OIDC_CLIENT_ID", "rifapp-web"),
        client_secret=os.environ.get("OIDC_CLIENT_SECRET", "dev-only-change-me"),
        database_path=os.environ.get("DATABASE_PATH", "rifapp.db"),
        media_dir=os.environ.get("MEDIA_DIR", "media"),
        mp_access_token=os.environ.get("MP_ACCESS_TOKEN", ""),
        mp_webhook_secret=os.environ.get("MP_WEBHOOK_SECRET", ""),
        reservation_hours=int(os.environ.get("RESERVATION_HOURS", "48")),
        admin_emails=tuple(e.strip().lower() for e in os.environ.get("ADMIN_EMAILS", "").split(",") if e.strip()),
        card_payments_for=os.environ.get("CARD_PAYMENTS_FOR", "admins").strip().lower(),
        keycloak_stats_client_id=os.environ.get("KEYCLOAK_STATS_CLIENT_ID", ""),
        keycloak_stats_client_secret=os.environ.get("KEYCLOAK_STATS_CLIENT_SECRET", ""),
    )
