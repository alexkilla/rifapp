"""Rifapp web: create raffles, share them on WhatsApp, buy tickets, see the winner."""

from __future__ import annotations

from pathlib import Path
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import quote, urlencode

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from .auth import build_router, current_user, login_redirect
from .config import Settings, load_settings
from .db import MAX_TICKETS, Database
from .media import InvalidImage, preview_name, save_raffle_picture

TEMPLATES = Jinja2Templates(directory=Path(__file__).parent / "templates")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    db = Database(settings.database_path)
    app = FastAPI(title="Rifapp")
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret,
        session_cookie="rifapp_session",
        max_age=30 * 24 * 3600,
        same_site="lax",
        https_only=settings.secure_cookies,
    )
    app.include_router(build_router(
        settings, on_login=lambda u: db.upsert_user(u["id"], u["name"], u.get("email"), u.get("phone_number"))))

    Path(settings.media_dir).mkdir(parents=True, exist_ok=True)
    app.mount("/media", StaticFiles(directory=settings.media_dir), name="media")

    def render(request: Request, name: str, status_code: int = 200, **context):
        return TEMPLATES.TemplateResponse(
            request, name, {"user": current_user(request), "app_url": settings.app_url, **context},
            status_code=status_code)

    def raffle_or_404(slug: str):
        raffle = db.get_raffle(slug)
        if raffle is None:
            raise HTTPException(status_code=404, detail="Raffle not found")
        return raffle

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        user = current_user(request)
        raffles = db.raffles_owned_by(user["id"]) if user else []
        return render(request, "home.html", raffles=raffles)

    @app.get("/raffles/new", response_class=HTMLResponse)
    def new_raffle(request: Request):
        if not current_user(request):
            return login_redirect(request)
        return render(request, "new_raffle.html", max_tickets=MAX_TICKETS, form={})

    @app.post("/raffles")
    async def create_raffle(request: Request, title: str = Form(...), total_tickets: int = Form(...),
                            ticket_price: str = Form(...), description: str = Form(""),
                            prize: str = Form(""), picture: UploadFile | None = File(None)):
        user = current_user(request)
        if not user:
            return login_redirect(request, "/raffles/new")
        form = {"title": title, "total_tickets": total_tickets, "ticket_price": ticket_price,
                "description": description, "prize": prize}

        def form_error(message: str):
            return render(request, "new_raffle.html", max_tickets=MAX_TICKETS, form=form, error=message,
                          status_code=400)

        if not title.strip():
            return form_error("Ponle un nombre a la rifa.")
        if not 1 <= total_tickets <= MAX_TICKETS:
            return form_error(f"El número de boletos debe ser entre 1 y {MAX_TICKETS}.")
        price_cents = parse_mxn(ticket_price)
        if price_cents is None:
            return form_error("Escribe el precio del boleto en pesos, por ejemplo 50.")
        image = None
        if picture is not None and picture.filename:
            try:
                image = save_raffle_picture(await picture.read(), settings.media_dir)
            except InvalidImage as e:
                return form_error(str(e))
        slug = db.create_raffle(user["id"], title.strip(), description.strip(), prize.strip(),
                                price_cents, total_tickets, image)
        return RedirectResponse(f"/r/{slug}", status_code=303)

    def ticket_grid(raffle, user, selected: set[int] = frozenset()):
        """One entry per ticket number: (number, "available" | "sold" | "mine", selected)."""
        owners = db.ticket_owners(raffle["id"])
        grid = []
        for n in range(1, raffle["total_tickets"] + 1):
            owner = owners.get(n)
            state = "available" if owner is None else "mine" if user and owner == user["id"] else "sold"
            grid.append((n, state, state == "available" and n in selected))
        return grid

    @app.get("/r/{slug}", response_class=HTMLResponse)
    def raffle_page(request: Request, slug: str, n: list[int] = Query(default=[]),
                    apartados: list[int] = Query(default=[])):
        """The page a WhatsApp link points to. Public, so the link preview and page work signed out."""
        raffle = raffle_or_404(slug)
        user = current_user(request)
        share_url = f"{settings.app_url}/r/{slug}"
        available = raffle["total_tickets"] - raffle["sold"]
        share_text = f"🎟️ {raffle['title']}\nBoleto: {mxn(raffle['ticket_price_cents'])} MXN. Elige tu número aquí 👉 {share_url}"
        grid = ticket_grid(raffle, user, set(n))
        return render(
            request, "raffle.html", raffle=raffle, share_url=share_url, available=available,
            whatsapp_url="https://wa.me/?text=" + quote(share_text), grid=grid,
            my_tickets=[num for num, state, _ in grid if state == "mine"],
            just_bought=sorted(apartados),
            is_owner=bool(user and user["id"] == raffle["owner_id"]),
            og_description=preview_description(raffle, available),
            og_image=f"{settings.app_url}/media/{preview_name(raffle['image'])}" if raffle["image"] else None,
        )

    def picked_numbers(raffle, numbers: list[int]) -> list[int]:
        return sorted({x for x in numbers if 1 <= x <= raffle["total_tickets"]})

    def checkout(request: Request, raffle, numbers: list[int], error: str | None = None, status_code=200):
        owners = db.ticket_owners(raffle["id"])
        free = [x for x in numbers if x not in owners]
        return render(request, "buy.html", raffle=raffle, numbers=free,
                      taken=[x for x in numbers if x in owners],
                      total_cents=len(free) * raffle["ticket_price_cents"], error=error,
                      status_code=status_code)

    @app.get("/r/{slug}/buy", response_class=HTMLResponse)
    def buy_page(request: Request, slug: str, n: list[int] = Query(default=[])):
        raffle = raffle_or_404(slug)
        numbers = picked_numbers(raffle, n)
        if not numbers or raffle["winning_ticket"] is not None:
            return RedirectResponse(f"/r/{slug}", status_code=303)
        if not current_user(request):
            # After login Keycloak sends the user straight back here, numbers included.
            return login_redirect(request)
        return checkout(request, raffle, numbers)

    @app.post("/r/{slug}/buy")
    def buy(request: Request, slug: str, n: list[int] = Form(default=[])):
        raffle = raffle_or_404(slug)
        user = current_user(request)
        numbers = picked_numbers(raffle, n)
        if not user:
            return login_redirect(request, f"/r/{slug}/buy?" + urlencode([("n", x) for x in numbers]))
        if raffle["winning_ticket"] is not None:
            raise HTTPException(status_code=409, detail="This raffle has already been drawn")
        if not numbers or len(numbers) != len(set(n)):
            raise HTTPException(status_code=400, detail="No such ticket number")
        taken = db.buy_tickets(raffle["id"], numbers, user["id"])
        if taken:
            listed = ", ".join(str(x) for x in taken)
            message = (f"Alguien acaba de apartar el {listed}. " if len(taken) == 1
                       else f"Alguien acaba de apartar los números {listed}. ")
            return checkout(request, raffle, numbers, error=message + "Revisa tu selección.", status_code=409)
        return RedirectResponse(f"/r/{slug}?" + urlencode([("apartados", x) for x in numbers]), status_code=303)

    @app.post("/r/{slug}/draw")
    def draw(request: Request, slug: str):
        raffle = raffle_or_404(slug)
        user = current_user(request)
        if not user:
            return login_redirect(request, f"/r/{slug}")
        if user["id"] != raffle["owner_id"]:
            raise HTTPException(status_code=403, detail="Only the organizer can draw the winner")
        db.draw(raffle["id"])
        return RedirectResponse(f"/r/{slug}/results", status_code=303)

    @app.get("/r/{slug}/results", response_class=HTMLResponse)
    def results(request: Request, slug: str):
        raffle = raffle_or_404(slug)
        winner = None
        if raffle["winning_ticket"] is not None:
            winner = db.winner_of(raffle["id"], raffle["winning_ticket"])
        return render(request, "results.html", raffle=raffle, winner=winner)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    return app


