# rifapp

Raffle app: create raffles, share them on WhatsApp, buy tickets, see the winner.

- `web/`: the web app (FastAPI). Raffle pages, ticket buying, results.
- `keycloak/`: Keycloak setup for login (Google, plus a phone-number login that is built but off).
- `docker-compose.yml`: runs Keycloak, its database and the web app locally.
- `main.py`: minimal Claude API starter (see below).

```bash
cp .env.example .env   # add Google OAuth client ID/secret, see docs/auth.md
docker compose up --build
# App: http://localhost:8000   Keycloak: http://localhost:8080 (admin/admin)
```

For testing several buyers locally without Google, add `DEV_LOGIN=1`, `FAKE_PAYMENTS=1` and
`RESERVATION_MINUTES=5` to `.env`: then `/dev/login?as=<name>` signs in a test user and orders get a
"Simular pago aprobado" button. The same switches run on staging, see [deploy/README.md](deploy/README.md#staging-test-copy).

How login works, and how to configure it: [docs/auth.md](docs/auth.md).
How buyers pay (Mercado Pago, OXXO, SPEI), and how to set it up: [docs/payments.md](docs/payments.md).

## Tests

```bash
cd web && pip install -r requirements-dev.txt && pytest
cd keycloak/phone-otp-authenticator && mvn package   # authenticator + unit tests
```

## Claude API starter

`main.py` is a minimal Claude API starter (Python, `claude-opus-5-5`). Requires Python 3.10+.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...
python main.py "Write a short announcement for our raffle"
```
