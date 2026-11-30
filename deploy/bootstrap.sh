#!/usr/bin/env bash
# One-shot setup for a fresh Ubuntu 24.04 server. Run as root:
#   curl -fsSL https://raw.githubusercontent.com/alexkilla/rifapp/main/deploy/bootstrap.sh | bash
# Re-running is safe: it pulls the latest code and restarts. Existing secrets in .env are kept.
set -euo pipefail
BRANCH="${RIFAPP_BRANCH:-main}"
DIR=/opt/rifapp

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

[ -f .env ] || cp deploy/env.prod.example .env
for key in POSTGRES_PASSWORD KEYCLOAK_ADMIN_PASSWORD OIDC_CLIENT_SECRET SESSION_SECRET; do
  if grep -q "^$key=$" .env; then
    sed -i "s|^$key=$|$key=$(openssl rand -hex 24)|" .env
  fi
done
chmod 600 .env

if grep -q '^GOOGLE_CLIENT_ID=$' .env; then
  echo "Put GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in $DIR/.env, then run this script again."
  exit 1
fi

# Pick the HTTPS front: our own Caddy, or an existing Traefik that already owns port 443.
setenv() { if grep -q "^$1=" .env; then sed -i "s|^$1=.*|$1=$2|" .env; else echo "$1=$2" >> .env; fi; }
getenv() { grep "^$1=" .env | cut -d= -f2- || true; }
TRAEFIK=$(docker ps --format '{{.ID}} {{.Image}}' | awk '$2 ~ /traefik/ {print $1; exit}')
if [ -z "$(getenv PROXY)" ]; then
  if [ -n "$TRAEFIK" ]; then setenv PROXY traefik
  elif ss -ltnH 'sport = :443' | grep -q .; then
    echo "Something other than Docker Traefik already uses port 443. Set PROXY in $DIR/.env (caddy or traefik)."; exit 1
  else setenv PROXY caddy; fi
fi

FILES="-f docker-compose.yml -f deploy/compose.prod.yml"
if [ "$(getenv PROXY)" = traefik ]; then
  if [ -z "$(getenv TRAEFIK_NETWORK)" ] && [ -n "$TRAEFIK" ]; then
    NET=$(docker inspect "$TRAEFIK" --format '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' | awk '{print $1}')
    ARGS=$(docker inspect "$TRAEFIK" --format '{{join .Args " "}} {{join .Config.Cmd " "}}')
    EP=$(echo "$ARGS" | grep -oE 'entry[pP]oints\.[A-Za-z0-9_-]+\.address=:443' | head -1 | cut -d. -f2)
    CR=$(echo "$ARGS" | grep -oE 'certificates[rR]esolvers\.[A-Za-z0-9_-]+\.' | head -1 | cut -d. -f2)
    setenv TRAEFIK_NETWORK "$NET"; setenv TRAEFIK_ENTRYPOINT "${EP:-websecure}"; setenv TRAEFIK_CERTRESOLVER "$CR"
  fi
  CR=$(getenv TRAEFIK_CERTRESOLVER)
  if [ -n "$CR" ]; then
    cat > deploy/compose.certresolver.yml <<YML
services:
  web:
    labels:
      traefik.http.routers.rifapp.tls.certresolver: $CR
  keycloak:
    labels:
      traefik.http.routers.rifapp-auth.tls.certresolver: $CR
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
echo "docker compose $FILES \"\$@\"" > /usr/local/bin/rifapp-compose.tmp && { echo '#!/bin/sh'; echo "cd $DIR"; cat /usr/local/bin/rifapp-compose.tmp; } > /usr/local/bin/rifapp-compose && rm /usr/local/bin/rifapp-compose.tmp && chmod +x /usr/local/bin/rifapp-compose
echo "Manage it with: rifapp-compose ps | logs -f web | restart"
