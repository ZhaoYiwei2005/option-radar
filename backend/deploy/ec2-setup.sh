#!/usr/bin/env bash
# ==============================================================================
# Options Radar — AWS EC2 Setup Script (Ubuntu 24.04 LTS / Amazon Linux 2023)
# Installs Docker Engine + Docker Compose plugin + AWS CLI for S3 backups.
# ==============================================================================
set -euo pipefail

echo "==> Detecting OS..."
if [ -f /etc/os-release ]; then
  . /etc/os-release
else
  echo "Cannot detect OS from /etc/os-release" >&2
  exit 1
fi

if [[ "${ID:-}" == "ubuntu" || "${ID:-}" == "debian" ]]; then
  sudo apt-get update -y
  sudo apt-get install -y ca-certificates curl gnupg lsb-release git sqlite3 awscli
  sudo install -m 0755 -d /etc/apt/keyrings
  if [ ! -f /etc/apt/keyrings/docker.gpg ]; then
    curl -fsSL "https://download.docker.com/linux/${ID}/gpg" | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
    sudo chmod a+r /etc/apt/keyrings/docker.gpg
  fi
  echo \
    "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/${ID} \
    $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | \
    sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
  sudo apt-get update -y
  sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
elif [[ "${ID:-}" == "amzn" ]]; then
  sudo dnf update -y
  sudo dnf install -y docker git sqlite awscli
  sudo mkdir -p /usr/local/lib/docker/cli-plugins
  ARCH="$(uname -m)"
  sudo curl -SL "https://github.com/docker/compose/releases/latest/download/docker-compose-linux-${ARCH}" \
    -o /usr/local/lib/docker/cli-plugins/docker-compose
  sudo chmod +x /usr/local/lib/docker/cli-plugins/docker-compose
else
  echo "Unsupported OS: ${ID:-unknown}. Please install Docker & Docker Compose manually." >&2
  exit 1
fi

sudo systemctl enable --now docker
sudo usermod -aG docker "$USER" || true

sudo mkdir -p /opt/options-radar /var/backups/options-radar
sudo chown -R "$USER":"$USER" /opt/options-radar /var/backups/options-radar

cat <<'EOF'

================================================================================
EC2 Setup Complete!
================================================================================
Next Steps:
1. Log out and SSH back in (so your user picks up the 'docker' group).
2. Verify AWS EC2 Security Group inbound rules:
   - ALLOW TCP 22  (SSH — restrict to your own IP!)
   - ALLOW TCP 80  (HTTP — required for Let's Encrypt ACME HTTP-01 challenge)
   - ALLOW TCP 443 (HTTPS — Caddy TLS endpoint for GitHub Pages frontend)
   - DO NOT expose TCP 8000 publicly!
3. Clone your repo into /opt/options-radar:
     git clone <your-repo-url> /opt/options-radar
4. Configure backend/.env:
     cd /opt/options-radar/backend
     cp .env.example .env
     openssl rand -hex 32   # paste into RADAR_API_TOKEN
     nano .env              # set DOMAIN, RADAR_API_TOKEN, ALLOWED_ORIGINS
5. Launch FastAPI + Caddy HTTPS stack:
     docker compose up -d --build
     curl -fsS "https://<YOUR_DOMAIN>/health"
6. (Optional) Enable daily S3 backup via crontab (crontab -e):
     15 21 * * 1-5 /opt/options-radar/backend/deploy/backup_db.sh >> /var/log/options-radar-backup.log 2>&1
================================================================================
EOF
