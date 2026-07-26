#!/usr/bin/env python3
"""Create the fake patrol units in Traccar from config/units.json.

A "device" in Traccar is any tracked resource - a car, a motorcycle, a person.
The uniqueId is the key the feeder uses; the category picks the map icon.

Idempotent: run it as often as you like. Existing units are left alone unless
their name or category drifted from units.json, in which case they are updated.

    python3 scripts/seed_resources.py
    python3 scripts/seed_resources.py --dry-run
"""
from __future__ import annotations

import argparse
import os
import sys
import urllib.parse
import urllib.request

from traccar_client import (OK, BAD, INFO, TraccarError, add_common_args,
                            client_from_args, load_units_config)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                os.pardir, "feeder"))
import feeder as feeder_mod  # noqa: E402  (route maths, so we agree with it)

VALID_CATEGORIES = {
    "default", "animal", "bicycle", "boat", "bus", "car", "camper", "crane",
    "helicopter", "motorcycle", "offroad", "person", "pickup", "plane", "ship",
    "tractor", "train", "tram", "trolleybus", "truck", "van", "scooter",
}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    add_common_args(ap)
    ap.add_argument("--dry-run", action="store_true", help="show what would change")
    ap.add_argument("--ingest", default=None,
                    help="OsmAnd ingest URL, used to plant the last known "
                         "position of NO SIGNAL units (default $TRACCAR_INGEST)")
    args = ap.parse_args(argv)

    path, cfg = load_units_config(args.units)
    specs = cfg.get("units", [])
    if not specs:
        sys.exit(f"{BAD} no units in {path}")
    print(f"{INFO} {len(specs)} units defined in {path}")

    for s in specs:
        cat = s.get("category", "default")
        if cat not in VALID_CATEGORIES:
            print(f"{INFO} '{cat}' is not a stock Traccar icon category "
                  f"({s['uniqueId']}) - it will fall back to the default marker")

    tc = client_from_args(args)
    try:
        existing = {d["uniqueId"]: d for d in tc.devices()}
    except TraccarError as e:
        sys.exit(f"{BAD} {e}")

    created = updated = unchanged = 0
    for s in specs:
        uid, name = s["uniqueId"], s.get("name", s["uniqueId"])
        cat = s.get("category", "default")
        # Traccar's Device record already has contact / phone / model columns,
        # so the officer in charge, their number and the vehicle go in those -
        # they then show up in Traccar's own UI too, not just ours. Everything
        # with no native column (area, call sign, station, shift, crew, plate)
        # rides along in the free-form attributes.
        area = s.get("area", "")
        native = {
            "contact": s.get("incharge", ""),
            "phone": s.get("phone", ""),
            "model": s.get("model", ""),
        }
        want_attrs = {k: s[k] for k in ("callsign", "station", "shift", "crew", "plate")
                      if s.get(k) not in (None, "")}
        if area:
            want_attrs["area"] = area
        dev = existing.get(uid)
        if dev is None:
            if args.dry_run:
                print(f"{INFO} would create {uid:<14} {name}  [{area}]")
            else:
                try:
                    new = tc.create_device(name, uid, cat, want_attrs, native)
                    print(f"{OK} created  id={new['id']:<4} {uid:<14} {name}  [{area}]")
                except TraccarError as e:
                    print(f"{BAD} create {uid}: {e}")
                    continue
            created += 1
        else:
            attrs = dict(dev.get("attributes") or {})
            drift = (dev.get("name") != name
                     or dev.get("category") != cat
                     or any((dev.get(k) or "") != v for k, v in native.items())
                     or any(str(attrs.get(k, "")) != str(v) for k, v in want_attrs.items()))
            if drift:
                dev["name"], dev["category"] = name, cat
                dev.update(native)
                attrs.update(want_attrs)
                if not area:
                    attrs.pop("area", None)
                dev["attributes"] = attrs
                if args.dry_run:
                    print(f"{INFO} would update {uid:<14} -> {name} / {cat} / [{area}]")
                else:
                    try:
                        tc.update_device(dev)
                        print(f"{OK} updated  id={dev['id']:<4} {uid:<14} {name}  [{area}]")
                    except TraccarError as e:
                        print(f"{BAD} update {uid}: {e}")
                        continue
                updated += 1
            else:
                print(f"{OK} exists   id={dev['id']:<4} {uid:<14} {name}  [{area}]")
                unchanged += 1

    print(f"\n{INFO} created {created}, updated {updated}, unchanged {unchanged}")

    # ---- last known position for the deliberately dark units ---------------
    # These never appear in the feeder's stream. We plant one position each so
    # they render on the map at a plausible spot, and Traccar then ages them
    # into NO SIGNAL after status.timeout and leaves them there. Doing it here
    # (once, at seed time) rather than in the feeder means restarting the
    # feeder mid-demo cannot flash them back to green.
    dark = [s for s in specs
            if str(s.get("signal", "live")).lower() == "lost"
            and s.get("enabled", True)]
    if dark and not args.dry_run:
        ingest = (args.ingest or os.environ.get("TRACCAR_INGEST")
                  or "http://127.0.0.1:7094").rstrip("/")
        try:
            positioned = {p["deviceId"] for p in tc.positions()}
        except TraccarError:
            positioned = set()
        ids = {d["uniqueId"]: d["id"] for d in tc.devices()}
        print(f"\n{INFO} {len(dark)} units are marked NO SIGNAL")
        for i, s in enumerate(dark):
            uid = s["uniqueId"]
            if ids.get(uid) in positioned:
                print(f"{OK} {uid:<14} already has a last known position - left as is")
                continue
            unit = feeder_mod.Unit(s, jitter_deg=0)
            unit.park_at((i + 1) / (len(dark) + 1))   # scatter along its route
            lat, lon, bearing = unit.position()
            q = urllib.parse.urlencode({
                "id": uid, "lat": f"{lat:.6f}", "lon": f"{lon:.6f}",
                "speed": "0", "bearing": f"{bearing:.0f}",
            })
            try:
                with urllib.request.urlopen(f"{ingest}/?{q}", timeout=10) as r:
                    r.read()
                print(f"{OK} {uid:<14} last known position planted "
                      f"{lat:.5f},{lon:.5f} - goes NO SIGNAL in ~status.timeout")
            except Exception as e:                     # noqa: BLE001
                print(f"{BAD} {uid}: could not plant position via {ingest}: {e}")

    if not args.dry_run:
        devices = tc.devices()
        print(f"{OK} Traccar now knows {len(devices)} devices: "
              f"{', '.join(sorted(d['uniqueId'] for d in devices))}")
        print(f"{INFO} they show grey until the feeder starts pushing positions")
    return 0


if __name__ == "__main__":
    sys.exit(main())
