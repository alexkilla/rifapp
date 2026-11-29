"""Rifapp web: create raffles, share them on WhatsApp, buy tickets, see the winner."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from .auth import build_router, current_user, login_redirect
from .config import Settings, load_settings
from .db import Database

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

    def render(request: Request, name: str, **context):
        return TEMPLATES.TemplateResponse(
            request, name, {"user": current_user(request), "app_url": settings.app_url, **context})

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
        return render(request, "new_raffle.html")

    @app.post("/raffles")
    def create_raffle(request: Request, title: str = Form(...), total_tickets: int = Form(...),
                      prize: str = Form(""), ticket_price: str = Form(""), description: str = Form("")):
        user = current_user(request)
        if not user:
            return login_redirect(request, "/raffles/new")
        if not 1 <= total_tickets <= 10000:
            raise HTTPException(status_code=400, detail="Tickets must be between 1 and 10000")
        slug = db.create_raffle(user["id"], title.strip(), description.strip(), prize.strip(),
                                ticket_price.strip(), total_tickets)
        return RedirectResponse(f"/r/{slug}", status_code=303)

    @app.get("/r/{slug}", response_class=HTMLResponse)
    def raffle_page(request: Request, slug: str):
        """The page a WhatsApp link points to. Public, so the link preview and page work signed out."""
        raffle = raffle_or_404(slug)
        user = current_user(request)
        share_url = f"{settings.app_url}/r/{slug}"
        whatsapp = "https://wa.me/?text=" + quote(f"{raffle['title']} {share_url}")
        return render(
            request, "raffle.html", raffle=raffle, share_url=share_url, whatsapp_url=whatsapp,
            my_tickets=db.tickets_of(raffle["id"], user["id"]) if user else [],
            is_owner=bool(user and user["id"] == raffle["owner_id"]),
        )

    @app.get("/r/{slug}/buy", response_class=HTMLResponse)
    def buy_page(request: Request, slug: str):
        raffle = raffle_or_404(slug)
        if not current_user(request):
            # After login Keycloak sends the user straight back here.
            return login_redirect(request)
        taken = db.taken_numbers(raffle["id"])
        available = [n for n in range(1, raffle["total_tickets"] + 1) if n not in taken]
        return render(request, "buy.html", raffle=raffle, available=available)

    @app.post("/r/{slug}/buy")
    def buy(request: Request, slug: str, number: int = Form(...)):
        raffle = raffle_or_404(slug)
        user = current_user(request)
        if not user:
            return login_redirect(request, f"/r/{slug}/buy")
        if raffle["winning_ticket"] is not None:
            raise HTTPException(status_code=409, detail="This raffle has already been drawn")
        if not 1 <= number <= raffle["total_tickets"]:
            raise HTTPException(status_code=400, detail="No such ticket number")
        if not db.buy_ticket(raffle["id"], number, user["id"]):
            taken = db.taken_numbers(raffle["id"])
            available = [n for n in range(1, raffle["total_tickets"] + 1) if n not in taken]
            return render(request, "buy.html", raffle=raffle, available=available,
                          error=f"Number {number} was just taken. Pick another one.")
        return RedirectResponse(f"/r/{slug}", status_code=303)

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
