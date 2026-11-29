# Deploying Rifapp

One small Linux server runs everything with Docker Compose: Caddy (HTTPS), the web app, Keycloak and
Postgres. Caddy gets Let's Encrypt certificates on its own once DNS points at the server.

| URL | Service |
| --- | --- |
| https://rifapp.alexkilla.dev | web app |
| https://auth.rifapp.alexkilla.dev | Keycloak (sign-in, admin console at `/admin`) |

## 1. Server

Ubuntu 24.04 with at least 4 GB RAM (Keycloak is Java). For example Hetzner CX22/CPX21 or a
DigitalOcean 4 GB droplet. Open ports 22, 80, 443.

## 2. DNS

Two `A` records pointing at the server's IPv4 address (and `AAAA` for IPv6 if you like):

```
rifapp.alexkilla.dev        A  <server ip>
auth.rifapp.alexkilla.dev   A  <server ip>
```

If DNS is on Cloudflare, set both to **DNS only** (grey cloud) so Caddy can get certificates.

## 3. Google OAuth client

Google Cloud console → APIs & Services → Credentials → OAuth client ID (Web application):

- Authorized redirect URI: `https://auth.rifapp.alexkilla.dev/realms/rifapp/broker/google/endpoint`
- OAuth consent screen: publish it (or add testers), otherwise only test users can sign in.

## 4. Mercado Pago (optional, for card and OXXO)

Follow docs/payments.md. Set the webhook URL to `https://rifapp.alexkilla.dev/webhooks/mercadopago`
(event **Pagos**) and put `MP_ACCESS_TOKEN` and `MP_WEBHOOK_SECRET` in `/opt/rifapp/.env`. Without
them buyers can only pay by SPEI. After changing `.env`, run the install command again.

## 5. Install

As root on the server:

```bash
curl -fsSL https://raw.githubusercontent.com/alexkilla/rifapp/deploy-prod/deploy/bootstrap.sh | bash
nano /opt/rifapp/.env      # fill GOOGLE_CLIENT_ID/SECRET (and MP_* if you have them)
curl -fsSL https://raw.githubusercontent.com/alexkilla/rifapp/deploy-prod/deploy/bootstrap.sh | bash
```

The script installs Docker, clones the repo to `/opt/rifapp`, generates the other secrets in `.env`,
and starts the stack. Run it again to update. The Keycloak admin password is
`KEYCLOAK_ADMIN_PASSWORD` in `/opt/rifapp/.env` (user `admin`).

## Notes

- The realm is imported only on first start, so `APP_DOMAIN` and the login settings are baked in then.
  To change them later, use the admin console.
- Data lives in Docker volumes `keycloak-db`, `web-data` (SQLite + uploaded raffle pictures in /data/media) and `caddy-data`.
  Back up `web-data` and `keycloak-db`.
- Logs: `cd /opt/rifapp && docker compose -f docker-compose.yml -f deploy/compose.prod.yml logs -f web`