def parse_mxn(value: str) -> int | None:
    """"50", "$50", "1,500", "25.50" -> centavos. None when it isn't a price."""
    cleaned = re.sub(r"[\s$,]|mxn", "", value.strip().lower())
    try:
        amount = Decimal(cleaned)
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount < 0 or amount > 1_000_000 or amount != round(amount, 2):
        return None
    return int(amount * 100)


def mxn(cents: int) -> str:
    """1500 -> "$15", 2550 -> "$25.50", 150000 -> "$1,500"."""
    pesos, centavos = divmod(cents or 0, 100)
    return f"${pesos:,}" + (f".{centavos:02d}" if centavos else "")


def preview_description(raffle, available: int) -> str:
    """The line under the title in a WhatsApp link preview."""
    if raffle["winning_ticket"] is not None:
        status = "Rifa sorteada. Mira quién ganó."
    elif available == 0:
        status = "Boletos agotados."
    else:
        status = f"Quedan {available} de {raffle['total_tickets']} boletos."
    detail = raffle["prize"] or raffle["description"]
    text = f"Boleto {mxn(raffle['ticket_price_cents'])} MXN. {status}"
    if detail:
        text += " " + (detail if len(detail) <= 120 else detail[:119].rstrip() + "…")
    return text


def public_name(user) -> str:
    """How a winner is shown on the public results page, without leaking contact details.

    "Ana María" -> "Ana M.", "+573001234567" -> "+57 ••• ••• 4567", "ana@gmail.com" -> "a•••@gmail.com"
    """
    if not user:
        return "—"
    name = (user["name"] or "").strip()
    phone, email = user["phone_number"], user["email"]
    if name and name not in (phone, email):
        parts = name.split()
        return parts[0] if len(parts) == 1 else f"{parts[0]} {parts[1][0]}."
    if phone:
        return f"{phone[:3]} ••• ••• {phone[-4:]}"
    if email and "@" in email:
        local, domain = email.split("@", 1)
        return f"{local[:1]}•••@{domain}"
    return "—"


TEMPLATES.env.filters["public_name"] = public_name
TEMPLATES.env.filters["mxn"] = mxn
