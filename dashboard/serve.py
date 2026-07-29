#!/usr/bin/env python3
"""Dashboard host for the 999 demo - static page + a read-only Traccar proxy.

Why a proxy at all? The note's original Google-Maps page put
`btoa("admin999:PASSWORD")` straight into browser JavaScript and needed
WEB_ORIGIN='*' on the container to dodge CORS. Both go away here: the browser
talks only to this server on same-origin /api/*, and the admin password never
leaves the machine.

Only three GET endpoints are relayed. Nothing can be written through it.

    python3 dashboard/serve.py               # http://127.0.0.1:7095
    python3 dashboard/serve.py --port 7095 --bind 10.10.185.1
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import ssl
import sys
import threading
import urllib.error
import urllib.request
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                os.pardir, "scripts"))
from traccar_client import load_dotenv, read_password  # noqa: E402

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

# Read-only relay to Traccar, with the admin password added server-side.
ALLOWED = ("/api/devices", "/api/positions", "/api/server")

# Relay to the resource API (api/resource_api.py). This one DOES write - it is
# what the portal's "Add resource" flow posts to. Keeping it behind the same
# origin as the page means no CORS and no second host to configure in the UI.
# The resource API holds the Traccar credentials; this is a dumb pass-through.
RESOURCE_PREFIXES = ("/api/resources", "/api/geo/")
RESOURCE_METHODS = ("GET", "POST", "PATCH", "DELETE")


class Handler(SimpleHTTPRequestHandler):
    traccar_url = "http://127.0.0.1:7093"
    auth_header = None
    resource_api = "http://127.0.0.1:7086"
    resource_token = None
    quiet = True

    def do_GET(self):                                    # noqa: N802
        path = self.path.split("?", 1)[0]
        if path.startswith(RESOURCE_PREFIXES):
            return self._resource_proxy("GET")
        if path.startswith("/api/"):
            return self._proxy(path)
        if path == "/":
            self.path = "/index.html"
        return super().do_GET()

    def do_POST(self):                                   # noqa: N802
        return self._resource_proxy("POST")

    def do_PATCH(self):                                  # noqa: N802
        return self._resource_proxy("PATCH")

    def do_DELETE(self):                                 # noqa: N802
        return self._resource_proxy("DELETE")

    def _resource_proxy(self, method):
        """Pass /api/resources* and /api/geo/* straight through, body and all."""
        path = self.path.split("?", 1)[0]
        if not path.startswith(RESOURCE_PREFIXES) or method not in RESOURCE_METHODS:
            return self._json(403, {"error": f"not proxied: {method} {path}"})
        body = None
        n = int(self.headers.get("Content-Length") or 0)
        if n:
            body = self.rfile.read(n)
        req = urllib.request.Request(
            self.resource_api + self.path, data=body, method=method,
            headers={"Content-Type": self.headers.get("Content-Type",
                                                      "application/json"),
                     "Accept": "application/json"})
        if self.resource_token:
            req.add_header("Authorization", f"Bearer {self.resource_token}")
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                payload, code = r.read(), r.status
        except urllib.error.HTTPError as e:
            # The resource API's 4xx bodies carry the user-facing message
            # (e.g. "That point is outside Bangladesh") - relay them intact.
            payload, code = e.read(), e.code
        except urllib.error.URLError as e:
            return self._json(502, {
                "error": f"cannot reach the resource API at {self.resource_api}",
                "reason": str(e.reason),
                "hint": "is resource-api running? systemctl status resource-api"})
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def _proxy(self, path):
        if path not in ALLOWED:
            return self._json(403, {"error": f"not proxied: {path}",
                                    "allowed": list(ALLOWED)})
        req = urllib.request.Request(self.traccar_url + path,
                                     headers={"Accept": "application/json"})
        if self.auth_header and path != "/api/server":
            req.add_header("Authorization", self.auth_header)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                body = r.read()
        except urllib.error.HTTPError as e:
            return self._json(e.code, {"error": f"traccar {e.code} {e.reason}",
                                       "hint": "wrong admin password?"})
        except urllib.error.URLError as e:
            return self._json(502, {"error": f"cannot reach {self.traccar_url}",
                                    "reason": str(e.reason)})
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *a):
        if not self.quiet:
            super().log_message(fmt, *a)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bind", default=None, help="listen address (default $BIND_ADDR or 127.0.0.1)")
    ap.add_argument("--port", type=int, default=None, help="listen port (default 7095)")
    ap.add_argument("--traccar", default=None, help="Traccar base URL (default $TRACCAR_URL)")
    ap.add_argument("--user", default=None, help="admin email (default $TRACCAR_USER)")
    ap.add_argument("--password-file", default=None)
    ap.add_argument("--resource-api", default=None,
                    help="resource API base URL (default $RESOURCE_API_URL or :7086)")
    ap.add_argument("--tls-cert", default=None,
                    help="serve HTTPS with this certificate (see scripts/make-cert.sh)")
    ap.add_argument("--tls-key", default=None, help="private key for --tls-cert")
    ap.add_argument("--verbose", action="store_true", help="log every request")
    args = ap.parse_args(argv)

    load_dotenv()
    bind = args.bind or os.environ.get("BIND_ADDR") or "127.0.0.1"
    port = args.port or int(os.environ.get("DASHBOARD_PORT", "7095"))
    traccar = args.traccar or os.environ.get("TRACCAR_URL") or "http://127.0.0.1:7093"
    user = args.user or os.environ.get("TRACCAR_USER") or "admin999@999.local"
    pw = read_password(args.password_file)
    if not pw:
        sys.exit("No password. Set TRACCAR_PASSWORD or TRACCAR_PASSWORD_FILE - the "
                 "dashboard needs it to read /api/devices and /api/positions.")

    Handler.traccar_url = traccar.rstrip("/")
    Handler.auth_header = "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()
    Handler.resource_api = (args.resource_api
                            or os.environ.get("RESOURCE_API_URL")
                            or f"http://127.0.0.1:{os.environ.get('RESOURCE_API_PORT', '7086')}"
                            ).rstrip("/")
    Handler.resource_token = os.environ.get("RESOURCE_API_TOKEN") or None
    Handler.quiet = not args.verbose

    # BIND_ADDR may be a comma-separated list (WireGuard address + office LAN).
    # One listener per address - never 0.0.0.0.
    addrs = [a.strip() for a in str(bind).split(",") if a.strip()]
    handler = partial(Handler, directory=STATIC_DIR)
    servers, failed = [], []
    for a in addrs:
        try:
            servers.append((a, ThreadingHTTPServer((a, port), handler)))
        except OSError as e:
            failed.append(f"{a}: {e}")
    if not servers:
        sys.exit("Could not bind any address:\n  " + "\n  ".join(failed))
    for f in failed:
        print(f"[warn] not listening on {f}")
    bind, httpd = servers[0]

    # Optional TLS. The only feature that needs it is "Use my current location":
    # browsers expose navigator.geolocation on secure origins only. Everything
    # else works fine over plain HTTP. See scripts/make-cert.sh.
    cert = args.tls_cert or os.environ.get("DASHBOARD_TLS_CERT")
    key = args.tls_key or os.environ.get("DASHBOARD_TLS_KEY")
    scheme = "http"
    if cert and key:
        if not (os.path.isfile(cert) and os.path.isfile(key)):
            sys.exit(f"TLS requested but not found: {cert} / {key}\n"
                     f"Run scripts/make-cert.sh first.")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
        scheme = "https"
    elif cert or key:
        sys.exit("Set BOTH DASHBOARD_TLS_CERT and DASHBOARD_TLS_KEY, or neither.")

    for a, s in servers:
        if s is not httpd and cert and key:
            s.socket = ctx.wrap_socket(s.socket, server_side=True)
        print(f"dashboard  {scheme}://{a}:{port}")
    print(f"           -> traccar {Handler.traccar_url} as {user}")
    print(f"           -> resources {Handler.resource_api}")
    if scheme == "http":
        print("           note: 'use my current location' needs https; "
              "see scripts/make-cert.sh")
    print("           Ctrl-C to stop")
    for _, s in servers[1:]:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
