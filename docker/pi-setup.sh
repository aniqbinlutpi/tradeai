#!/usr/bin/env bash
# Dijalankan DI Pi (oleh scripts/deploy-pi.ps1) dari dalam folder projek.
# Pasang Docker jika belum ada, kemudian bina dan hidupkan 4 bot.
set -euo pipefail
cd "$(dirname "$0")/.."

arch="$(uname -m)"
if [ "$arch" != "aarch64" ] && [ "$arch" != "x86_64" ]; then
  echo "OS ni $arch (32-bit). Imej Freqtrade perlukan OS 64-bit (aarch64)."
  echo "Pasang Raspberry Pi OS (64-bit) dulu, kemudian cuba lagi."
  exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "== Pasang Docker (skrip rasmi get.docker.com)"
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER" || true
fi

DOCKER=docker
docker info >/dev/null 2>&1 || DOCKER="sudo docker"

mkdir -p user_data/db user_data/logs
# Bekas berjalan sebagai ftuser (uid 1000); pastikan dia boleh tulis db dan log.
if [ "$(stat -c %u user_data)" != "1000" ]; then sudo chown -R 1000:1000 user_data; fi

echo "== Bina imej dan hidupkan bot"
$DOCKER compose up -d --build --force-recreate --remove-orphans
sleep 5
$DOCKER compose ps
