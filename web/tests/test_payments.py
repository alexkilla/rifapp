import hashlib
import hmac
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from rifapp_web.config import Settings
from rifapp_web.db import Database, utcnow
from rifapp_web.main import create_app
from rifapp_web.payments import PaymentError, clean_clabe, clean_whatsapp, valid_webhook_signature

from .test_app import SECRET, signed_in

VALID_CLABE = "002010077777777771"


class FakeMercadoPago:
    def __init__(self):
        self.payments = {}
        self.checkouts = []
        self.fail = False

    def create_checkout(self, **kwargs):
        if self.fail:
            raise PaymentError("down")
        self.checkouts.append(kwargs)
        return "https://www.mercadopago.com.mx/checkout/v1/redirect?pref_id=1"

    def get_payment(self, payment_id):
        return self.payments[payment_id]


@pytest.fixture
def settings(tmp_path):
    return Settings(
        app_url="https://rifapp.test", session_secret=SECRET, keycloak_url="http://kc",
        keycloak_internal_url="http://kc", keycloak_realm="rifapp", client_id="rifapp-web",
        client_secret="x", database_path=str(tmp_path / "test.db"), media_dir=str(tmp_path / "media"),
        admin_emails=("ana@example.com",),
        mp_access_token="TEST", mp_webhook_secret="whsec",
    )


@pytest.fixture
def mp():
    return FakeMercadoPago()


@pytest.fixture
def client(settings, mp):
    return TestClient(create_app(settings, mercadopago=mp), follow_redirects=False, base_url="https://rifapp.test")


@pytest.fixture
def db(settings):
    db = Database(settings.database_path)
    db.upsert_user("owner", "Ana María", "ana@example.com")
    db.upsert_user("buyer", "Luis", "luis@example.com")
    return db


@pytest.fixture
def raffle(db):
    return db.create_raffle("owner", "Rifa", "", "Moto", 5000, 10, spei_clabe=VALID_CLABE,
                            spei_bank="BBVA", spei_holder="Ana María", organizer_whatsapp="525512345678")


def reserve(client, slug, *numbers):
    signed_in(client, "buyer", "Luis", "luis@example.com")
    r = client.post(f"/r/{slug}/buy", data={"n": [str(n) for n in numbers]})
    assert r.status_code == 303
    return r.headers["location"].rsplit("/", 1)[1]


def signature(data_id, request_id="req-1", ts="1700000000", secret="whsec"):
    manifest = f"id:{data_id};request-id:{request_id};ts:{ts};"
    v1 = hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
    return {"x-signature": f"ts={ts},v1={v1}", "x-request-id": request_id}


def webhook(client, payment_id, headers=None):
    return client.post(f"/webhooks/mercadopago?data.id={payment_id}&type=payment",
                       json={"type": "payment", "data": {"id": payment_id}},
                       headers=headers if headers is not None else signature(payment_id))


def test_order_page_offers_mercadopago_and_spei(client, raffle, db):
    code = reserve(client, raffle, 3, 7)
    page = client.get(f"/o/{code}").text
    assert "Pagar $100 con Mercado Pago" in page
    assert "002 010 07777777777 1" in page  # CLABE grouped like banks print it
    assert f'data-copy="{code}"' in page  # order code is the SPEI concept
    assert "https://wa.me/525512345678?text=" in page


def test_mercadopago_checkout_and_webhook_marks_paid(client, raffle, db, mp):
    code = reserve(client, raffle, 3, 7)
    r = client.post(f"/o/{code}/mercadopago")
    assert r.status_code == 303 and r.headers["location"].startswith("https://www.mercadopago.com.mx/")
    sent = mp.checkouts[0]
    assert sent["code"] == code and sent["amount_cents"] == 10000
    assert sent["notification_url"] == "https://rifapp.test/webhooks/mercadopago"
    assert sent["payer_email"] == "luis@example.com"

    # OXXO slip issued, not paid yet.
    mp.payments["111"] = {"status": "pending", "external_reference": code, "currency_id": "MXN",
                          "transaction_amount": 100.0}
    assert webhook(client, "111").status_code == 200
    assert db.get_order(code)["status"] == "pending"
    assert "se confirma solo" in client.get(f"/o/{code}").text

    mp.payments["111"]["status"] = "approved"
    assert webhook(client, "111").status_code == 200
    order = db.get_order(code)
    assert order["status"] == "paid" and order["method"] == "mercadopago" and order["mp_payment_id"] == "111"
    assert "¡Pago recibido!" in client.get(f"/o/{code}").text


def test_webhook_rejects_bad_signature_and_short_payments(client, raffle, db, mp):
    code = reserve(client, raffle, 3)
    mp.payments["222"] = {"status": "approved", "external_reference": code, "currency_id": "MXN",
                          "transaction_amount": 1.0}
    assert webhook(client, "222", headers={"x-signature": "ts=1,v1=bad", "x-request-id": "r"}).status_code == 401
    assert webhook(client, "222").status_code == 200
    assert db.get_order(code)["status"] == "pending"  # paid $1 of $50


def test_return_from_mercadopago_checks_the_payment(client, raffle, db, mp):
    code = reserve(client, raffle, 5)
    mp.payments["333"] = {"status": "approved", "external_reference": code, "currency_id": "MXN",
                          "transaction_amount": 50.0}
    # Query params alone prove nothing; the page asks Mercado Pago.
    page = client.get(f"/o/{code}?payment_id=333&status=approved")
    assert "¡Pago recibido!" in page.text
    assert db.get_order(code)["status"] == "paid"


