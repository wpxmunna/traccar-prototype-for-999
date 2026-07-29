#!/usr/bin/env bash
# Step 3 - install the mobility feeder as a systemd service on it_vm.
#
#   sudo ./scripts/install-feeder.sh
#
# Copies feeder.py + units.json to /opt/mobility-feeder, writes
# /etc/orchestrix/traccar.env, installs and starts the unit. Re-run after
# editing config/units.json to push the new fleet.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

DEST=/opt/mobility-feeder
ENV_DIR=/etc/orchestrix
UNIT=/etc/systemd/system/mobility-feeder.service

[ "$(id -u)" -eq 0 ] || { echo "run with sudo"; exit 1; }

# shellcheck disable=SC1091
[ -f .env ] && { set -a; . ./.env; set +a; }
BIND_ADDR="${BIND_ADDR:-10.10.185.1}"
INGEST_PORT="${TRACCAR_INGEST_PORT:-7094}"
INGEST="${TRACCAR_INGEST:-http://${BIND_ADDR}:${INGEST_PORT}}"

echo "==> installing feeder -> ${DEST} (ingest ${INGEST})"
install -d -m 755 "$DEST" "$ENV_DIR"
install -m 755 feeder/feeder.py "$DEST/feeder.py"
install -m 644 config/units.json "$DEST/units.json"

# No password here: the OsmAnd ingest identifies units by their id and has no
# authentication. Only seeding and the dashboard need the admin password.
# Resources added through the API get a generated patrol route written here by
# resource_api.py; the feeder hot-reloads it. The feeder only ever reads it.
DYNAMIC="${DEST}/dynamic-units.json"
[ -f "$DYNAMIC" ] || echo '{"units": []}' > "$DYNAMIC"
chmod 644 "$DYNAMIC"

for kv in "TRACCAR_INGEST=${INGEST}" \
          "FEEDER_UNITS=${DEST}/units.json" \
          "FEEDER_DYNAMIC=${DYNAMIC}"; do
  key="${kv%%=*}"
  grep -q "^${key}=" "$ENV_DIR/traccar.env" 2>/dev/null \
    && sed -i "s|^${key}=.*|${kv}|" "$ENV_DIR/traccar.env" \
    || echo "$kv" >> "$ENV_DIR/traccar.env"
done
chmod 644 "$ENV_DIR/traccar.env"

install -m 644 systemd/mobility-feeder.service "$UNIT"

systemctl daemon-reload
systemctl enable --now mobility-feeder
systemctl restart mobility-feeder      # pick up a changed units.json
sleep 3

systemctl --no-pager --lines=0 status mobility-feeder || true
journalctl -u mobility-feeder -n 5 --no-pager

echo
echo "==> verify with: python3 scripts/verify.py"
