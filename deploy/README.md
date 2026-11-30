# Deploying Rifapp

One small Linux server runs everything with Docker Compose: the web app, Keycloak and Postgres, plus
HTTPS in front. If the server already runs Traefik in Docker, bootstrap.sh puts the app behind it
(`compose.traefik.yml`, detecting its network, entrypoint and cert resolver); otherwise it starts its
own Caddy (`compose.caddy.yml`), which gets Let's Encrypt certificates once DNS points at the server.
The choice is saved as `PROXY` in `.env`.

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
curl -fsSL https://raw.githubusercontent.com/alexkilla/rifapp/main/deploy/bootstrap.sh | bash
nano /opt/rifapp/.env      # fill GOOGLE_CLIENT_ID/SECRET (and MP_* if you have them)
curl -fsSL https://raw.githubusercontent.com/alexkilla/rifapp/main/deploy/bootstrap.sh | bash
```

The script installs Docker, clones the repo to `/opt/rifapp`, generates the other secrets in `.env`,
and starts the stack. Run it again to update. The Keycloak admin password is
`KEYCLOAK_ADMIN_PASSWORD` in `/opt/rifapp/.env` (user `admin`).

## Staging (test copy)

A second copy of the stack for testing with several buyers, next to production on the same server and
behind the same Traefik. It has its own database, Keycloak and secrets in `/opt/rifapp-staging`, so
nothing done there touches production. Settings: `deploy/env.staging.example`.

| | Production | Staging |
| --- | --- | --- |
| App | https://rifapp.alexkilla.dev | https://staging.rifapp.alexkilla.dev |
| Sign-in | https://auth.rifapp.alexkilla.dev | https://auth.staging.rifapp.alexkilla.dev |
| Holds | 48 hours | 5 minutes (`RESERVATION_MINUTES`) |
| Login | Google | Google, phone numbers with codes in the log, and `/dev/login?as=<name>` |
| Payments | Mercado Pago, SPEI | Mercado Pago test credentials, SPEI, and a **Simular pago aprobado** button |

One-time setup:

1. DNS: `A` records for `staging.rifapp.alexkilla.dev` and `auth.staging.rifapp.alexkilla.dev` to the server.
2. Google OAuth client (the production one): add the redirect URI
   `https://auth.staging.rifapp.alexkilla.dev/realms/rifapp/broker/google/endpoint`.
3. Optional, for card and OXXO: in Mercado Pago Developers create test accounts (*Cuentas de prueba*: one
   seller, two buyers), put the seller's test access token in `MP_ACCESS_TOKEN` in
   `/opt/rifapp-staging/.env`, and set the test app's webhook to
   `https://staging.rifapp.alexkilla.dev/webhooks/mercadopago`.
4. As root: `curl -fsSL https://raw.githubusercontent.com/alexkilla/rifapp/main/deploy/bootstrap.sh | bash -s -- --staging`
   (Google credentials are copied from production's `.env`).

Using it:

- `rifapp-staging-compose down` when you finish testing (Keycloak needs about 1 GB of RAM), `rifapp-staging-compose up -d` to start again.
- `rifapp-staging-compose down -v && rifapp-staging-compose up -d` wipes all staging data for a fresh round.
- Phone login codes: `rifapp-staging-compose logs -f keycloak`. Any number works, e.g. 55 0000 0003.
- Test users without Keycloak: open `https://staging.rifapp.alexkilla.dev/dev/login?as=comprador-07`.

`DEV_LOGIN` and `FAKE_PAYMENTS` let anyone sign in as anyone and mark orders paid. The app refuses to
start with either on unless `APP_URL` is a local address or starts with `staging`, so they can't be
switched on in production by mistake.

## Notes

- The realm is imported only on first start, so `APP_DOMAIN` and the login settings are baked in then.
  To change them later, use the admin console.
- Data lives in Docker volumes `keycloak-db`, `web-data` (SQLite + uploaded raffle pictures in /data/media) and `caddy-data`.
  Back up `web-data` and `keycloak-db`.
- Logs and restarts: `rifapp-compose logs -f web`, `rifapp-compose ps`, `rifapp-compose restart` (installed by bootstrap.sh).
- Behind Traefik configured from a file instead of command-line flags, set `TRAEFIK_NETWORK`,
  `TRAEFIK_ENTRYPOINT` and `TRAEFIK_CERTRESOLVER` in `.env` yourself, then run bootstrap.sh again.

## Uptime alerts

`https://<APP_DOMAIN>/status` answers `{"ok": true}` when the app, its database and Keycloak all
work, and HTTP 503 naming what failed otherwise. (`/healthz` only says the app process is up.)

Point a free uptime monitor at it, for example [UptimeRobot](https://uptimerobot.com) or
[Better Stack](https://betterstack.com/uptime): a keyword monitor on `/status` looking for
`"ok":true` every 5 minutes, alerting by email or the monitor's phone app. Nothing on the server
needs to change.
