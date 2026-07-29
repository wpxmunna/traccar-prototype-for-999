#!/usr/bin/env bash
# Step 5 (optional) - run our own dashboard as a service on it_vm.
#
#   sudo ./scripts/install-dashboard.sh
#
# Traccar's own UI is enough for day 1; this adds the Leaflet page on
# $DASHBOARD_PORT with credentials kept server-side.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

[ "$(id -u)" -eq 0 ] || { echo "run with sudo"; exit 1; }

# shellcheck disable=SC1091
[ -f .env ] && { set -a; . ./.env; set +a; }
BIND_ADDR="${BIND_ADDR:-10.10.185.1}"
DASHBOARD_PORT="${DASHBOARD_PORT:-7095}"

systemctl stop dashboard-999 2>/dev/null || true
if ss -lnt | grep -q ":${DASHBOARD_PORT} "; then
  echo "!! port ${DASHBOARD_PORT} is held by something else - set DASHBOARD_PORT in .env" >&2
  ss -lntp | grep ":${DASHBOARD_PORT} " >&2 || true
  exit 1
fi

# The dashboard reads TRACCAR_URL / TRACCAR_USER / TRACCAR_PASSWORD_FILE and
# BIND_ADDR from this file, which install-feeder.sh also uses.
ENV_FILE=/etc/orchestrix/traccar.env
install -d -m 755 /etc/orchestrix
touch "$ENV_FILE"
for kv in "BIND_ADDR=${BIND_ADDR}" \
          "DASHBOARD_PORT=${DASHBOARD_PORT}" \
          "TRACCAR_URL=${TRACCAR_URL:-http://${BIND_ADDR}:${TRACCAR_WEB_PORT:-7093}}" \
          "TRACCAR_USER=${TRACCAR_USER:-admin999@999.local}" \
          "TRACCAR_PASSWORD_FILE=${TRACCAR_PASSWORD_FILE:-/etc/orchestrix/traccar.pw}"; do
  key="${kv%%=*}"
  grep -q "^${key}=" "$ENV_FILE" && sed -i "s|^${key}=.*|${kv}|" "$ENV_FILE" \
                                 || echo "$kv" >> "$ENV_FILE"
done
chmod 644 "$ENV_FILE"

install -m 644 systemd/dashboard-999.service /etc/systemd/system/dashboard-999.service
systemctl daemon-reload
systemctl enable --now dashboard-999
systemctl restart dashboard-999
sleep 2
systemctl --no-pager --lines=0 status dashboard-999 || true

echo
echo "==> dashboard: http://${BIND_ADDR}:${DASHBOARD_PORT}"
