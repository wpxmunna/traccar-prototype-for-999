#!/usr/bin/env bash
# Step 7 - run the resource API as a service on it_vm.
#
#   sudo ./scripts/install-api.sh
#
# This is the backend the "Add resource" frontend talks to. It is the only
# component that WRITES to Traccar, so it needs the admin password.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

[ "$(id -u)" -eq 0 ] || { echo "run with sudo"; exit 1; }

# shellcheck disable=SC1091
[ -f .env ] && { set -a; . ./.env; set +a; }
BIND_ADDR="${BIND_ADDR:-10.10.185.1}"
API_PORT="${RESOURCE_API_PORT:-7086}"

# Stop our own service first, so re-running the installer does not trip the
# "port in use" check on the listener we are about to replace.
systemctl stop resource-api 2>/dev/null || true
if ss -lnt | grep -q ":${API_PORT} "; then
  echo "!! port ${API_PORT} is held by something else - set RESOURCE_API_PORT in .env" >&2
  ss -lntp | grep ":${API_PORT} " >&2 || true
  exit 1
fi

ENV_FILE=/etc/orchestrix/traccar.env
install -d -m 755 /etc/orchestrix
touch "$ENV_FILE"
for kv in "RESOURCE_API_PORT=${API_PORT}" \
          "BIND_ADDR=${BIND_ADDR}" \
          `# The dashboard proxies /api/resources and /api/geo to this URL. It
           # must be the address the API actually BINDS to - the API listens on
           # $BIND_ADDR only (house rule: never 0.0.0.0), so 127.0.0.1 here is
           # refused even though both run on the same host.` \
          "RESOURCE_API_URL=http://${BIND_ADDR}:${API_PORT}" \
          "TRACCAR_URL=${TRACCAR_URL:-http://${BIND_ADDR}:${TRACCAR_WEB_PORT:-7093}}" \
          "TRACCAR_INGEST=${TRACCAR_INGEST:-http://${BIND_ADDR}:${TRACCAR_INGEST_PORT:-7094}}" \
          "TRACCAR_USER=${TRACCAR_USER:-admin999@999.local}" \
          "TRACCAR_PASSWORD_FILE=${TRACCAR_PASSWORD_FILE:-/etc/orchestrix/traccar.pw}" \
          "BD_GEO_FILE=${REPO}/config/bd-geo.json" \
          "RESOURCE_API_CORS=${RESOURCE_API_CORS:-*}"; do
  key="${kv%%=*}"
  grep -q "^${key}=" "$ENV_FILE" && sed -i "s|^${key}=.*|${kv}|" "$ENV_FILE" \
                                 || echo "$kv" >> "$ENV_FILE"
done
chmod 644 "$ENV_FILE"

# Optional bearer token. Generated once; the frontend must send
#   Authorization: Bearer <token>
if [ "${RESOURCE_API_REQUIRE_TOKEN:-no}" = "yes" ] \
   && ! grep -q '^RESOURCE_API_TOKEN=' "$ENV_FILE"; then
  echo "RESOURCE_API_TOKEN=$(head -c 24 /dev/urandom | base64 | tr -d '/+=')" >> "$ENV_FILE"
  echo "==> generated RESOURCE_API_TOKEN in $ENV_FILE"
fi

install -m 644 systemd/resource-api.service /etc/systemd/system/resource-api.service
systemctl daemon-reload
systemctl enable --now resource-api
systemctl restart resource-api
sleep 2
systemctl --no-pager --lines=0 status resource-api || true

echo
echo "==> resource API: http://${BIND_ADDR}:${API_PORT}/api/health"
curl -fsS "http://${BIND_ADDR}:${API_PORT}/api/health" || echo "   (not answering yet)"
echo
