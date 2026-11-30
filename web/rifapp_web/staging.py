"""Testing switches for staging and local development: test logins and simulated payments.

Both sign people in or mark orders paid without Keycloak or Mercado Pago, so they must never run in
production. They are off unless DEV_LOGIN / FAKE_PAYMENTS are set, and the app refuses to start with
either on unless APP_URL is a local or staging address.
"""

from __future__ import annotations

import re
import secrets
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import RedirectResponse

from .auth import SESSION_USER, current_user, login_redirect, safe_next
from .config import Settings
from .db import Database

LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "testserver", "web"}
TEST_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
TEST_USER_PREFIX = "dev:"


def is_test_host(app_url: str) -> bool:
    """Local addresses, or a host whose first label says staging (staging.example.com, staging-x.example.com)."""
    host = (urlsplit(app_url).hostname or "").lower()
    return host in LOCAL_HOSTS or host.split(".")[0].startswith("staging")


def check_staging_settings(settings: Settings) -> None:
    if (settings.dev_login or settings.fake_payments) and not is_test_host(settings.app_url):
        raise RuntimeError(
            f"DEV_LOGIN and FAKE_PAYMENTS only work on local or staging addresses, not {settings.app_url}. "
            "Turn them off in .env.")


def build_staging_router(settings: Settings, db: Database) -> APIRouter:
    router = APIRouter()

    if settings.dev_login:
        @router.get("/dev/login")
        def dev_login(request: Request, name: str = Query("", alias="as"), next: str | None = None,
                      display: str | None = None):
            """Signs in as test user <name>, created on first use: /dev/login?as=comprador-07&next=/r/abc"""
            name = name.strip().lower()
            if not TEST_NAME.match(name):
                raise HTTPException(status_code=400,
                                    detail="Use ?as=<name>: lowercase letters, digits, - or _, up to 32")
            user = {
                "id": TEST_USER_PREFIX + name,
                "email": f"{name}@test.rifapp.invalid",
                "phone_number": None,
                "name": (display or name)[:60],
            }
            request.session.clear()
            request.session[SESSION_USER] = user
            db.upsert_user(user["id"], user["name"], user["email"], None)
            return RedirectResponse(safe_next(next), status_code=303)

    if settings.fake_payments:
        @router.post("/o/{code}/simulate-payment")
        def simulate_payment(request: Request, code: str):
            """Acts as if Mercado Pago approved the order's payment, even after the hold ran out
            (that's how a late OXXO payment looks)."""
            user = current_user(request)
            if not user:
                return login_redirect(request, f"/o/{code}")
            order = db.get_order(code)
            if order is None:
                raise HTTPException(status_code=404, detail="Order not found")
            raffle = db.get_raffle_by_id(order["raffle_id"])
            if user["id"] not in (order["user_id"], raffle["owner_id"]):
                raise HTTPException(status_code=404, detail="Order not found")
            db.mark_paid(order["id"], "mercadopago", f"fake-{secrets.token_hex(4)}")
            return RedirectResponse(f"/o/{order['code']}", status_code=303)

    return router
