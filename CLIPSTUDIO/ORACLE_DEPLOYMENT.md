# Oracle VM Deployment Checklist

Target: Ubuntu 24.04 ARM64, 2 OCPU/12 GB RAM if available, public IPv4, SSH key, adequate boot volume. Always Free eligibility/capacity varies.

## User-side preparation
1. Create VM and save private SSH key securely.
2. Confirm public IP and SSH access.
3. Create DNS A record for the chosen subdomain, if using a domain.
4. Do not expose PostgreSQL or Redis to the public internet.
5. Only open SSH (prefer source-IP restriction), HTTP and HTTPS in network rules.

## Server-side phases (Claude Code should produce and validate scripts)
- Ubuntu updates.
- Install Docker Engine and Compose plugin from official repository.
- Configure host firewall; avoid locking out SSH.
- Set up storage path and ownership.
- Configure swap only if necessary; benchmark and avoid using swap as a substitute for RAM.
- Deploy app via Compose.
- Reverse proxy and TLS.
- Auth and secrets.
- Health checks, logs, monitoring and cleanup.
- Backup only settings/metadata if required; media must remain temporary.

## Operational limits
- One heavy media job at a time.
- Disk and RAM alerts.
- Automatic cleanup and restart sweep.
- Avoid downloading or transcoding 4K unnecessarily.
- Do not put secrets in Git or command history.
