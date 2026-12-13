# Deploy ClipStudio on an Ubuntu 24.04 ARM64 VM

You run every command here yourself on the VM. Nothing in this repo touches
your cloud account.

## 1. DNS and cloud firewall

- Point an `A` record for your subdomain at the VM's public IPv4.
  Check it with `dig +short <your-subdomain>`.
- In the cloud console's security list or NSG, allow inbound TCP 80 and
  TCP 443 (plus UDP 443 for HTTP/3), and TCP 22 from your own IP only.
  Do not open 8080, 5432 or 6379.

## 2. Host firewall

Oracle's Ubuntu images ship with iptables rules that reject everything
except SSH, even when the security list allows it. Insert the web ports
above the REJECT rule:

```bash
sudo iptables -I INPUT 5 -p tcp --dport 80  -m state --state NEW -j ACCEPT
sudo iptables -I INPUT 5 -p tcp --dport 443 -m state --state NEW -j ACCEPT
sudo iptables -I INPUT 5 -p udp --dport 443 -j ACCEPT
sudo netfilter-persistent save
```

Check the result with `sudo iptables -L INPUT -n --line-numbers`. The ACCEPT
lines must sit above the REJECT line.

## 3. Docker

```bash
sudo apt-get update && sudo apt-get install -y ca-certificates curl git
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo $VERSION_CODENAME) stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update && sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo usermod -aG docker "$USER"   # log out and back in afterwards
uname -m                          # expect aarch64
```

## 4. Code and secrets

```bash
git clone --branch clipstudio/milestone-1 https://github.com/<you>/clip.git
cd clip
cp clipstudio/.env.example clipstudio/.env
chmod 600 clipstudio/.env
nano clipstudio/.env
```

In `.env`, set:

- `CLIPSTUDIO_DOMAIN`: your subdomain
- `ACME_EMAIL`: your email, for certificate expiry notices
- `CLIPSTUDIO_PASSWORD`: at least 12 characters
- `CLIPSTUDIO_SECRET_KEY`: the output of `openssl rand -hex 32`

Do not put secrets on the command line: they end up in shell history.
`.env` is git-ignored.

## 5. Start

```bash
docker compose -f clipstudio/docker-compose.yml up -d --build
docker compose -f clipstudio/docker-compose.yml ps        # both services healthy / running
curl -fsS http://127.0.0.1:8080/readyz                    # app checks
docker compose -f clipstudio/docker-compose.yml logs caddy | grep -i certificate
```

Open `https://<your-subdomain>` on your phone over mobile data and sign in.

## 6. First benchmark (record the numbers)

Render a 1-minute and a 30-minute 1080p phone video. For each, note the
upload time, the render time (the server log line `render ready ...
seconds=`), and peak memory from `docker stats --no-stream`.

## Update

```bash
git pull && docker compose -f clipstudio/docker-compose.yml up -d --build
```

## Troubleshooting

- **Certificate fails:** DNS isn't pointing at the VM yet, or port 80 is
  blocked (steps 1–2). Caddy retries on its own.
- **`readyz` disk_ok false:** free disk is below `CLIPSTUDIO_MIN_FREE_DISK_MB`.
- **Locked out after wrong passwords:** wait 5 minutes.
