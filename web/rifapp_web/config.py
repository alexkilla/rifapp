"""Settings, read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import timedelta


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
    # Testing switches, for staging and local development only (see staging.py). All off by default.
    reservation_minutes: int = 0  # when set, holds last this many minutes instead of reservation_hours
    dev_login: bool = False       # /dev/login?as=<name> signs anyone in as a test user
    fake_payments: bool = False   # a "Simular pago aprobado" button on order pages
    staging_banner: str = ""      # text of a bar shown on every page

    @property
    def issuer(self) -> str:
        return f"{self.keycloak_url}/realms/{self.keycloak_realm}"

    @property
    def metadata_url(self) -> str:
        # Fetched server-side, so it may use an internal hostname (e.g. http://keycloak:8080
        # inside docker compose). Keycloak still reports the public issuer.
        return f"{self.keycloak_internal_url}/realms/{self.keycloak_realm}/.well-known/openid-configuration"

    @property
    def hold(self) -> timedelta:
        if self.reservation_minutes > 0:
            return timedelta(minutes=self.reservation_minutes)
        return timedelta(hours=self.reservation_hours)

    @property
    def hold_text(self) -> str:
        """How long a hold lasts, in Spanish, e.g. "48 horas" or "5 minutos"."""
        if self.reservation_minutes > 0:
            n = self.reservation_minutes
            return f"{n} minuto" if n == 1 else f"{n} minutos"
        n = self.reservation_hours
        return f"{n} hora" if n == 1 else f"{n} horas"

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
        reservation_minutes=int(os.environ.get("RESERVATION_MINUTES", "0") or 0),
        dev_login=_flag("DEV_LOGIN"),
        fake_payments=_flag("FAKE_PAYMENTS"),
        staging_banner=os.environ.get("STAGING_BANNER", "").strip(),
    )


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")
