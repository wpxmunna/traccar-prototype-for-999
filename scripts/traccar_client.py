#!/usr/bin/env python3
"""Tiny Traccar REST client + shared config loading. Standard library only.

Password resolution order (house rule: no secret in git, none on the CLI):
  1. $TRACCAR_PASSWORD
  2. the file named by --password-file / $TRACCAR_PASSWORD_FILE
     (on it_vm: /etc/orchestrix/traccar.pw, chmod 600, root-owned)
"""
from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(_HERE, os.pardir))
DEFAULT_UNITS = os.path.join(REPO, "config", "units.json")
DEFAULT_ENV = os.path.join(REPO, ".env")


def load_dotenv(path=DEFAULT_ENV):
    """Fill os.environ from .env - real environment always wins."""
    if not os.path.isfile(path):
        return
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k, v = k.strip(), v.strip().strip('"').strip("'")
            os.environ.setdefault(k, v)


class TraccarError(RuntimeError):
    pass


class Traccar:
    def __init__(self, base_url, user=None, password=None, timeout=15.0):
        self.base = base_url.rstrip("/")
        self.user = user
        self.password = password
        self.timeout = timeout

    # -- plumbing ----------------------------------------------------------
    def _request(self, method, path, body=None, auth=True):
        url = self.base + path
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if auth:
            if not (self.user and self.password):
                raise TraccarError("no credentials: set TRACCAR_PASSWORD or "
                                   "TRACCAR_PASSWORD_FILE")
            token = base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
            headers["Authorization"] = "Basic " + token
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                raw = r.read().decode("utf-8").strip()
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace").strip()[:400]
            raise TraccarError(f"{method} {path} -> HTTP {e.code} {e.reason}"
                               + (f"\n      {detail}" if detail else "")) from None
        except urllib.error.URLError as e:
            raise TraccarError(f"{method} {path} -> cannot reach {self.base}: {e.reason}") from None
        except (OSError, http.client.HTTPException) as e:
            # A Traccar that is still booting accepts the TCP connection and
            # then drops it (RemoteDisconnected) - not a URLError, so it would
            # otherwise escape as a raw traceback.
            raise TraccarError(f"{method} {path} -> {self.base} not answering yet: "
                               f"{type(e).__name__}: {e}") from None
        if not raw:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw

    def get(self, path, auth=True):
        return self._request("GET", path, auth=auth)

    def post(self, path, body, auth=True):
        return self._request("POST", path, body=body, auth=auth)

    def put(self, path, body, auth=True):
        return self._request("PUT", path, body=body, auth=auth)

    # -- api ---------------------------------------------------------------
    def server(self):
        return self.get("/api/server", auth=False)

    def session_token(self, expiration=None):
        """Make a token for ?token=... URLs (auto-login, no password typing).

        This endpoint takes form-encoded parameters, not JSON - posting JSON
        gets you a 400 about @FormParam.
        """
        fields = {}
        if expiration:
            fields["expiration"] = expiration
        body = urllib.parse.urlencode(fields).encode()
        token = base64.b64encode(f"{self.user}:{self.password}".encode()).decode()
        req = urllib.request.Request(
            self.base + "/api/session/token", data=body, method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "Authorization": "Basic " + token})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.read().decode().strip()
        except urllib.error.HTTPError as e:
            raise TraccarError(f"POST /api/session/token -> HTTP {e.code} "
                               f"{e.read().decode('utf-8', 'replace')[:200]}") from None

    def check_login(self):
        """Confirm the credentials work.

        Not /api/session: under HTTP Basic auth (no cookie) Traccar 6.5 answers
        that with 404, which looks like a broken password but is not. Any
        authenticated resource is a truthful check - devices is the cheapest.
        """
        self.get("/api/devices")
        return True

    def devices(self):
        return self.get("/api/devices") or []

    def positions(self):
        return self.get("/api/positions") or []

    def create_device(self, name, unique_id, category, attributes=None, native=None):
        body = {"name": name, "uniqueId": unique_id, "category": category,
                "attributes": attributes or {}}
        # contact / phone / model are real Device columns in Traccar.
        body.update({k: v for k, v in (native or {}).items() if v})
        return self.post("/api/devices", body)

    def update_device(self, device):
        return self.put(f"/api/devices/{device['id']}", device)

    def register_user(self, name, email, password):
        """Unauthenticated POST - only works while web.registration is true and
        creates the very first (administrator) account."""
        return self.post("/api/users",
                         {"name": name, "email": email, "password": password},
                         auth=False)


# --------------------------------------------------------------------------
def read_password(password_file=None):
    pw = os.environ.get("TRACCAR_PASSWORD")
    if pw:
        return pw
    path = password_file or os.environ.get("TRACCAR_PASSWORD_FILE")
    if path and os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    return None


def add_common_args(ap):
    ap.add_argument("--url", default=None, help="Traccar base URL (default $TRACCAR_URL)")
    ap.add_argument("--user", default=None, help="admin email (default $TRACCAR_USER)")
    ap.add_argument("--password-file", default=None,
                    help="file holding the admin password (default $TRACCAR_PASSWORD_FILE)")
    ap.add_argument("--units", default=None, help=f"units.json (default {DEFAULT_UNITS})")
    return ap


def client_from_args(args, require_password=True):
    load_dotenv()
    url = args.url or os.environ.get("TRACCAR_URL") or "http://127.0.0.1:7093"
    user = args.user or os.environ.get("TRACCAR_USER") or "admin999@999.local"
    pw = read_password(getattr(args, "password_file", None))
    if require_password and not pw:
        sys.exit("No password. Set TRACCAR_PASSWORD, or point TRACCAR_PASSWORD_FILE / "
                 "--password-file at the file holding it (it_vm: /etc/orchestrix/traccar.pw).")
    return Traccar(url, user, pw)


def load_units_config(path=None):
    path = os.path.abspath(path or os.environ.get("FEEDER_UNITS") or DEFAULT_UNITS)
    if not os.path.isfile(path):
        sys.exit(f"units file not found: {path}")
    with open(path, "r", encoding="utf-8") as fh:
        return path, json.load(fh)


# Colour-free status glyphs so this reads fine in a journal or a Windows console.
OK, BAD, INFO = "[ ok ]", "[FAIL]", "[ .. ]"
