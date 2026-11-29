"""OIDC login against Keycloak, with a return-to path so shared links land where they pointed."""

from __future__ import annotations

from urllib.parse import urlencode

from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from .config import Settings

SESSION_USER = "user"
SESSION_ID_TOKEN = "id_token"
SESSION_NEXT = "next"


def safe_next(value: str | None) -> str:
    """Only allow local paths, so /login?next=... can't send people to another site."""
    if not value or not value.startswith("/") or value.startswith("//") or value.startswith("/\\"):
        return "/"
    return value


def current_user(request: Request) -> dict | None:
    return request.session.get(SESSION_USER)


def login_redirect(request: Request, next_path: str | None = None) -> RedirectResponse:
    path = next_path or request.url.path
    if next_path is None and request.url.query:
        # Keeps e.g. the ticket numbers someone picked before being asked to sign in.
        path += "?" + request.url.query
    return RedirectResponse(f"/login?{urlencode({'next': path})}", status_code=303)


def build_router(settings: Settings, on_login) -> APIRouter:
    oauth = OAuth()
    oauth.register(
        name="keycloak",
        client_id=settings.client_id,
        client_secret=settings.client_secret,
        server_metadata_url=settings.metadata_url,
        client_kwargs={"scope": "openid profile email", "code_challenge_method": "S256"},
    )
    router = APIRouter()

    @router.get("/login")
    async def login(request: Request, next: str | None = None, phone: str | None = None):
        request.session[SESSION_NEXT] = safe_next(next)
        extra = {}
        if phone:
            # Prefills the phone number on the Keycloak page.
            extra["login_hint"] = phone
        return await oauth.keycloak.authorize_redirect(request, f"{settings.app_url}/auth/callback", **extra)

    @router.get("/auth/callback")
    async def callback(request: Request):
        try:
            token = await oauth.keycloak.authorize_access_token(request)
        except OAuthError:
            # Expired or replayed login: start over and keep the destination.
            return login_redirect(request, request.session.get(SESSION_NEXT, "/"))
        claims = token.get("userinfo") or {}
        user = {
            "id": claims["sub"],
            "email": claims.get("email"),
            "phone_number": claims.get("phone_number"),
            "name": claims.get("given_name") or claims.get("name") or claims.get("phone_number")
                    or claims.get("email") or claims.get("preferred_username"),
        }
        request.session[SESSION_USER] = user
        request.session[SESSION_ID_TOKEN] = token.get("id_token")
        on_login(user)
        return RedirectResponse(safe_next(request.session.pop(SESSION_NEXT, "/")), status_code=303)

    @router.get("/logout")
    async def logout(request: Request):
        id_token = request.session.get(SESSION_ID_TOKEN)
        request.session.clear()
        params = {"post_logout_redirect_uri": f"{settings.app_url}/", "client_id": settings.client_id}
        if id_token:
            params["id_token_hint"] = id_token
        # Built from the public URL: the discovery document was fetched over the internal
        # hostname, so its end_session_endpoint may not be reachable from the browser.
        logout_url = f"{settings.issuer}/protocol/openid-connect/logout"
        return RedirectResponse(f"{logout_url}?{urlencode(params)}", status_code=303)

    return router
