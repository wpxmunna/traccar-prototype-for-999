#!/usr/bin/env python3
"""Check the four 'Done when' conditions from the overview note.

  1. the web UI / REST API answers
  2. every unit in units.json exists as a device
  3. every enabled unit is online (green)
  4. markers actually move - positions sampled twice must differ

Exit code 0 = the demo is ready to show.

    python3 scripts/verify.py
    python3 scripts/verify.py --wait 8      # longer gap between position samples
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from datetime import datetime, timezone

from traccar_client import (OK, BAD, INFO, REPO, TraccarError, add_common_args,
                            client_from_args, load_units_config)

TRACCAR_XML = os.path.join(REPO, "config", "traccar.xml")


def status_timeout(default=60.0):
    """How long Traccar waits before calling a silent device 'unknown'.

    Read from our own config/traccar.xml so this never drifts from what the
    server is actually running.
    """
    try:
        with open(TRACCAR_XML, encoding="utf-8") as fh:
            m = re.search(r"key=['\"]status\.timeout['\"]\s*>\s*(\d+)", fh.read())
        return float(m.group(1)) if m else default
    except OSError:
        return default


def last_update_age(device):
    """Seconds since the device's lastUpdate, or None if it never reported."""
    raw = device.get("lastUpdate")
    if not raw:
        return None
    try:
        ts = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - ts).total_seconds()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    add_common_args(ap)
    ap.add_argument("--wait", type=float, default=6.0,
                    help="seconds between the two position samples (default 6)")
    args = ap.parse_args(argv)

    path, cfg = load_units_config(args.units)
    wanted = {u["uniqueId"]: u for u in cfg.get("units", [])
              if u.get("uniqueId")}
    enabled = {k: v for k, v in wanted.items() if v.get("enabled", True)}
    # Units deliberately marked dark: expected to be NOT online, but they must
    # still have a last known position or they would not appear on the map.
    dark = {k for k, v in enabled.items()
            if str(v.get("signal", "live")).lower() == "lost"}
    live = {k for k in enabled if k not in dark}
    tc = client_from_args(args)
    failures = []

    # 1 -------------------------------------------------------------------
    try:
        info = tc.server()
        print(f"{OK} 1/4 server up - Traccar {info.get('version', '?')} at {tc.base}")
    except TraccarError as e:
        print(f"{BAD} 1/4 server unreachable: {e}")
        return 1

    # 2 -------------------------------------------------------------------
    try:
        devices = tc.devices()
    except TraccarError as e:
        print(f"{BAD} 2/4 cannot list devices: {e}")
        return 1
    by_uid = {d["uniqueId"]: d for d in devices}
    # Only ENABLED units must exist. A unit switched off in units.json is meant
    # to be absent - that is how the fleet is trimmed when the map gets noisy.
    missing = sorted(set(enabled) - set(by_uid))
    lingering = sorted((set(wanted) - set(enabled)) & set(by_uid))
    if missing:
        print(f"{BAD} 2/4 missing devices: {', '.join(missing)} "
              f"- run scripts/seed_resources.py")
        failures.append("devices")
    else:
        print(f"{OK} 2/4 all {len(enabled)} enabled units exist as devices"
              + (f" ({len(wanted) - len(enabled)} held in reserve)"
                 if len(wanted) > len(enabled) else ""))
    if lingering:
        print(f"{INFO}     {len(lingering)} disabled unit(s) still in Traccar: "
              f"{', '.join(lingering)} - run seed_resources.py --prune to clear")

    # 3 -------------------------------------------------------------------
    offline = [uid for uid in live
               if by_uid.get(uid, {}).get("status") != "online"]
    # A dark unit reads 'online' for the first status.timeout seconds after its
    # last known position is planted - Traccar stamps lastUpdate with the server
    # receive time and ignores a backdated `timestamp`. That is a settling
    # window, not a fault; only flag it if it has outlived the timeout.
    timeout = status_timeout()
    wrongly_live, settling = [], []
    for uid in dark:
        if by_uid.get(uid, {}).get("status") != "online":
            continue
        age = last_update_age(by_uid[uid])
        (settling if age is not None and age < timeout else wrongly_live).append(uid)
    for uid in sorted(wanted):
        d = by_uid.get(uid)
        if not d:
            continue
        status = d.get("status", "unknown")
        if uid not in enabled:
            mark, note = OK, "  (disabled in units.json)"
        elif uid in dark:
            if uid in settling:
                mark, note = INFO, "  (settling -> NO SIGNAL shortly)"
            elif status == "online":
                mark, note = BAD, "  (expected NO SIGNAL)"
            else:
                mark, note = OK, "  (expected NO SIGNAL)"
        else:
            mark, note = (OK if status == "online" else BAD), ""
        print(f"      {mark} {uid:<14} {status:<8} last={d.get('lastUpdate') or '-'}{note}")
    if offline:
        # A silent OsmAnd device reads 'unknown' first and 'offline' only much
        # later, so every check here tests for NOT 'online' rather than for a
        # particular dead state.
        print(f"{BAD} 3/4 not online: {', '.join(sorted(offline))} - is the feeder running? "
              f"(journalctl -u mobility-feeder -n 20)")
        failures.append("status")
    elif wrongly_live:
        print(f"{BAD} 3/4 marked NO SIGNAL but still reporting after "
              f"{timeout:.0f}s: {', '.join(sorted(wrongly_live))} - is the feeder "
              f"streaming a unit it should not?")
        failures.append("status")
    else:
        msg = f"{OK} 3/4 {len(live)} units online (green)"
        if dark:
            settled = sorted(set(dark) - set(settling))
            if settled:
                msg += f", {len(settled)} showing NO SIGNAL as intended ({', '.join(settled)})"
            if settling:
                msg += (f"; {', '.join(sorted(settling))} planted <{timeout:.0f}s ago, "
                        f"will read NO SIGNAL shortly")
        print(msg)

    # 4 -------------------------------------------------------------------
    def sample():
        return {p["deviceId"]: (p["latitude"], p["longitude"]) for p in tc.positions()}

    id_to_uid = {d["id"]: d["uniqueId"] for d in devices}
    first = sample()
    print(f"{INFO} 4/4 sampling positions again in {args.wait:.0f}s ...")
    time.sleep(args.wait)
    second = sample()

    stuck, no_last_fix = [], []
    for dev_id, uid in id_to_uid.items():
        if uid not in enabled:
            continue
        a, b = first.get(dev_id), second.get(dev_id)
        if uid in dark:
            # Must NOT move, but must still have a last known position to draw.
            if a is None:
                no_last_fix.append(uid)
            continue
        if a is None or b is None:
            stuck.append(f"{uid} (no position)")
        elif a == b:
            stuck.append(f"{uid} (frozen at {a[0]:.5f},{a[1]:.5f})")
    if stuck:
        print(f"{BAD} 4/4 not moving: {', '.join(stuck)}")
        failures.append("movement")
    elif no_last_fix:
        print(f"{BAD} 4/4 dark units have no last known position, so they will "
              f"not appear on the map: {', '.join(sorted(no_last_fix))}")
        failures.append("movement")
    else:
        print(f"{OK} 4/4 all {len(live)} live units moved between the two samples"
              + (f"; {len(dark)} dark units holding their last known position"
                 if dark else ""))

    print()
    if failures:
        print(f"{BAD} demo NOT ready - failed: {', '.join(failures)}")
        return 1
    bind = os.environ.get("BIND_ADDR", "127.0.0.1")
    dash = os.environ.get("DASHBOARD_PORT", "7095")
    print(f"{OK} demo ready. Traccar UI {tc.base} | dashboard http://{bind}:{dash}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
