"""Payments: Mercado Pago (card, OXXO and whatever else the account accepts) and SPEI transfers.

Mercado Pago: we create a Checkout Pro preference for the order and send the buyer there. When
Mercado Pago tells us about a payment (webhook, or the buyer coming back), we never trust what the
request says: we fetch the payment from Mercado Pago's API with our access token and check it
belongs to the order and covers the amount.

SPEI: the buyer transfers to the organizer's CLABE with the order code as the concept, and the
organizer marks the order as paid.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from datetime import datetime

import httpx

API = "https://api.mercadopago.com"


class PaymentError(RuntimeError):
    pass


class MercadoPago:
    def __init__(self, access_token: str, client: httpx.Client | None = None) -> None:
        self.client = client or httpx.Client(
            base_url=API, timeout=15, headers={"Authorization": f"Bearer {access_token}"})

    def create_checkout(self, *, code: str, title: str, amount_cents: int, return_url: str,
                        notification_url: str | None, expires_at: datetime, payer_email: str | None) -> str:
        """Creates a Checkout Pro preference. Returns the URL to send the buyer to."""
        body = {
            "items": [{
                "id": code,
                "title": title[:250],
                "quantity": 1,
                "currency_id": "MXN",
                "unit_price": amount_cents / 100,
            }],
            "external_reference": code,
            "back_urls": {"success": return_url, "pending": return_url, "failure": return_url},
            "auto_return": "approved",
            "statement_descriptor": "RIFAPP",
            # The latest an OXXO slip (or other cash payment) can be paid. Mercado Pago refunds
            # anything paid after it.
            "date_of_expiration": expires_at.isoformat(timespec="milliseconds"),
            "expires": True,
            "expiration_date_to": expires_at.isoformat(timespec="milliseconds"),
            "payment_methods": {"installments": 1},
        }
        if payer_email:
            body["payer"] = {"email": payer_email}
        if notification_url:
            body["notification_url"] = notification_url
        try:
            r = self.client.post("/checkout/preferences", json=body, headers={"X-Idempotency-Key": f"pref-{code}"})
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise PaymentError(f"Mercado Pago preference failed: {e}") from e
        return r.json()["init_point"]

    def get_payment(self, payment_id: str) -> dict:
        try:
            r = self.client.get(f"/v1/payments/{payment_id}")
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise PaymentError(f"Mercado Pago payment lookup failed: {e}") from e
        return r.json()


def valid_webhook_signature(secret: str, x_signature: str | None, x_request_id: str | None,
                            data_id: str | None) -> bool:
    """Checks Mercado Pago's x-signature header ("ts=...,v1=..."): HMAC-SHA256 of
    "id:{data.id};request-id:{x-request-id};ts:{ts};" with the webhook secret."""
    if not x_signature:
        return False
    parts = dict(p.strip().split("=", 1) for p in x_signature.split(",") if "=" in p)
    ts, v1 = parts.get("ts"), parts.get("v1")
    if not ts or not v1:
        return False
    manifest = ""
    if data_id:
        manifest += f"id:{data_id.lower()};"
    if x_request_id:
        manifest += f"request-id:{x_request_id};"
    manifest += f"ts:{ts};"
    expected = hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, v1)


def payment_covers(payment: dict, code: str, amount_cents: int) -> bool:
    return (payment.get("external_reference") == code
            and payment.get("currency_id") == "MXN"
            and round(float(payment.get("transaction_amount") or 0) * 100) >= amount_cents)


def clean_clabe(value: str) -> str | None:
    """18 digits with a valid check digit, or None. Empty input gives ""."""
    digits = re.sub(r"\D", "", value or "")
    if not digits:
        return ""
    if len(digits) != 18:
        return None
    weights = [3, 7, 1] * 6
    total = sum((int(d) * w) % 10 for d, w in zip(digits[:17], weights))
    return digits if (10 - total % 10) % 10 == int(digits[17]) else None


def clean_whatsapp(value: str) -> str | None:
    """A number wa.me accepts (country code + number, digits only), or None. Empty input gives ""."""
    digits = re.sub(r"\D", "", value or "")
    if not digits:
        return ""
    if len(digits) == 10:  # Mexican number without country code
        return "52" + digits
    if len(digits) == 13 and digits.startswith("521"):  # old Mexican mobile format
        return "52" + digits[3:]
    return digits if 11 <= len(digits) <= 15 else None
