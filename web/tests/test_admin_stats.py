from dataclasses import replace
from datetime import datetime, timedelta, timezone

import httpx
from fastapi.testclient import TestClient

from rifapp_web.db import Database
from rifapp_web.keycloak_events import KeycloakEventsError, fetch_event_counts
from rifapp_web.main import create_app

from .test_app import client, settings, signed_in  # noqa: F401  (fixtures)


def test_admin_stats(settings):  # noqa: F811
    today = (datetime.now(timezone.utc) - timedelta(hours=6)).date().isoformat()
    calls = []

    def fake_events(s):
        calls.append(s)
        return {(today, "LOGIN_ERROR"): 4}

    app_settings = replace(settings, keycloak_stats_client_id="rifapp-stats", keycloak_stats_client_secret="s")
    client = TestClient(create_app(app_settings, keycloak_events=fake_events), follow_redirects=False)
    db = Database(settings.database_path)
    db.upsert_user("owner", "Ana María", "ana@example.com")
    db.upsert_user("buyer", "Luis", "luis@example.com")
    db.record_login("owner")
    db.record_login("buyer")
    db.record_login("buyer")
    slug = db.create_raffle("owner", "Rifa", "", "", 5000, 10)
    raffle = db.get_raffle(slug)
    code, _ = db.reserve(raffle["id"], [1, 2, 3], "buyer", 15000, timedelta(hours=48))
    db.mark_paid(db.get_order(code)["id"], "spei")
    db.reserve(raffle["id"], [4], "buyer", 5000, timedelta(hours=48))

    signed_in(client)
    page = client.get("/admin").text
    assert calls  # Keycloak events were read
    assert "Usuarios</span><strong>2</strong>" in page
    assert "Ingresos, 7 días</span><strong>3</strong>" in page and "4 fallidos" in page
    assert "Boletos pagados, 30 días</span><strong>3</strong><small>4 apartados" in page
    assert "SPEI $150" in page and "Mercado Pago $0" in page
    assert f"<td>{today[8:10]}/{today[5:7]}</td><td>2</td><td>3</td><td>4</td>" in page


def test_admin_page_survives_keycloak_errors(settings):  # noqa: F811
    def broken(s):
        raise KeycloakEventsError("down")

    client = TestClient(create_app(replace(settings, keycloak_stats_client_id="x"), keycloak_events=broken),
                        follow_redirects=False)
    Database(settings.database_path).upsert_user("u1", "Ana", "ana@example.com")
    signed_in(client)
    page = client.get("/admin")
    assert page.status_code == 200 and "No se pudieron leer" in page.text


def test_status_checks_database_and_keycloak(client, monkeypatch):  # noqa: F811
    import rifapp_web.main as main
    monkeypatch.setattr(main.httpx, "get", lambda url, timeout: httpx.Response(200, request=httpx.Request("GET", url)))
    assert client.get("/status").json() == {"ok": True}

    def down(url, timeout):
        raise httpx.ConnectError("refused")
    monkeypatch.setattr(main.httpx, "get", down)
    r = client.get("/status")
    assert r.status_code == 503 and r.json() == {"ok": False, "failing": ["keycloak"]}
    assert client.get("/healthz").status_code == 200  # liveness doesn't depend on Keycloak


def test_fetch_event_counts(settings):  # noqa: F811
    moment = datetime.now(timezone.utc) - timedelta(hours=30)
    local_day = (moment - timedelta(hours=6)).date().isoformat()
    seen = {}

    def handler(request):
        if request.url.path.endswith("/token"):
            seen["token"] = request.content.decode()
            return httpx.Response(200, json={"access_token": "abc"})
        seen["events"] = request
        stamp = int(moment.timestamp() * 1000)
        return httpx.Response(200, json=[{"time": stamp, "type": "LOGIN_ERROR"}, {"time": stamp, "type": "LOGIN_ERROR"}])

    s = replace(settings, keycloak_stats_client_id="rifapp-stats", keycloak_stats_client_secret="sec")
    counts = fetch_event_counts(s, client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert "grant_type=client_credentials" in seen["token"] and "client_id=rifapp-stats" in seen["token"]
    assert seen["events"].headers["Authorization"] == "Bearer abc"
    assert seen["events"].url.path == "/admin/realms/rifapp/events"
    assert counts[(local_day, "LOGIN_ERROR")] == 2
    assert len(counts) == 8  # every day of the week, zeros included

    failing = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401)))
    try:
        fetch_event_counts(s, client=failing)
        raise AssertionError("expected an error")
    except KeycloakEventsError:
        pass
