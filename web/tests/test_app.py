import base64
import json

import itsdangerous
import pytest
from fastapi.testclient import TestClient

from rifapp_web.auth import safe_next
from rifapp_web.config import Settings
from rifapp_web.main import create_app, mxn, parse_mxn, public_name

SECRET = "test-secret"
VALID_CLABE = "002010077777777771"
PAYMENT_FIELDS = {"spei_clabe": VALID_CLABE, "spei_holder": "Ana María López", "organizer_whatsapp": "5512345678",
                  "draw_at": "2099-12-14T20:00"}


@pytest.fixture
def settings(tmp_path):
    return Settings(
        app_url="http://testserver", session_secret=SECRET, keycloak_url="http://kc",
        keycloak_internal_url="http://kc", keycloak_realm="rifapp", client_id="rifapp-web",
        client_secret="x", database_path=str(tmp_path / "test.db"), media_dir=str(tmp_path / "media"),
        admin_emails=("ana@example.com",),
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
    files = fields.pop("files", None)
    data = {"title": "Rifa", "total_tickets": "10", "prize": "Moto", "ticket_price": "50", **PAYMENT_FIELDS, **fields}
    r = client.post("/raffles", data=data, files=files)
    assert r.status_code == 303
    return r.headers["location"].split("?")[0].rsplit("/", 1)[1]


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


def test_buying_requires_login_and_keeps_the_picked_numbers(client, settings):
    from rifapp_web.db import Database
    db = Database(settings.database_path)
    db.upsert_user("owner", "Owner")
    slug = db.create_raffle("owner", "Rifa", "", "Moto", 5000, 10)

    page = client.get(f"/r/{slug}")
    assert page.status_code == 200
    assert 'property="og:title" content="Rifa"' in page.text
    assert "Boleto $50 MXN. Quedan 10 de 10 boletos. Moto" in page.text

    r = client.get(f"/r/{slug}/buy?n=3&n=7")
    assert r.status_code == 303
    assert r.headers["location"] == f"/login?next=%2Fr%2F{slug}%2Fbuy%3Fn%3D3%26n%3D7"

    # Nothing picked: back to the raffle instead of a login prompt.
    assert client.get(f"/r/{slug}/buy").headers["location"] == f"/r/{slug}"


def test_create_pick_reserve_pay_draw_results(client, settings):
    from rifapp_web.db import Database
    db = Database(settings.database_path)
    owner = signed_in(client, "owner", "Ana María")
    db.upsert_user(owner["id"], owner["name"], owner["email"])
    slug = make_raffle(client)

    checkout = client.get(f"/r/{slug}/buy?n=7&n=3&n=99")
    assert "<strong>3, 7</strong>" in checkout.text
    assert "Total: <strong>$100 MXN</strong>" in checkout.text

    r = client.post(f"/r/{slug}/buy", data={"n": ["3", "7"]})
    assert r.status_code == 303
    code = r.headers["location"].rsplit("/", 1)[1]
    order_page = client.get(f"/o/{code}")
    assert "Paga tus boletos" in order_page.text and "$100 MXN" in order_page.text

    again = client.post(f"/r/{slug}/buy", data={"n": ["3", "4"]})
    assert again.status_code == 409
    assert "Alguien acaba de apartar el 3" in again.text
    assert db.taken_numbers(db.get_raffle(slug)["id"]) == {3, 7}  # 4 was not taken on its own
    assert client.post(f"/r/{slug}/buy", data={"n": "99"}).status_code == 400

    page = client.get(f"/r/{slug}")
    assert "<strong>3, 7</strong>" in page.text and "Falta pagar" in page.text
    assert 'class="t mine"' in page.text
    assert 'value="3"' not in page.text and 'value="4"' in page.text

    buyer = signed_in(client, "buyer", "Luis")
    db.upsert_user(buyer["id"], buyer["name"])
    page = client.get(f"/r/{slug}")
    assert page.text.count('class="t reserved"') == 2  # held, not paid yet
    assert client.get(f"/o/{code}").status_code == 404  # someone else's order
    assert client.post(f"/r/{slug}/draw").status_code == 403

    signed_in(client, "owner", "Ana María")
    # Nothing paid yet: no winner can come out of held numbers, and the organizer is told why.
    confirm = client.get(f"/r/{slug}/draw")
    assert "Hay 2 boletos apartados sin pagar" in confirm.text
    assert 'action="/r/' not in confirm.text  # no draw button with nothing paid
    nothing = client.post(f"/r/{slug}/draw")
    assert nothing.status_code == 409 and "Todavía no hay boletos pagados" in nothing.text
    assert db.get_raffle(slug)["winning_ticket"] is None
    assert client.post(f"/o/{code}/paid").status_code == 303
    signed_in(client, "buyer", "Luis")
    assert client.get(f"/r/{slug}").text.count('class="t sold"') == 2

    signed_in(client, "owner", "Ana María")
    assert "Sí, sortear entre 2 boletos" in client.get(f"/r/{slug}/draw").text
    assert client.post(f"/r/{slug}/draw").status_code == 303
    results = client.get(f"/r/{slug}/results")
    winning = db.get_raffle(slug)["winning_ticket"]
    assert winning in (3, 7)
    assert f'class="ball">{winning}<' in results.text
    assert "Ana M." in results.text
    assert "ana@example.com" not in results.text
    assert "entre 2 boletos pagados" in results.text
    assert client.get(f"/r/{slug}/draw").headers["location"] == f"/r/{slug}/results"
    assert 'type="checkbox"' not in client.get(f"/r/{slug}").text


def test_raffle_is_limited_to_100_tickets(client, settings):
    from rifapp_web.db import Database
    Database(settings.database_path).upsert_user(signed_in(client)["id"], "Ana")
    r = client.post("/raffles", data={"title": "Rifa", "total_tickets": "101", "ticket_price": "50"})
    assert r.status_code == 400
    assert "entre 1 y 100" in r.text
    assert 'value="Rifa"' in r.text  # what they typed is kept
    slug = make_raffle(client, total_tickets="100")
    assert client.get(f"/r/{slug}").text.count('name="n"') == 100


def test_picture_is_resized_and_used_for_the_whatsapp_preview(client, settings):
    import io
    from pathlib import Path
    from PIL import Image

    from rifapp_web.db import Database
    photo = io.BytesIO()
    Image.new("RGB", (4000, 3000), "red").save(photo, "JPEG")
    Database(settings.database_path).upsert_user(signed_in(client)["id"], "Ana")
    slug = make_raffle(client, files={"picture": ("moto.jpg", photo.getvalue(), "image/jpeg")})
    page = client.get(f"/r/{slug}").text

    og = page.split('property="og:image" content="')[1].split('"')[0]
    assert og.startswith("http://testserver/media/") and og.endswith("-og.jpg")
    preview = Path(settings.media_dir) / og.rsplit("/", 1)[1]
    assert Image.open(preview).size == (1200, 630)
    assert preview.stat().st_size < 300_000
    img = page.split('<img src="')[1].split('"')[0]
    assert client.get(img).status_code == 200
    assert max(Image.open(Path(settings.media_dir) / img.rsplit("/", 1)[1]).size) == 1200

    bad = client.post("/raffles", data={"title": "x", "total_tickets": "5", "ticket_price": "5"},
                      files={"picture": ("x.jpg", b"not an image", "image/jpeg")})
    assert bad.status_code == 400
    assert "No pudimos leer la imagen" in bad.text


@pytest.mark.parametrize("text,cents", [
    ("50", 5000), ("$50", 5000), ("1,500", 150000), ("25.50", 2550), (" 20 MXN ", 2000),
    ("abc", None), ("-5", None), ("1.234", None), ("", None), ("nan", None),
])
def test_parse_mxn(text, cents):
    assert parse_mxn(text) == cents


def test_mxn():
    assert mxn(5000) == "$50"
    assert mxn(2550) == "$25.50"
    assert mxn(150000) == "$1,500"


def test_public_name_hides_contact_details():
    row = lambda name, phone=None, email=None: {"name": name, "phone_number": phone, "email": email}
    assert public_name(row("Ana María")) == "Ana M."
    assert public_name(row("+573001234567", phone="+573001234567")) == "+57 ••• ••• 4567"
    assert public_name(row("ana@gmail.com", email="ana@gmail.com")) == "a•••@gmail.com"
    assert public_name(None) == "—"


def test_picture_is_optional_and_form_keeps_values_on_error(client, settings):
    import io
    from PIL import Image

    from rifapp_web.db import Database
    Database(settings.database_path).upsert_user(signed_in(client)["id"], "Ana")

    # No picture: the raffle is created and shows the default image, also for WhatsApp.
    slug = make_raffle(client)
    page = client.get(f"/r/{slug}").text
    assert 'src="/static/default-raffle.jpg"' in page
    assert 'property="og:image" content="http://testserver/static/default-raffle.jpg"' in page
    assert client.get("/static/default-raffle.jpg").status_code == 200

    # A mistake keeps everything typed, and the uploaded picture, so nothing has to be entered again.
    photo = io.BytesIO()
    Image.new("RGB", (800, 600), "blue").save(photo, "JPEG")
    bad = client.post("/raffles", data={"title": "Moto", "description": "Una moto nueva", "prize": "Moto",
                                        "total_tickets": "abc", "ticket_price": "50"},
                      files={"picture": ("moto.jpg", photo.getvalue(), "image/jpeg")})
    assert bad.status_code == 400
    assert "El número de boletos" in bad.text
    assert 'value="Moto"' in bad.text and "Una moto nueva" in bad.text and 'value="50"' in bad.text
    saved = bad.text.split('name="picture_saved" value="')[1].split('"')[0]

    ok = client.post("/raffles", data={"title": "Moto", "total_tickets": "10", "ticket_price": "50",
                                       "picture_saved": saved, **PAYMENT_FIELDS}, follow_redirects=False)
    assert ok.status_code == 303
    assert f'src="/media/{saved}"' in client.get(ok.headers["location"]).text

    # A forged picture name is ignored.
    forged = client.post("/raffles", data={"title": "X", "total_tickets": "5", "ticket_price": "5",
                                           "picture_saved": "../rifapp.db", **PAYMENT_FIELDS}, follow_redirects=False)
    assert forged.status_code == 303
    assert "default-raffle.jpg" in client.get(forged.headers["location"]).text


def test_a_raffle_needs_a_way_to_get_paid(client, settings):
    from rifapp_web.db import Database
    Database(settings.database_path).upsert_user(signed_in(client)["id"], "Ana")
    base = {"title": "Rifa", "total_tickets": "10", "ticket_price": "50", "draw_at": "2099-12-14T20:00"}
    # No Mercado Pago here, so SPEI is the only way to pay: the CLABE is required.
    no_clabe = client.post("/raffles", data={**base, "organizer_whatsapp": "5512345678"})
    assert no_clabe.status_code == 400 and "Pon tu CLABE" in no_clabe.text
    no_whatsapp = client.post("/raffles", data={**base, "spei_clabe": VALID_CLABE, "spei_holder": "Ana"})
    assert no_whatsapp.status_code == 400 and "Pon tu WhatsApp" in no_whatsapp.text
    assert client.post("/raffles", data={**base, **PAYMENT_FIELDS}).status_code == 303


def test_only_approved_organizers_create_raffles(client, settings):
    from rifapp_web.db import Database
    db = Database(settings.database_path)
    luis = signed_in(client, "luis", "Luis", "luis@example.com")
    db.upsert_user(luis["id"], luis["name"], luis["email"])

    assert client.get("/raffles/new").headers["location"] == "/organizer"
    data = {"title": "Rifa", "total_tickets": "10", "ticket_price": "50", **PAYMENT_FIELDS}
    assert client.post("/raffles", data=data).headers["location"] == "/organizer"
    assert "Pedir acceso para organizar" in client.get("/organizer").text
    assert client.post("/organizer/request").status_code == 303
    assert "Recibimos tu solicitud" in client.get("/organizer").text
    assert "en revisión" in client.get("/").text
    assert client.get("/admin").status_code == 404  # not an admin

    signed_in(client)  # ana@example.com, an admin
    admin = client.get("/admin")
    assert "Luis" in admin.text and "Pidió acceso" in admin.text
    assert client.post("/admin/organizers/luis", data={"action": "approve"}).status_code == 303
    assert "Aprobado" in client.get("/admin").text

    signed_in(client, "luis", "Luis", "luis@example.com")
    r = client.post("/raffles", data=data)
    assert r.status_code == 303 and r.headers["location"].endswith("?lista=1")
    ready = client.get(r.headers["location"]).text
    assert "¡Tu rifa está lista!" in ready and "Compartir por WhatsApp" in ready

    signed_in(client)
    client.post("/admin/organizers/luis", data={"action": "remove"})
    signed_in(client, "luis", "Luis", "luis@example.com")
    assert client.post("/raffles", data=data).headers["location"] == "/organizer"
    assert "no puede crear rifas" in client.get("/organizer").text


def test_people_who_already_had_raffles_stay_organizers(settings):
    from rifapp_web.db import Database
    db = Database(settings.database_path)
    db.upsert_user("old", "Old")
    db.create_raffle("old", "Rifa", "", "", 5000, 10)
    assert db.get_user("old")["organizer_status"] is None
    Database(settings.database_path)  # next start
    assert db.get_user("old")["organizer_status"] == "approved"


def test_draw_date_is_required_and_shown(client, settings):
    from rifapp_web.db import Database
    db = Database(settings.database_path)
    db.upsert_user(signed_in(client)["id"], "Ana", "ana@example.com")
    base = {"title": "Rifa", "total_tickets": "10", "ticket_price": "50", **PAYMENT_FIELDS}
    missing = client.post("/raffles", data={**base, "draw_at": ""})
    assert missing.status_code == 400 and "Elige la fecha y hora del sorteo" in missing.text
    past = client.post("/raffles", data={**base, "draw_at": "2020-01-01T20:00"})
    assert past.status_code == 400 and "ya pasó" in past.text

    slug = make_raffle(client)
    raffle = db.get_raffle(slug)
    assert raffle["draw_at"] == "2099-12-15T02:00:00+00:00"  # 8 p.m. in Mexico City
    page = client.get(f"/r/{slug}").text
    assert "lunes 14 de diciembre, 8:00 p.m." in page  # shown on the page and in the WhatsApp preview
    assert page.count("Sorteo el lunes 14 de diciembre") == 2

    admin = client.get(f"/r/{slug}/admin").text
    assert 'value="2099-12-14T20:00"' in admin
    assert client.post(f"/r/{slug}/admin/draw-date", data={"draw_at": "2099-12-20T18:30"}).status_code == 303
    assert "6:30 p.m." in client.get(f"/r/{slug}").text
    assert "Si sorteas antes" in client.get(f"/r/{slug}/draw").text


def test_my_tickets_and_results_page(client, settings):
    from rifapp_web.db import Database
    db = Database(settings.database_path)
    db.upsert_user("owner", "Ana María", "ana@example.com")
    slug = db.create_raffle("owner", "Rifa de la moto", "", "Moto", 5000, 10, draw_at="2099-12-15T02:00:00+00:00")
    buyer = signed_in(client, "buyer", "Luis Pérez", "luis@example.com")
    db.upsert_user(buyer["id"], buyer["name"], buyer["email"])
    code = client.post(f"/r/{slug}/buy", data={"n": "5"}).headers["location"].rsplit("/", 1)[1]

    home = client.get("/").text
    assert "Mis boletos" in home and "Rifa de la moto" in home and f'href="/o/{code}"' in home
    assert "Falta pagar" in home and "Sorteo el lunes 14 de diciembre" in home

    pending = client.get(f"/r/{slug}/results").text
    assert "todavía no se ha sorteado" in pending and "lunes 14 de diciembre" in pending

    signed_in(client, "owner", "Ana María")
    client.post(f"/o/{code}/paid")
    client.post(f"/r/{slug}/draw")

    signed_in(client, "buyer", "Luis Pérez", "luis@example.com")
    results = client.get(f"/r/{slug}/results").text
    assert "¡Ganaste!" in results and 'class="ball">5<' in results
    assert 'property="og:title" content="Resultado: Rifa de la moto"' in results
    assert "Boleto ganador: 5. Ganador: Luis P." in results
    assert "wa.me/?text=" in results
    assert f'href="/r/{slug}/results"' in client.get("/").text

    signed_in(client, "other", "Otro")
    assert "¡Ganaste!" not in client.get(f"/r/{slug}/results").text


def test_home_page_for_newcomers(client):
    page = client.get("/").text
    assert "Quiero organizar una rifa" in page and 'href="/login?next=/organizer"' in page
    assert "Compártela por WhatsApp" in page and "Si compras un boleto" in page and "apartados 48 horas" in page
    assert "Transferencia SPEI" in page and "OXXO" not in page  # card only on admin raffles by default


def test_home_empty_states(client):
    signed_in(client, "admin", "Ana María", "ana@example.com")
    page = client.get("/").text
    assert "Hola, Ana" in page and "Crea tu primera rifa" in page and 'href="/raffles/new"' in page
    assert "Todavía no tienes boletos" in page

    signed_in(client, "newbie", "Luis Pérez", "luis@example.com")
    page = client.get("/").text
    assert "Hola, Luis" in page and "Crea tu primera rifa" not in page
    assert "Todavía no tienes boletos" in page and 'href="/organizer"' in page
