#!/usr/bin/env bash
# Step 1 - run the Traccar tracking server on it_vm.
#
#   scp -r traccar-prototype-for-999 it_vm:/opt/999-demo
#   ssh it_vm 'cd /opt/999-demo && sudo ./scripts/install-traccar.sh'
#
# Idempotent: safe to re-run. Binds to $BIND_ADDR only - never 0.0.0.0.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

[ -f .env ] || { cp .env.example .env; echo "created .env from .env.example - review it"; }
# shellcheck disable=SC1091
set -a; . ./.env; set +a

BIND_ADDR="${BIND_ADDR:-10.10.185.1}"
WEB_PORT="${TRACCAR_WEB_PORT:-7093}"
INGEST_PORT="${TRACCAR_INGEST_PORT:-7094}"
DATA_DIR="${TRACCAR_DATA_DIR:-}"
LOGS_DIR="${TRACCAR_LOGS_DIR:-}"

echo "==> Traccar on ${BIND_ADDR}: web ${WEB_PORT}, ingest ${INGEST_PORT}"

command -v docker >/dev/null || { echo "docker not installed on this host"; exit 1; }

# Host directories only when .env asked for bind mounts.
case "$DATA_DIR" in /*) mkdir -p "$DATA_DIR";; esac
case "$LOGS_DIR" in /*) mkdir -p "$LOGS_DIR";; esac

for p in "$WEB_PORT" "$INGEST_PORT"; do
  if ss -lnt 2>/dev/null | grep -q ":${p} "; then
    echo "!! port ${p} is already in use - pick free 70xx ports in .env" >&2
    exit 1
  fi
done

if docker compose version >/dev/null 2>&1; then
  docker compose up -d
else
  docker-compose up -d
fi

echo "==> waiting for the API ..."
for i in $(seq 1 60); do
  if curl -fsS "http://${BIND_ADDR}:${WEB_PORT}/api/server" >/dev/null 2>&1; then
    echo "==> up: http://${BIND_ADDR}:${WEB_PORT}"
    break
  fi
  [ "$i" = 60 ] && { echo "!! no answer after 120s - docker logs traccar"; exit 1; }
  sleep 2
done

echo
echo "Next:"
echo "  sudo python3 scripts/bootstrap_admin.py --password-file /etc/orchestrix/traccar.pw"
echo "  sudo python3 scripts/configure_ui.py     # map defaults - WITHOUT THIS THE MAP IS BLANK"
echo "  sudo python3 scripts/seed_resources.py"
echo "  sudo ./scripts/install-feeder.sh"
echo "  sudo ./scripts/install-dashboard.sh"
