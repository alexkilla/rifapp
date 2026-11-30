"""Rifapp web: create raffles, share them on WhatsApp, buy tickets, see the winner."""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import quote, urlencode

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.sessions import SessionMiddleware

from .auth import build_router, current_user, login_redirect
from .config import Settings, load_settings
from .keycloak_events import KeycloakEventsError, fetch_event_counts
from .db import MAX_TICKETS, Database, iso, numbers_of, utcnow
from .media import DEFAULT_PICTURE, InvalidImage, is_saved_picture, preview_name, save_raffle_picture
from .staging import build_staging_router, check_staging_settings
from .payments import (MercadoPago, PaymentError, clean_clabe, clean_whatsapp, payment_covers,
                       valid_webhook_signature)

log = logging.getLogger("rifapp")
MEXICO_CITY = ZoneInfo("America/Mexico_City")

TEMPLATES = Jinja2Templates(directory=Path(__file__).parent / "templates")


def create_app(settings: Settings | None = None, mercadopago: MercadoPago | None = None,
               keycloak_events=fetch_event_counts) -> FastAPI:
    """mercadopago: a client to use instead of the real one (tests). By default one is made when
    MP_ACCESS_TOKEN is set, and Mercado Pago isn't offered when it isn't."""
    settings = settings or load_settings()
    check_staging_settings(settings)
    db = Database(settings.database_path)
    if mercadopago is None and settings.mp_access_token:
        mercadopago = MercadoPago(settings.mp_access_token)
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
        settings, on_login=lambda u: (db.upsert_user(u["id"], u["name"], u.get("email"), u.get("phone_number")),
                                      db.record_login(u["id"]))))

    Path(settings.media_dir).mkdir(parents=True, exist_ok=True)
    app.mount("/media", StaticFiles(directory=settings.media_dir), name="media")
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

    def is_admin(email: str | None) -> bool:
        return bool(email) and email.strip().lower() in settings.admin_emails

    def can_organize(user: dict | None) -> bool:
        if not user:
            return False
        if is_admin(user.get("email")):
            return True
        row = db.get_user(user["id"])
        return bool(row and row["organizer_status"] == "approved")

    def card_payments_for(owner_id: str) -> bool:
        """Whether this organizer's raffles offer card and OXXO through Mercado Pago.

        All card money lands in the one Mercado Pago account the server is set up with, so by default
        only the admins' raffles offer it (CARD_PAYMENTS_FOR=admins); everyone else's take SPEI.
        """
        if mercadopago is None:
            return False
        if settings.card_payments_for == "all":
            return True
        owner = db.get_user(owner_id)
        return bool(owner and is_admin(owner["email"]))

    def render(request: Request, name: str, status_code: int = 200, **context):
        user = current_user(request)
        return TEMPLATES.TemplateResponse(
            request, name, {"user": user, "app_url": settings.app_url,
                            "is_admin": bool(user and is_admin(user.get("email"))),
                            "staging_banner": settings.staging_banner, **context},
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
        return render(request, "home.html", raffles=raffles, can_organize=can_organize(user),
                      organizer=db.get_user(user["id"]) if user else None,
                      my_tickets=db.tickets_of_user(user["id"]) if user else [],
                      card_for_all=mercadopago is not None and settings.card_payments_for == "all",
                      hold_text=settings.hold_text)

    @app.get("/organizer", response_class=HTMLResponse)
    def organizer_page(request: Request):
        """Where someone who isn't an organizer yet asks to become one."""
        user = current_user(request)
        if not user:
            return login_redirect(request)
        if can_organize(user):
            return RedirectResponse("/raffles/new", status_code=303)
        return render(request, "organizer.html", organizer=db.get_user(user["id"]))

    @app.post("/organizer/request")
    def request_organizer(request: Request):
        user = current_user(request)
        if not user:
            return login_redirect(request, "/organizer")
        db.request_organizer(user["id"])
        return RedirectResponse("/organizer", status_code=303)

    @app.get("/raffles/new", response_class=HTMLResponse)
    def new_raffle(request: Request):
        if not current_user(request):
            return login_redirect(request)
        if not can_organize(current_user(request)):
            return RedirectResponse("/organizer", status_code=303)
        return render(request, "new_raffle.html", max_tickets=MAX_TICKETS, form={},
                      mercadopago_enabled=card_payments_for(current_user(request)["id"]))

    def form_error(request: Request, form: dict, message: str):
        return render(request, "new_raffle.html", max_tickets=MAX_TICKETS, form=form, error=message,
                      mercadopago_enabled=card_payments_for(current_user(request)["id"]), status_code=400)

    @app.post("/raffles")
    async def create_raffle(request: Request, title: str = Form(""), total_tickets: str = Form(""),
                            ticket_price: str = Form(""), description: str = Form(""),
                            prize: str = Form(""), picture: UploadFile | None = File(None),
                            picture_saved: str = Form(""),
                            spei_clabe: str = Form(""), spei_bank: str = Form(""), spei_holder: str = Form(""),
                            organizer_whatsapp: str = Form(""), draw_at: str = Form("")):
        user = current_user(request)
        if not user:
            return login_redirect(request, "/raffles/new")
        if not can_organize(user):
            return RedirectResponse("/organizer", status_code=303)
        form = {"title": title, "total_tickets": total_tickets, "ticket_price": ticket_price,
                "description": description, "prize": prize, "spei_clabe": spei_clabe, "spei_bank": spei_bank,
                "spei_holder": spei_holder, "organizer_whatsapp": organizer_whatsapp, "draw_at": draw_at}

        # The picture is optional. Save it first, so a mistake elsewhere in the form doesn't make the
        # organizer pick it again (browsers can't refill a file field): the re-shown form carries its name.
        image = picture_saved if is_saved_picture(picture_saved, settings.media_dir) else None
        if picture is not None and picture.filename:
            try:
                image = save_raffle_picture(await picture.read(), settings.media_dir)
            except InvalidImage as e:
                form["picture_saved"] = image
                return form_error(request, form, str(e))
        form["picture_saved"] = image

        if not title.strip():
            return form_error(request, form, "Ponle un nombre a la rifa.")
        try:
            tickets = int(total_tickets.strip())
        except ValueError:
            tickets = 0
        if not 1 <= tickets <= MAX_TICKETS:
            return form_error(request, form, f"El número de boletos debe ser entre 1 y {MAX_TICKETS}.")
        price_cents = parse_mxn(ticket_price)
        if price_cents is None:
            return form_error(request, form, "Escribe el precio del boleto en pesos, por ejemplo 50.")
        draw_at_utc, problem = parse_draw_at(draw_at)
        if problem:
            return form_error(request, form, problem)
        payment_info, problem = clean_payment_info(spei_clabe, spei_bank, spei_holder, organizer_whatsapp,
                                                   needs_clabe=not card_payments_for(user["id"]))
        if problem:
            return form_error(request, form, problem)
        slug = db.create_raffle(user["id"], title.strip(), description.strip(), prize.strip(),
                                price_cents, tickets, image, draw_at=draw_at_utc, **payment_info)
        return RedirectResponse(f"/r/{slug}?lista=1", status_code=303)

    def ticket_grid(raffle, user, selected: set[int] = frozenset()):
        """One entry per number: (number, "available" | "reserved" | "sold" | "mine", selected)."""
        states = db.ticket_states(raffle["id"])
        grid = []
        for n in range(1, raffle["total_tickets"] + 1):
            if n not in states:
                state = "available"
            else:
                owner, paid = states[n]
                state = "mine" if user and owner == user["id"] else "sold" if paid else "reserved"
            grid.append((n, state, state == "available" and n in selected))
        return grid

    @app.get("/r/{slug}", response_class=HTMLResponse)
    def raffle_page(request: Request, slug: str, n: list[int] = Query(default=[]), lista: bool = False):
        """The page a WhatsApp link points to. Public, so the link preview and page work signed out."""
        raffle = raffle_or_404(slug)
        user = current_user(request)
        share_url = f"{settings.app_url}/r/{slug}"
        available = raffle["total_tickets"] - raffle["sold"]
        share_text = f"🎟️ {raffle['title']}\nBoleto: {mxn(raffle['ticket_price_cents'])} MXN. Elige tu número aquí 👉 {share_url}"
        return render(
            request, "raffle.html", raffle=raffle, share_url=share_url, available=available,
            whatsapp_url="https://wa.me/?text=" + quote(share_text), grid=ticket_grid(raffle, user, set(n)),
            my_orders=db.orders_of_user(raffle["id"], user["id"]) if user else [],
            is_owner=bool(user and user["id"] == raffle["owner_id"]),
            just_created=lista,
            og_description=preview_description(raffle, available),
            og_image=(f"{settings.app_url}/media/{preview_name(raffle['image'])}" if raffle["image"]
                      else f"{settings.app_url}{DEFAULT_PICTURE}"),
        )

    def picked_numbers(raffle, numbers: list[int]) -> list[int]:
        return sorted({x for x in numbers if 1 <= x <= raffle["total_tickets"]})

    def checkout(request: Request, raffle, numbers: list[int], error: str | None = None, status_code=200):
        taken = db.taken_numbers(raffle["id"])
        free = [x for x in numbers if x not in taken]
        return render(request, "buy.html", raffle=raffle, numbers=free,
                      card_payments=card_payments_for(raffle["owner_id"]),
                      total_cents=len(free) * raffle["ticket_price_cents"], error=error,
                      hold_text=settings.hold_text, status_code=status_code)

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
        code, taken = db.reserve(raffle["id"], numbers, user["id"], len(numbers) * raffle["ticket_price_cents"],
                                 settings.hold)
        if taken:
            listed = ", ".join(str(x) for x in taken)
            message = (f"Alguien acaba de apartar el {listed}. " if len(taken) == 1
                       else f"Alguien acaba de apartar los números {listed}. ")
            return checkout(request, raffle, numbers, error=message + "Revisa tu selección.", status_code=409)
        return RedirectResponse(f"/o/{code}", status_code=303)

    # Orders and payment

    def order_for(request: Request, code: str):
        """The order and its raffle, if the signed-in user is its buyer or the raffle's organizer."""
        user = current_user(request)
        order = db.get_order(code)
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")
        raffle = db.get_raffle_by_id(order["raffle_id"])
        if user["id"] not in (order["user_id"], raffle["owner_id"]):
            raise HTTPException(status_code=404, detail="Order not found")
        return order, raffle

    def process_mp_payment(payment_id: str):
        """Looks the payment up at Mercado Pago and applies it to its order."""
        payment = mercadopago.get_payment(payment_id)
        order = db.get_order(str(payment.get("external_reference") or ""))
        if order is None:
            return None
        if payment.get("status") == "approved" and payment_covers(payment, order["code"], order["amount_cents"]):
            db.mark_paid(order["id"], "mercadopago", str(payment_id))
        elif order["status"] == "pending":
            db.set_mp_status(order["id"], str(payment_id), str(payment.get("status")))
        return order

    @app.get("/o/{code}", response_class=HTMLResponse)
    def order_page(request: Request, code: str, payment_id: str | None = None,
                   collection_id: str | None = None, error: str | None = None):
        if not current_user(request):
            return login_redirect(request, f"/o/{code}")
        order, raffle = order_for(request, code)
        # Back from Mercado Pago: check the payment now instead of waiting for the webhook.
        payment_id = payment_id or collection_id
        if mercadopago and payment_id and payment_id.isdigit() and order["status"] == "pending":
            try:
                process_mp_payment(payment_id)
                order, raffle = order_for(request, code)
            except PaymentError:
                log.exception("Could not check Mercado Pago payment %s", payment_id)
        return render_order(request, order, raffle, error=error)

    def render_order(request: Request, order, raffle, error: str | None = None, status_code: int = 200):
        user = current_user(request)
        receipt_text = (f"Hola, te mando mi comprobante de la rifa {raffle['title']}. "
                        f"Pedido {order['code']}, boletos {order['numbers'].replace(',', ', ')}, "
                        f"total {mxn(order['amount_cents'])} MXN.")
        return render(
            request, "order.html", order=order, raffle=raffle, numbers=numbers_of(order), error=error,
            is_buyer=user["id"] == order["user_id"], is_owner=user["id"] == raffle["owner_id"],
            mercadopago_enabled=card_payments_for(raffle["owner_id"]), fake_payments=settings.fake_payments,
            receipt_url=(f"https://wa.me/{raffle['organizer_whatsapp']}?text={quote(receipt_text)}"
                         if raffle["organizer_whatsapp"] else None),
            status_code=status_code,
        )

    @app.post("/o/{code}/mercadopago")
    def pay_with_mercadopago(request: Request, code: str):
        user = current_user(request)
        if not user:
            return login_redirect(request, f"/o/{code}")
        order, raffle = order_for(request, code)
        if not card_payments_for(raffle["owner_id"]) or order["status"] != "pending":
            return RedirectResponse(f"/o/{code}", status_code=303)
        expires_at = datetime.fromisoformat(order["expires_at"])
        # Leave time for Mercado Pago to report a late OXXO payment before the hold runs out.
        slip_deadline = max(expires_at - timedelta(hours=2), utcnow() + timedelta(hours=1))
        app_url = settings.app_url
        try:
            url = mercadopago.create_checkout(
                code=order["code"],
                title=f"{raffle['title']} · boletos {order['numbers'].replace(',', ', ')}",
                amount_cents=order["amount_cents"],
                return_url=f"{app_url}/o/{order['code']}",
                # Mercado Pago only calls public https URLs.
                notification_url=f"{app_url}/webhooks/mercadopago" if app_url.startswith("https://") else None,
                expires_at=slip_deadline.astimezone(MEXICO_CITY),
                payer_email=user.get("email"),
            )
        except PaymentError:
            log.exception("Mercado Pago checkout failed for order %s", code)
            return render_order(request, order, raffle, status_code=502,
                                error="No pudimos conectar con Mercado Pago. Intenta de nuevo en un momento.")
        return RedirectResponse(url, status_code=303)

    @app.post("/webhooks/mercadopago")
    async def mercadopago_webhook(request: Request):
        if mercadopago is None:
            raise HTTPException(status_code=404)
        params = request.query_params
        try:
            body = await request.json()
        except ValueError:
            body = {}
        kind = params.get("type") or params.get("topic") or body.get("type") or body.get("topic")
        data_id = (params.get("data.id") or (body.get("data") or {}).get("id")
                   or (params.get("id") if params.get("topic") == "payment" else None))
        if settings.mp_webhook_secret and not valid_webhook_signature(
                settings.mp_webhook_secret, request.headers.get("x-signature"),
                request.headers.get("x-request-id"), params.get("data.id")):
            raise HTTPException(status_code=401, detail="Bad signature")
        if kind == "payment" and data_id and str(data_id).isdigit():
            try:
                process_mp_payment(str(data_id))
            except PaymentError:
                # A non-2xx answer makes Mercado Pago retry later.
                log.exception("Could not check Mercado Pago payment %s", data_id)
                raise HTTPException(status_code=502)
        return {"ok": True}

    @app.post("/o/{code}/paid")
    def mark_order_paid(request: Request, code: str):
        """The organizer confirms a SPEI transfer (or cash)."""
        if not current_user(request):
            return login_redirect(request, f"/o/{code}")
        order, raffle = order_for(request, code)
        if current_user(request)["id"] != raffle["owner_id"]:
            raise HTTPException(status_code=403, detail="Only the organizer can confirm payments")
        db.mark_paid(order["id"], "spei")
        return RedirectResponse(f"/r/{raffle['slug']}/admin", status_code=303)

    @app.post("/o/{code}/cancel")
    def cancel_order(request: Request, code: str):
        """Releases an unpaid order's numbers. The buyer or the organizer can do it."""
        if not current_user(request):
            return login_redirect(request, f"/o/{code}")
        order, raffle = order_for(request, code)
        db.cancel_order(order["id"])
        if current_user(request)["id"] == raffle["owner_id"] and current_user(request)["id"] != order["user_id"]:
            return RedirectResponse(f"/r/{raffle['slug']}/admin", status_code=303)
        return RedirectResponse(f"/r/{raffle['slug']}?" + urlencode([("n", x) for x in numbers_of(order)]),
                                status_code=303)

    # Organizer

    def owned_raffle(request: Request, slug: str):
        raffle = raffle_or_404(slug)
        if current_user(request)["id"] != raffle["owner_id"]:
            raise HTTPException(status_code=403, detail="Only the organizer can see this page")
        return raffle

    def render_admin(request: Request, raffle, error: str | None = None, saved: bool = False, form=None,
                     status_code: int = 200):
        orders = db.orders_of_raffle(raffle["id"])
        return render(request, "admin.html", raffle=raffle, orders=orders, error=error, saved=saved,
                      form=form or raffle, mercadopago_enabled=card_payments_for(raffle["owner_id"]),
                      paid_total=sum(o["amount_cents"] for o in orders if o["status"] == "paid"),
                      status_code=status_code)

    @app.get("/r/{slug}/admin", response_class=HTMLResponse)
    def admin(request: Request, slug: str, saved: bool = False):
        if not current_user(request):
            return login_redirect(request)
        return render_admin(request, owned_raffle(request, slug), saved=saved)

    @app.post("/r/{slug}/admin/payment-info")
    def save_payment_info(request: Request, slug: str, spei_clabe: str = Form(""), spei_bank: str = Form(""),
                          spei_holder: str = Form(""), organizer_whatsapp: str = Form("")):
        if not current_user(request):
            return login_redirect(request, f"/r/{slug}/admin")
        raffle = owned_raffle(request, slug)
        form = {"spei_clabe": spei_clabe, "spei_bank": spei_bank, "spei_holder": spei_holder,
                "organizer_whatsapp": organizer_whatsapp}
        info, problem = clean_payment_info(**form, needs_clabe=not card_payments_for(raffle["owner_id"]))
        if problem:
            return render_admin(request, raffle, error=problem, form=form, status_code=400)
        db.update_payment_info(raffle["id"], **info)
        return RedirectResponse(f"/r/{slug}/admin?saved=1", status_code=303)

    def render_draw(request: Request, raffle, error: str | None = None, status_code: int = 200):
        open_orders = [o for o in db.orders_of_raffle(raffle["id"]) if o["status"] == "pending"]
        early = bool(raffle["draw_at"]) and datetime.fromisoformat(raffle["draw_at"]) > utcnow()
        return render(request, "draw.html", raffle=raffle, error=error, open_orders=open_orders, early=early,
                      open_tickets=sum(len(numbers_of(o)) for o in open_orders), status_code=status_code)

    @app.get("/r/{slug}/draw", response_class=HTMLResponse)
    def draw_page(request: Request, slug: str):
        """Asks the organizer to confirm, showing what takes part and what is still on hold."""
        if not current_user(request):
            return login_redirect(request)
        raffle = owned_raffle(request, slug)
        if raffle["winning_ticket"] is not None:
            return RedirectResponse(f"/r/{slug}/results", status_code=303)
        return render_draw(request, raffle)

    @app.post("/r/{slug}/admin/draw-date")
    def save_draw_date(request: Request, slug: str, draw_at: str = Form("")):
        if not current_user(request):
            return login_redirect(request, f"/r/{slug}/admin")
        raffle = owned_raffle(request, slug)
        value, problem = parse_draw_at(draw_at)
        if problem:
            return render_admin(request, raffle, error=problem, status_code=400)
        db.update_draw_at(raffle["id"], value)
        return RedirectResponse(f"/r/{slug}/admin?saved=1", status_code=303)

    @app.post("/r/{slug}/draw")
    def draw(request: Request, slug: str):
        raffle = raffle_or_404(slug)
        user = current_user(request)
        if not user:
            return login_redirect(request, f"/r/{slug}/draw")
        if user["id"] != raffle["owner_id"]:
            raise HTTPException(status_code=403, detail="Only the organizer can draw the winner")
        if raffle["winning_ticket"] is None and db.draw(raffle["id"]) is None:
            return render_draw(request, raffle, status_code=409,
                               error="Todavía no hay boletos pagados, así que no se puede sortear. "
                                     "Marca como pagados los pedidos que ya te pagaron.")
        return RedirectResponse(f"/r/{slug}/results", status_code=303)

    @app.get("/r/{slug}/results", response_class=HTMLResponse)
    def results(request: Request, slug: str):
        raffle = raffle_or_404(slug)
        winner = None
        if raffle["winning_ticket"] is not None:
            winner = db.winner_of(raffle["id"], raffle["winning_ticket"])
        user = current_user(request)
        results_url = f"{settings.app_url}/r/{slug}/results"
        if winner:
            summary = f"Boleto ganador: {raffle['winning_ticket']}. Ganador: {public_name(winner)}."
            share_text = f"🏆 {raffle['title']}\n{summary}\nMíralo aquí 👉 {results_url}"
        else:
            summary = "Todavía no se sortea." + (f" Sorteo el {local_time(raffle['draw_at'])}." if raffle["draw_at"] else "")
            share_text = f"🎟️ {raffle['title']}\n{summary}\n{results_url}"
        return render(request, "results.html", raffle=raffle, winner=winner,
                      i_won=bool(user and winner and winner["id"] == user["id"]),
                      og_description=summary, results_url=results_url,
                      whatsapp_url="https://wa.me/?text=" + quote(share_text),
                      og_image=(f"{settings.app_url}/media/{preview_name(raffle['image'])}" if raffle["image"]
                                else f"{settings.app_url}{DEFAULT_PICTURE}"))

    # Site admin

    def require_admin(request: Request):
        user = current_user(request)
        if not user or not is_admin(user.get("email")):
            raise HTTPException(status_code=404)
        return user

    @app.get("/admin", response_class=HTMLResponse)
    def site_admin(request: Request):
        if not current_user(request):
            return login_redirect(request)
        require_admin(request)
        events_problem = None
        if settings.keycloak_stats_client_id:
            try:
                db.save_auth_event_counts(keycloak_events(settings))
            except KeycloakEventsError:
                log.exception("Could not read Keycloak events")
                events_problem = "No se pudieron leer los inicios de sesión fallidos de Keycloak."
        now = utcnow()
        stats = db.site_stats(now - timedelta(days=30))
        today = (now - timedelta(hours=6)).date()
        days = [(today - timedelta(days=i)).isoformat() for i in range(14)]
        def total(name, n_days):
            keep = {(today - timedelta(days=i)).isoformat() for i in range(n_days)}
            return sum(v.get(name, 0) for d, v in stats["by_day"].items() if d in keep)
        return render(request, "site_admin.html", organizers=db.organizers(), stats=stats, days=days,
                      total=total, events_on=bool(settings.keycloak_stats_client_id), events_problem=events_problem)

    @app.get("/status")
    def status():
        """For an uptime monitor: checks the database and Keycloak, not just that the app answers."""
        problems = []
        try:
            with db.connect() as conn:
                conn.execute("SELECT 1")
        except Exception:
            log.exception("Status: database check failed")
            problems.append("database")
        try:
            httpx.get(settings.metadata_url, timeout=3).raise_for_status()
        except httpx.HTTPError:
            log.exception("Status: Keycloak check failed")
            problems.append("keycloak")
        if problems:
            return JSONResponse({"ok": False, "failing": problems}, status_code=503)
        return {"ok": True}

    @app.post("/admin/organizers/{user_id}")
    def set_organizer(request: Request, user_id: str, action: str = Form("")):
        require_admin(request)
        if action not in ("approve", "remove") or db.get_user(user_id) is None:
            raise HTTPException(status_code=400)
        db.set_organizer_status(user_id, "approved" if action == "approve" else "removed")
        return RedirectResponse("/admin", status_code=303)

    if settings.dev_login or settings.fake_payments:
        app.include_router(build_staging_router(settings, db))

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
        if raffle["draw_at"]:
            status += f" Sorteo el {local_time(raffle['draw_at'])}."
    detail = raffle["prize"] or raffle["description"]
    text = f"Boleto {mxn(raffle['ticket_price_cents'])} MXN. {status}"
    if detail:
        text += " " + (detail if len(detail) <= 120 else detail[:119].rstrip() + "…")
    return text


def clean_payment_info(spei_clabe: str, spei_bank: str, spei_holder: str,
                       organizer_whatsapp: str, needs_clabe: bool = True) -> tuple[dict, str | None]:
    """Validated organizer payment details, or an error message for the form.

    needs_clabe: the raffle has no other way to get paid (no card or OXXO), so SPEI is required.
    """
    clabe = clean_clabe(spei_clabe)
    if clabe is None:
        return {}, "La CLABE debe tener 18 dígitos. Revisa que esté bien copiada."
    if needs_clabe and not clabe:
        return {}, "Pon tu CLABE para que te puedan pagar por transferencia SPEI."
    whatsapp = clean_whatsapp(organizer_whatsapp)
    if whatsapp is None:
        return {}, "Escribe el WhatsApp a 10 dígitos, por ejemplo 55 1234 5678."
    if not whatsapp:
        return {}, "Pon tu WhatsApp para que los compradores te manden su comprobante."
    if clabe and not spei_holder.strip():
        return {}, "Escribe el nombre del titular de la cuenta para la transferencia."
    return {"spei_clabe": clabe, "spei_bank": spei_bank.strip()[:60], "spei_holder": spei_holder.strip()[:120],
            "organizer_whatsapp": whatsapp}, None


def parse_draw_at(value: str) -> tuple[str | None, str | None]:
    """A datetime-local value ("2026-12-14T20:00", Mexico City time) -> (UTC ISO, None), or (None, error)."""
    if not value.strip():
        return None, "Elige la fecha y hora del sorteo."
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        return None, "Elige la fecha y hora del sorteo."
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=MEXICO_CITY)
    if moment <= utcnow():
        return None, "La fecha del sorteo ya pasó. Elige una fecha futura."
    return iso(moment), None


