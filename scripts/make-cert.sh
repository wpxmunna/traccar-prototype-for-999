#!/usr/bin/env bash
# Generate a self-signed certificate so the dashboard can be served over HTTPS.
#
#   sudo ./scripts/make-cert.sh                 # uses BIND_ADDR from .env
#   sudo ./scripts/make-cert.sh 10.10.185.1
#
# WHY: browsers only expose navigator.geolocation on a "secure origin".
# http://10.10.185.1:7085 is not one, so the Add-resource flow's
# "Use my current location" button can never work over plain HTTP. Everything
# else in the dashboard works fine without this - only geolocation needs it.
#
# TRADE-OFF: a self-signed certificate makes the browser show a
# "Your connection is not private" interstitial the first time. You click
# Advanced -> Proceed once per browser. In front of a client that interstitial
# looks worse than a missing button, so think before enabling this for a demo.
# It is genuinely useful for testing on a phone, where clicking a map pin is
# fiddly and "use my location" is the natural gesture.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

# shellcheck disable=SC1091
[ -f .env ] && { set -a; . ./.env; set +a; }
ADDR="${1:-${BIND_ADDR:-10.10.185.1}}"
OUT="${CERT_DIR:-/etc/orchestrix/tls}"

command -v openssl >/dev/null || { echo "openssl not installed"; exit 1; }

install -d -m 755 "$OUT"

# The SAN must carry the IP, not just a CN - modern browsers ignore CN entirely.
openssl req -x509 -nodes -newkey rsa:2048 -days 825 \
  -keyout "$OUT/dashboard.key" -out "$OUT/dashboard.crt" \
  -subj "/C=BD/ST=Dhaka/L=Dhaka/O=999 Demo/CN=${ADDR}" \
  -addext "subjectAltName=IP:${ADDR},DNS:localhost,IP:127.0.0.1" \
  -addext "keyUsage=digitalSignature,keyEncipherment" \
  -addext "extendedKeyUsage=serverAuth" 2>/dev/null

chmod 640 "$OUT/dashboard.key"
chmod 644 "$OUT/dashboard.crt"

echo "==> wrote $OUT/dashboard.crt and dashboard.key  (valid 825 days, SAN IP:${ADDR})"
echo
echo "Enable it:"
echo "  add to /etc/orchestrix/traccar.env"
echo "      DASHBOARD_TLS_CERT=$OUT/dashboard.crt"
echo "      DASHBOARD_TLS_KEY=$OUT/dashboard.key"
echo "  sudo systemctl restart dashboard-999"
echo
echo "Then open  https://${ADDR}:${DASHBOARD_PORT:-7085}"
echo "and accept the self-signed certificate once per browser."
echo
echo "To turn it back off, remove those two lines and restart."
