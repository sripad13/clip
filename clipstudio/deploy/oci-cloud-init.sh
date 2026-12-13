#!/bin/bash
# ClipStudio first-boot setup for an Ubuntu 24.04 ARM64 VM (paste as the
# instance's cloud-init "initialization script"). Fill in the two values
# below; nothing else is needed. The app password is generated on the VM and
# printed to the serial console (Oracle: Instance > Console history), so it
# never passes through anyone else. It is also saved in /opt/clip/clipstudio/.env.
DOMAIN="clip.example.com"
ACME_EMAIL="you@example.com"
BRANCH="clipstudio/milestone-1"
REPO="https://github.com/sripad13/clip.git"

set -euo pipefail
exec > >(tee -a /var/log/clipstudio-setup.log) 2>&1
say() { echo "[clipstudio-setup] $*"; echo "[clipstudio-setup] $*" > /dev/console 2>/dev/null || true; }
export DEBIAN_FRONTEND=noninteractive

say "opening ports 80/443 in the host firewall"
iptables -I INPUT 5 -p tcp --dport 80 -m state --state NEW -j ACCEPT
iptables -I INPUT 5 -p tcp --dport 443 -m state --state NEW -j ACCEPT
iptables -I INPUT 5 -p udp --dport 443 -j ACCEPT
netfilter-persistent save || true

say "installing Docker"
apt-get -o DPkg::Lock::Timeout=600 update -y
apt-get -o DPkg::Lock::Timeout=600 install -y ca-certificates curl git openssl
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get -o DPkg::Lock::Timeout=600 update -y
apt-get -o DPkg::Lock::Timeout=600 install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
usermod -aG docker ubuntu || true

say "fetching ClipStudio ($BRANCH)"
rm -rf /opt/clip
git clone --depth 1 --branch "$BRANCH" "$REPO" /opt/clip
cd /opt/clip

PASSWORD="$(openssl rand -base64 24 | tr -dc 'A-Za-z0-9' | cut -c1-20)"
cp clipstudio/.env.example clipstudio/.env
chmod 600 clipstudio/.env
sed -i \
  -e "s|^CLIPSTUDIO_DOMAIN=.*|CLIPSTUDIO_DOMAIN=${DOMAIN}|" \
  -e "s|^ACME_EMAIL=.*|ACME_EMAIL=${ACME_EMAIL}|" \
  -e "s|^CLIPSTUDIO_PASSWORD=.*|CLIPSTUDIO_PASSWORD=${PASSWORD}|" \
  -e "s|^CLIPSTUDIO_SECRET_KEY=.*|CLIPSTUDIO_SECRET_KEY=$(openssl rand -hex 32)|" \
  clipstudio/.env
chown -R ubuntu:ubuntu /opt/clip

say "building and starting ClipStudio (first build takes several minutes)"
docker compose -f clipstudio/docker-compose.yml up -d --build

for i in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:8080/readyz > /dev/null; then break; fi
  sleep 5
done
say "readyz: $(curl -sS http://127.0.0.1:8080/readyz || echo 'not ready yet')"
say "ClipStudio sign-in password: ${PASSWORD}"
say "done: open https://${DOMAIN} once DNS points at this VM"
