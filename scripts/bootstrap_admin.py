#!/usr/bin/env python3
"""Create the Traccar administrator account (step 2 of installTraccar).

The first account registered on a fresh Traccar becomes the administrator.
Doing it over REST instead of by hand keeps the demo reproducible.

The password is never printed to a shared terminal and never written to git:
it is generated (or taken from $TRACCAR_PASSWORD) and stored in the password
file - /etc/orchestrix/traccar.pw on it_vm, chmod 600.

    python3 scripts/bootstrap_admin.py --password-file /etc/orchestrix/traccar.pw
"""
from __future__ import annotations

import argparse
import os
import secrets
import stat
import string
import sys
import time

from traccar_client import (OK, BAD, INFO, Traccar, TraccarError, add_common_args,
                            load_dotenv, read_password)


def generate_password(n=20):
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(n))


def write_password_file(path, password):
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(password + "\n")
    try:                                  # no-op on Windows, matters on it_vm
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass


def wait_for_server(tc, seconds=120):
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            info = tc.server()
            if info:
                return info
        except Exception:      # noqa: BLE001 - anything means "not ready yet"
            pass
        time.sleep(2)
    return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    add_common_args(ap)
    ap.add_argument("--name", default=None, help="display name (default $TRACCAR_NAME)")
    ap.add_argument("--wait", type=int, default=120,
                    help="seconds to wait for Traccar to come up (default 120)")
    args = ap.parse_args(argv)

    load_dotenv()
    url = args.url or os.environ.get("TRACCAR_URL") or "http://127.0.0.1:7093"
    email = args.user or os.environ.get("TRACCAR_USER") or "admin999@999.local"
    name = args.name or os.environ.get("TRACCAR_NAME") or "admin999"
    pw_file = (args.password_file or os.environ.get("TRACCAR_PASSWORD_FILE")
               or os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               os.pardir, ".traccar.pw"))
    pw_file = os.path.abspath(pw_file)

    tc = Traccar(url, email, None)
    print(f"{INFO} waiting for {url} ...")
    info = wait_for_server(tc, args.wait)
    if not info:
        sys.exit(f"{BAD} Traccar did not answer on {url} within {args.wait}s. "
                 f"Check: docker compose ps / docker logs traccar")
    print(f"{OK} Traccar {info.get('version', '?')} is up")

    # Already provisioned? Then just confirm the stored password still works.
    existing = read_password(pw_file)
    if existing:
        tc.password = existing
        try:
            tc.check_login()
            print(f"{OK} admin '{email}' already exists and the stored password "
                  f"works - nothing to do")
            print(f"     password file: {pw_file}")
            return 0
        except TraccarError:
            print(f"{INFO} password file exists but does not authenticate; "
                  f"trying to register {email}")

    password = os.environ.get("TRACCAR_PASSWORD") or generate_password()
    try:
        user = tc.register_user(name, email, password)
    except TraccarError as e:
        sys.exit(f"{BAD} could not register {email}: {e}\n"
                 f"      If the account already exists, put its password in {pw_file} "
                 f"and re-run. To start over: docker compose down -v")

    # Persist BEFORE verifying. A generated password that exists in Traccar but
    # nowhere on disk locks us out of our own demo box; the only recovery is
    # wiping the database volume.
    write_password_file(pw_file, password)
    tc.password = password
    try:
        tc.check_login()
    except TraccarError as e:
        sys.exit(f"{BAD} registered {email} but cannot authenticate: {e}\n"
                 f"      The password IS saved in {pw_file} - try it in the web UI.")

    admin = user.get("administrator", False)
    print(f"{OK} created user id={user.get('id')} email={email} administrator={admin}")
    print(f"{OK} password written to {pw_file} (mode 600)")
    if not admin:
        print(f"{INFO} NOTE: this was not the first account, so it is NOT an admin. "
              f"Seeding devices may fail.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
