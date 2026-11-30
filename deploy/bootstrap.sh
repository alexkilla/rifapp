#!/usr/bin/env bash
# One-shot setup for a fresh Ubuntu 24.04 server. Run as root:
#   curl -fsSL https://raw.githubusercontent.com/alexkilla/rifapp/main/deploy/bootstrap.sh | bash
# Re-running is safe: it pulls the latest code and restarts. Existing secrets in .env are kept.
#
# Staging (a test copy next to production, behind the same Traefik; see deploy/README.md):
#   curl -fsSL https://raw.githubusercontent.com/alexkilla/rifapp/main/deploy/bootstrap.sh | bash -s -- --staging
set -euo pipefail
BRANCH="${RIFAPP_BRANCH:-main}"
STAGING="${RIFAPP_STAGING:-}"
[ "${1:-}" = "--staging" ] && STAGING=1
if [ -n "$STAGING" ]; then
  DIR=/opt/rifapp-staging PROJECT=rifapp-staging ENV_EXAMPLE=deploy/env.staging.example
else
  DIR=/opt/rifapp PROJECT=rifapp ENV_EXAMPLE=deploy/env.prod.example
fi
CMD="$PROJECT-compose"

if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sh
fi
# Small servers: add swap so the Keycloak/Maven build doesn't run out of memory.
if [ ! -f /swapfile ]; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi

if [ -d "$DIR/.git" ]; then
  git -C "$DIR" fetch --depth 1 origin "$BRANCH" && git -C "$DIR" reset --hard FETCH_HEAD
else
  git clone --depth 1 --branch "$BRANCH" https://github.com/alexkilla/rifapp "$DIR"
fi
cd "$DIR"

[ -f .env ] || cp "$ENV_EXAMPLE" .env
for key in POSTGRES_PASSWORD KEYCLOAK_ADMIN_PASSWORD OIDC_CLIENT_SECRET SESSION_SECRET; do
  if grep -q "^$key=$" .env; then
    sed -i "s|^$key=$|$key=$(openssl rand -hex 24)|" .env
  fi
done
chmod 600 .env

setenv() { if grep -q "^$1=" .env; then sed -i "s|^$1=.*|$1=$2|" .env; else echo "$1=$2" >> .env; fi; }
getenv() { grep "^$1=" .env | cut -d= -f2- || true; }

if [ -n "$STAGING" ] && [ -f /opt/rifapp/.env ]; then
  # Same Google OAuth client (it needs the staging redirect URI added) and admins as production.
  for key in GOOGLE_CLIENT_ID GOOGLE_CLIENT_SECRET ADMIN_EMAILS; do
    if [ -z "$(getenv $key)" ]; then
      setenv "$key" "$(grep "^$key=" /opt/rifapp/.env | cut -d= -f2- || true)"
    fi
  done
fi

if grep -q '^GOOGLE_CLIENT_ID=$' .env; then
  echo "Put GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in $DIR/.env, then run this script again."
  exit 1
fi

# Pick the HTTPS front: our own Caddy, or an existing Traefik that already owns port 443.
TRAEFIK=$(docker ps --format '{{.ID}} {{.Image}}' | awk '$2 ~ /traefik/ {print $1; exit}')
if [ -z "$(getenv PROXY)" ]; then
  if [ -n "$TRAEFIK" ]; then setenv PROXY traefik
  elif ss -ltnH 'sport = :443' | grep -q .; then
    echo "Something other than Docker Traefik already uses port 443. Set PROXY in $DIR/.env (caddy or traefik)."; exit 1
  else setenv PROXY caddy; fi
fi

if [ -n "$STAGING" ] && [ "$(getenv PROXY)" != traefik ]; then
  echo "Staging runs only behind Traefik (production's Caddy owns ports 80/443). Set PROXY=traefik in $DIR/.env."; exit 1
fi

FILES="-p $PROJECT -f docker-compose.yml -f deploy/compose.prod.yml"
if [ "$(getenv PROXY)" = traefik ]; then
  if [ -z "$(getenv TRAEFIK_NETWORK)" ] && [ -n "$TRAEFIK" ]; then
    NET=$(docker inspect "$TRAEFIK" --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' | awk '{print $1}')
    ARGS=$(docker inspect "$TRAEFIK" --format '{{join .Args " "}} {{join .Config.Cmd " "}}')
    EP=$(echo "$ARGS" | grep -oE 'entry[pP]oints\.[A-Za-z0-9_-]+\.address=:443' | head -1 | cut -d. -f2)
    CR=$(echo "$ARGS" | grep -oE 'certificates[rR]esolvers\.[A-Za-z0-9_-]+\.' | head -1 | cut -d. -f2)
    setenv TRAEFIK_NETWORK "$NET"; setenv TRAEFIK_ENTRYPOINT "${EP:-websecure}"; setenv TRAEFIK_CERTRESOLVER "$CR"
  fi
  CR=$(getenv TRAEFIK_CERTRESOLVER)
  PREFIX=$(getenv ROUTER_PREFIX); PREFIX=${PREFIX:-rifapp}
  if [ -n "$CR" ]; then
    cat > deploy/compose.certresolver.yml <<YML
services:
  web:
    labels:
      traefik.http.routers.$PREFIX.tls.certresolver: $CR
  keycloak:
    labels:
      traefik.http.routers.$PREFIX-auth.tls.certresolver: $CR
YML
    FILES="$FILES -f deploy/compose.traefik.yml -f deploy/compose.certresolver.yml"
  else
    FILES="$FILES -f deploy/compose.traefik.yml"
  fi
  echo "Behind Traefik: network=$(getenv TRAEFIK_NETWORK) entrypoint=$(getenv TRAEFIK_ENTRYPOINT) certresolver=${CR:-none}"
else
  FILES="$FILES -f deploy/compose.caddy.yml"
fi

docker compose $FILES up -d --build
docker compose $FILES ps
printf '#!/bin/sh\ncd %s\nexec docker compose %s "$@"\n' "$DIR" "$FILES" > "/usr/local/bin/$CMD"
chmod +x "/usr/local/bin/$CMD"
echo "Manage it with: $CMD ps | logs -f web | restart"
if [ -n "$STAGING" ]; then
  echo "Stop staging when you're done testing: $CMD down    Start it again: $CMD up -d"
  echo "Wipe its data (orders, raffles, test users) between rounds: $CMD down -v && $CMD up -d"
fi
