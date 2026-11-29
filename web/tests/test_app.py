import base64
import json

import itsdangerous
import pytest
from fastapi.testclient import TestClient

from rifapp_web.auth import safe_next
from rifapp_web.config import Settings
from rifapp_web.main import create_app, public_name

SECRET = "test-secret"


@pytest.fixture
def settings(tmp_path):
    return Settings(
        app_url="http://testserver", session_secret=SECRET, keycloak_url="http://kc",
        keycloak_internal_url="http://kc", keycloak_realm="rifapp", client_id="rifapp-web",
        client_secret="x", database_path=str(tmp_path / "test.db"),
    )


@pytest.fixture
def client(settings):
    return TestClient(create_app(settings), follow_redirects=False)


def signed_in(client, user_id="u1", name="Ana María", email="ana@example.com"):
    """Writes a session cookie the same way Starlette's SessionMiddleware does."""
    user = {"id": user_id, "name": name, "email": email, "phone_number": None}
    data = base64.b64encode(json.dumps({"user": user}).encode())
    client.cookies.set("rifapp_session", itsdangerous.TimestampSigner(SECRET).sign(data).decode())
    return user


def make_raffle(client, **fields):
    data = {"title": "Rifa", "total_tickets": "10", "prize": "Moto", **fields}
    r = client.post("/raffles", data=data)
    assert r.status_code == 303
    return r.headers["location"].rsplit("/", 1)[1]


@pytest.mark.parametrize("value,expected", [
    ("/r/abc", "/r/abc"),
    ("/r/abc/buy?x=1", "/r/abc/buy?x=1"),
    (None, "/"),
    ("", "/"),
    ("https://evil.example/", "/"),
    ("//evil.example/", "/"),
    ("/\\evil.example", "/"),
])
def test_safe_next(value, expected):
    assert safe_next(value) == expected


def test_buying_requires_login_and_keeps_the_raffle(client, settings):
    from rifapp_web.db import Database
    db = Database(settings.database_path)
    db.upsert_user("owner", "Owner")
    slug = db.create_raffle("owner", "Rifa", "", "Moto", "", 10)

    page = client.get(f"/r/{slug}")
    assert page.status_code == 200
    assert 'property="og:title" content="Rifa"' in page.text

    r = client.get(f"/r/{slug}/buy")
    assert r.status_code == 303
    assert r.headers["location"] == f"/login?next=%2Fr%2F{slug}%2Fbuy"


def test_create_buy_draw_results(client, settings):
    from rifapp_web.db import Database
    db = Database(settings.database_path)
    owner = signed_in(client, "owner", "Ana María")
    db.upsert_user(owner["id"], owner["name"], owner["email"])
    slug = make_raffle(client)

    assert client.post(f"/r/{slug}/buy", data={"number": "3"}).status_code == 303
    again = client.post(f"/r/{slug}/buy", data={"number": "3"})
    assert "was just taken" in again.text
    assert client.post(f"/r/{slug}/buy", data={"number": "99"}).status_code == 400

    page = client.get(f"/r/{slug}")
    assert "Tus boletas: 3" in page.text

    buyer = signed_in(client, "buyer", "Luis")
    db.upsert_user(buyer["id"], buyer["name"])
    assert client.post(f"/r/{slug}/draw").status_code == 403

    signed_in(client, "owner", "Ana María")
    assert client.post(f"/r/{slug}/draw").status_code == 303
    results = client.get(f"/r/{slug}/results")
    assert "Boleta ganadora: <strong>3</strong>" in results.text
    assert "Ana M." in results.text
    assert "ana@example.com" not in results.text


def test_public_name_hides_contact_details():
    row = lambda name, phone=None, email=None: {"name": name, "phone_number": phone, "email": email}
    assert public_name(row("Ana María")) == "Ana M."
    assert public_name(row("+573001234567", phone="+573001234567")) == "+57 ••• ••• 4567"
    assert public_name(row("ana@gmail.com", email="ana@gmail.com")) == "a•••@gmail.com"
    assert public_name(None) == "—"