def local_input(value: str | None) -> str:
    """UTC ISO -> "2026-12-14T20:00" in Mexico City time, for a datetime-local field."""
    if not value:
        return ""
    return datetime.fromisoformat(value).astimezone(MEXICO_CITY).strftime("%Y-%m-%dT%H:%M")


SPANISH_DAYS = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
SPANISH_MONTHS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre",
                  "octubre", "noviembre", "diciembre"]


def local_time(value: str) -> str:
    """UTC ISO time -> "sábado 30 de noviembre, 8:15 p.m." in Mexico City time."""
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:  # SQLite CURRENT_TIMESTAMP, which is UTC
        moment = moment.replace(tzinfo=timezone.utc)
    moment = moment.astimezone(MEXICO_CITY)
    hour = moment.hour % 12 or 12
    suffix = "a.m." if moment.hour < 12 else "p.m."
    return (f"{SPANISH_DAYS[moment.weekday()]} {moment.day} de {SPANISH_MONTHS[moment.month - 1]}, "
            f"{hour}:{moment.minute:02d} {suffix}")


def group_clabe(clabe: str) -> str:
    """"012180015555555555" -> "012 180 01555555555 5", the way banks print it."""
    return f"{clabe[:3]} {clabe[3:6]} {clabe[6:17]} {clabe[17:]}" if len(clabe) == 18 else clabe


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
TEMPLATES.env.filters["local_time"] = local_time
TEMPLATES.env.filters["clabe"] = group_clabe
TEMPLATES.env.filters["local_input"] = local_input
