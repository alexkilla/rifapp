#!/usr/bin/env bash
# One-shot setup for a fresh Ubuntu 24.04 server. Run as root:
#   curl -fsSL https://raw.githubusercontent.com/alexkilla/rifapp/deploy-prod/deploy/bootstrap.sh | bash
# Re-running is safe: it pulls the latest code and restarts. Existing secrets in .env are kept.
set -euo pipefail
BRANCH="${RIFAPP_BRANCH:-deploy-prod}"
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

docker compose -f docker-compose.yml -f deploy/compose.prod.yml up -d --build
docker compose -f docker-compose.yml -f deploy/compose.prod.yml ps