def test_mercadopago_down_shows_an_error(client, raffle, mp):
    code = reserve(client, raffle, 5)
    mp.fail = True
    r = client.post(f"/o/{code}/mercadopago")
    assert r.status_code == 502 and "No pudimos conectar con Mercado Pago" in r.text


def test_unpaid_orders_expire_and_release_numbers(client, raffle, db):
    code = reserve(client, raffle, 3, 7)
    db.expire_orders(now=utcnow() + timedelta(hours=49))
    assert db.get_order(code)["status"] == "expired"
    assert db.taken_numbers(db.get_raffle(raffle)["id"]) == set()
    assert "Apartado vencido" in client.get(f"/o/{code}").text


def test_late_payment_takes_numbers_back_or_flags_a_refund(client, raffle, db, mp):
    first = reserve(client, raffle, 3)
    second = reserve(client, raffle, 4)
    db.expire_orders(now=utcnow() + timedelta(hours=49))

    # Numbers still free: the late payment gets them.
    mp.payments["1"] = {"status": "approved", "external_reference": first, "currency_id": "MXN",
                        "transaction_amount": 50.0}
    webhook(client, "1")
    assert db.get_order(first)["status"] == "paid"
    assert 3 in db.taken_numbers(db.get_raffle(raffle)["id"])

    # Number resold meanwhile: organizer is told to refund.
    signed_in(client, "owner", "Ana María")
    client.post(f"/r/{raffle}/buy", data={"n": "4"})
    mp.payments["2"] = {"status": "approved", "external_reference": second, "currency_id": "MXN",
                        "transaction_amount": 50.0}
    webhook(client, "2")
    assert db.get_order(second)["status"] == "paid_late"
    assert "Reembolsar" in client.get(f"/r/{raffle}/admin").text


def test_organizer_confirms_spei_and_only_organizer_can(client, raffle, db):
    code = reserve(client, raffle, 3)
    assert client.post(f"/o/{code}/paid").status_code == 403  # the buyer can't mark it paid
    signed_in(client, "owner", "Ana María")
    admin = client.get(f"/r/{raffle}/admin").text
    assert "Luis" in admin and "Falta pagar" in admin
    assert client.post(f"/o/{code}/paid").status_code == 303
    order = db.get_order(code)
    assert order["status"] == "paid" and order["method"] == "spei"


def test_buyer_can_cancel_and_pick_again(client, raffle, db):
    code = reserve(client, raffle, 3, 7)
    r = client.post(f"/o/{code}/cancel")
    assert r.headers["location"] == f"/r/{raffle}?n=3&n=7"
    assert db.get_order(code)["status"] == "cancelled"
    assert db.taken_numbers(db.get_raffle(raffle)["id"]) == set()


def test_payment_info_is_validated(client, raffle, db):
    signed_in(client, "owner", "Ana María")
    bad = client.post(f"/r/{raffle}/admin/payment-info", data={"spei_clabe": "002010077777777772",
                                                               "spei_holder": "Ana"})
    assert bad.status_code == 400 and "18 dígitos" in bad.text
    ok = client.post(f"/r/{raffle}/admin/payment-info", data={
        "spei_clabe": "002 010 07777777777 1", "spei_bank": "BBVA", "spei_holder": "Ana", "organizer_whatsapp": "55 1234 5678"})
    assert ok.status_code == 303
    r = db.get_raffle(raffle)
    assert r["spei_clabe"] == VALID_CLABE and r["organizer_whatsapp"] == "525512345678"


def test_no_payment_options_configured(settings, db, tmp_path):
    from dataclasses import replace
    client = TestClient(create_app(replace(settings, mp_access_token="")), follow_redirects=False,
                        base_url="https://rifapp.test")
    slug = db.create_raffle("owner", "Rifa", "", "", 5000, 10)
    code = reserve(client, slug, 1)
    page = client.get(f"/o/{code}").text
    assert "Mercado Pago" not in page and "El organizador te dirá cómo pagar" in page


@pytest.mark.parametrize("value,expected", [
    ("002010077777777771", "002010077777777771"),
    ("002 010 07777777777 1", "002010077777777771"),
    ("002010077777777772", None),  # wrong check digit
    ("12345", None),
    ("", ""),
])
def test_clean_clabe(value, expected):
    assert clean_clabe(value) == expected


@pytest.mark.parametrize("value,expected", [
    ("55 1234 5678", "525512345678"),
    ("+52 1 55 1234 5678", "525512345678"),
    ("+52 55 1234 5678", "525512345678"),
    ("123", None),
    ("", ""),
])
def test_clean_whatsapp(value, expected):
    assert clean_whatsapp(value) == expected


def test_valid_webhook_signature():
    headers = signature("123")
    assert valid_webhook_signature("whsec", headers["x-signature"], "req-1", "123")
    assert not valid_webhook_signature("other", headers["x-signature"], "req-1", "123")
    assert not valid_webhook_signature("whsec", None, "req-1", "123")


def test_card_payments_only_on_admin_raffles(client, db, mp):
    db.upsert_user("other", "Pepe", "pepe@example.com")
    slug = db.create_raffle("other", "Rifa de Pepe", "", "", 5000, 10, spei_clabe=VALID_CLABE,
                            spei_holder="Pepe", organizer_whatsapp="525512345678")
    signed_in(client, "buyer", "Luis")
    assert "en OXXO" not in client.get(f"/r/{slug}/buy?n=2").text
    code = client.post(f"/r/{slug}/buy", data={"n": "2"}).headers["location"].rsplit("/", 1)[1]
    page = client.get(f"/o/{code}").text
    assert "Mercado Pago" not in page and "Transferencia SPEI" in page
    assert client.post(f"/o/{code}/mercadopago").headers["location"] == f"/o/{code}"
    assert mp.checkouts == []
