"""The testing switches: minute holds, test logins, simulated payments, the staging banner."""

import dataclasses
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from rifapp_web.db import Database, utcnow
from rifapp_web.main import create_app
from rifapp_web.staging import is_test_host

from .test_app import client, make_raffle, settings  # noqa: F401  (fixtures)
from .test_app import signed_in as _signed_in


def signed_in(client, user_id):
    """Signs in and creates the user row, as a real login does. "org" is a site admin, so it can organize."""
    email = "ana@example.com" if user_id == "org" else f"{user_id}@example.com"
    user = _signed_in(client, user_id, name=user_id, email=email)
    Database(client.app_settings.database_path).upsert_user(user_id, user_id, user["email"])
    return user


def app_with(settings, **switches):
    client = TestClient(create_app(dataclasses.replace(settings, **switches)), follow_redirects=False)
    client.app_settings = settings
    return client


@pytest.mark.parametrize("url,ok", [
    ("http://localhost:8000", True),
    ("http://testserver", True),
    ("https://staging.rifapp.alexkilla.dev", True),
    ("https://staging-2.rifapp.alexkilla.dev", True),
    ("https://rifapp.alexkilla.dev", False),
    ("https://auth.rifapp.alexkilla.dev", False),
    ("https://rifapp.alexkilla.dev.staging.evil.example", False),
])
def test_is_test_host(url, ok):
    assert is_test_host(url) is ok


@pytest.mark.parametrize("switch", ["dev_login", "fake_payments"])
def test_switches_refuse_to_start_on_production(settings, switch):
    with pytest.raises(RuntimeError, match="DEV_LOGIN and FAKE_PAYMENTS"):
        create_app(dataclasses.replace(settings, app_url="https://rifapp.alexkilla.dev", **{switch: True}))


def test_switches_are_off_by_default(client):
    assert client.get("/dev/login?as=ana").status_code == 404
    assert client.post("/o/ABCDEF/simulate-payment").status_code in (404, 405)
    assert "STAGING" not in client.get("/").text


def test_dev_login_signs_in_a_test_user(settings):
    client = app_with(settings, dev_login=True)
    r = client.get("/dev/login?as=Comprador-07&next=/raffles/new")
    assert r.status_code == 303 and r.headers["location"] == "/raffles/new"
    assert "comprador-07" in client.get("/").text
    with Database(settings.database_path).connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = 'dev:comprador-07'").fetchone()
    assert row["email"] == "comprador-07@test.rifapp.invalid"


@pytest.mark.parametrize("name", ["", "has space", "x" * 33, "../admin"])
def test_dev_login_rejects_odd_names(settings, name):
    assert app_with(settings, dev_login=True).get("/dev/login", params={"as": name}).status_code == 400


def test_dev_login_never_redirects_off_site(settings):
    r = app_with(settings, dev_login=True).get("/dev/login?as=ana&next=https://evil.example/")
    assert r.headers["location"] == "/"


def test_minute_holds(settings):
    client = app_with(settings, reservation_minutes=5)
    signed_in(client, "org")
    slug = make_raffle(client)
    assert "5 minutos" in client.get(f"/r/{slug}/buy?n=3").text
    signed_in(client, "buyer")
    code = client.post(f"/r/{slug}/buy", data={"n": ["3"]}).headers["location"].rsplit("/", 1)[1]
    db = Database(settings.database_path)
    order = db.get_order(code)
    from datetime import datetime
    left = datetime.fromisoformat(order["expires_at"]) - utcnow()
    assert timedelta(minutes=4) < left <= timedelta(minutes=5)
    db.expire_orders(now=utcnow() + timedelta(minutes=6))
    assert db.get_order(code)["status"] == "expired"


def test_simulated_payment(settings):
    client = app_with(settings, fake_payments=True)
    signed_in(client, "org")
    slug = make_raffle(client)
    signed_in(client, "buyer")
    code = client.post(f"/r/{slug}/buy", data={"n": ["3"]}).headers["location"].rsplit("/", 1)[1]
    assert "Simular pago aprobado" in client.get(f"/o/{code}").text
    assert client.post(f"/o/{code}/simulate-payment").status_code == 303
    order = Database(settings.database_path).get_order(code)
    assert order["status"] == "paid" and order["mp_payment_id"].startswith("fake-")
    assert "Simular pago aprobado" not in client.get(f"/o/{code}").text


def test_simulated_late_payment_after_numbers_were_resold(settings):
    client = app_with(settings, fake_payments=True)
    signed_in(client, "org")
    slug = make_raffle(client)
    signed_in(client, "first")
    first = client.post(f"/r/{slug}/buy", data={"n": ["3"]}).headers["location"].rsplit("/", 1)[1]
    db = Database(settings.database_path)
    db.expire_orders(now=utcnow() + timedelta(hours=49))
    signed_in(client, "second")
    assert client.post(f"/r/{slug}/buy", data={"n": ["3"]}).status_code == 303
    signed_in(client, "first")
    assert "como un OXXO pagado tarde" in client.get(f"/o/{first}").text
    client.post(f"/o/{first}/simulate-payment")
    assert db.get_order(first)["status"] == "paid_late"


def test_only_the_buyer_or_organizer_can_simulate(settings):
    client = app_with(settings, fake_payments=True)
    signed_in(client, "org")
    slug = make_raffle(client)
    signed_in(client, "buyer")
    code = client.post(f"/r/{slug}/buy", data={"n": ["3"]}).headers["location"].rsplit("/", 1)[1]
    signed_in(client, "stranger")
    assert client.post(f"/o/{code}/simulate-payment").status_code == 404
    assert Database(settings.database_path).get_order(code)["status"] == "pending"


def test_staging_banner(settings):
    client = app_with(settings, staging_banner="STAGING: pagos de prueba")
    assert "STAGING: pagos de prueba" in client.get("/").text
