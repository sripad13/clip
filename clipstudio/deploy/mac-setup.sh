#!/bin/bash
# One-time ClipStudio setup on a Mac with Docker Desktop, behind Cloudflare Tunnel.
# Run from the repository root:  ./clipstudio/deploy/mac-setup.sh
# It creates clipstudio/.env (password and secret generated here, never typed
# into anything else), asks for the tunnel token without echoing it, and
# starts the stack.
set -euo pipefail
cd "$(dirname "$0")/../.."

if ! docker info >/dev/null 2>&1; then
  echo "Docker is not running. Open Docker Desktop, wait until it says 'running', then run this again."
  exit 1
fi

ENV=clipstudio/.env
if [ ! -f "$ENV" ]; then
  cp clipstudio/.env.example "$ENV"
  chmod 600 "$ENV"
  PASSWORD="$(openssl rand -base64 24 | tr -dc 'A-Za-z0-9' | cut -c1-20)"
  sed -i '' \
    -e "s|^CLIPSTUDIO_PASSWORD=.*|CLIPSTUDIO_PASSWORD=${PASSWORD}|" \
    -e "s|^CLIPSTUDIO_SECRET_KEY=.*|CLIPSTUDIO_SECRET_KEY=$(openssl rand -hex 32)|" \
    "$ENV"
  read -r -p "Domain for ClipStudio (e.g. clip.example.com): " DOMAIN
  sed -i '' -e "s|^CLIPSTUDIO_DOMAIN=.*|CLIPSTUDIO_DOMAIN=${DOMAIN}|" "$ENV"
  echo
  echo "Your ClipStudio sign-in password (save it in your password manager):"
  echo "    ${PASSWORD}"
  echo "It is also stored in $ENV."
  echo
fi

if ! grep -q '^TUNNEL_TOKEN=.\+' "$ENV"; then
  echo "Paste the Cloudflare Tunnel token, or the whole 'docker run ... --token ...' command"
  echo "from Cloudflare (Networking > Tunnels). Nothing is shown as you paste. Press Enter when done."
  read -r -s TOKEN
  echo
  TOKEN="${TOKEN##*--token }"          # keep only what follows --token, if a command was pasted
  TOKEN="$(printf '%s' "$TOKEN" | tr -d '[:space:]')"
  if [ -z "$TOKEN" ]; then echo "No token entered."; exit 1; fi
  case "$TOKEN" in ey*) ;; *) echo "That does not look like a tunnel token (it should start with 'ey')."; exit 1;; esac
  sed -i '' -e '/^TUNNEL_TOKEN=/d' "$ENV"
  printf 'TUNNEL_TOKEN=%s\n' "$TOKEN" >> "$ENV"
fi

echo "Building and starting ClipStudio (the first build takes a few minutes)..."
docker compose -f clipstudio/docker-compose.mac.yml up -d --build

for i in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:8080/readyz >/dev/null 2>&1; then break; fi
  sleep 3
done
echo "Local check: $(curl -sS http://127.0.0.1:8080/readyz || echo 'not ready yet')"
echo "Tunnel: $(docker compose -f clipstudio/docker-compose.mac.yml logs cloudflared 2>&1 | grep -m1 -o 'Registered tunnel connection' || echo 'check: docker compose -f clipstudio/docker-compose.mac.yml logs cloudflared')"
echo "Done. Open https://$(grep '^CLIPSTUDIO_DOMAIN=' "$ENV" | cut -d= -f2)"
