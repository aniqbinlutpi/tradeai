#!/usr/bin/env bash
# Runs ON the Pi (called by scripts/deploy-pi.ps1) from inside the project folder.
# Installs Docker if missing, then builds and starts the 4 bots.
set -euo pipefail
cd "$(dirname "$0")/.."

arch="$(uname -m)"
if [ "$arch" != "aarch64" ] && [ "$arch" != "x86_64" ]; then
  echo "This OS is $arch (32-bit). The Freqtrade image needs a 64-bit OS (aarch64)."
  echo "Install Raspberry Pi OS (64-bit) first, then try again."
  exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "== Installing Docker (official get.docker.com script)"
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER" || true
fi

DOCKER=docker
docker info >/dev/null 2>&1 || DOCKER="sudo docker"

mkdir -p user_data/db user_data/logs
# Containers run as ftuser (uid 1000); make sure it can write the databases and logs.
if [ "$(stat -c %u user_data)" != "1000" ]; then sudo chown -R 1000:1000 user_data; fi

echo "== Building the image and starting the bots"
$DOCKER compose up -d --build --force-recreate --remove-orphans

echo "== Waiting for every bot to answer (up to 4 minutes)"
deadline=$((SECONDS + 240))
for bot in swing-1h:8080 fiboniq-5m:8081 fiboniq-3m:8082 fiboniq-15m:8083; do
  name="${bot%:*}"
  until $DOCKER compose exec -T "$name" python -c \
    "import urllib.request as u; u.urlopen('http://127.0.0.1:${bot#*:}/api/v1/ping', timeout=5)" \
    >/dev/null 2>&1; do
    if [ "$SECONDS" -ge "$deadline" ]; then
      echo "$name is not answering. Check on the server: docker compose logs --tail 50 $name"
      $DOCKER compose ps
      exit 1
    fi
    sleep 5
  done
  echo "$name OK"
done
$DOCKER compose ps
