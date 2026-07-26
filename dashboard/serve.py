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
import sys
import urllib.error
import urllib.request
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                os.pardir, "scripts"))
from traccar_client import load_dotenv, read_password  # noqa: E402

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
ALLOWED = ("/api/devices", "/api/positions", "/api/server")


class Handler(SimpleHTTPRequestHandler):
    traccar_url = "http://127.0.0.1:7093"
    auth_header = None
    quiet = True

    def do_GET(self):                                    # noqa: N802
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/"):
            return self._proxy(path)
        if path == "/":
            self.path = "/index.html"
        return super().do_GET()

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
    Handler.quiet = not args.verbose

    httpd = ThreadingHTTPServer((bind, port), partial(Handler, directory=STATIC_DIR))
    print(f"dashboard  http://{bind}:{port}   -> proxying {Handler.traccar_url} as {user}")
    print("           Ctrl-C to stop")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
