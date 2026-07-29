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

# When the demo fleet is considered to have been commissioned. A fixed date, not
# "now", so re-seeding a fresh database reproduces identical records.
SEEDED_AT = "2026-07-25T00:00:00+00:00"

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
    ap.add_argument("--prune", action="store_true",
                    help="also DELETE devices for units marked enabled=false. "
                         "Only ids listed in units.json are ever touched - "
                         "resources added through the API are never pruned.")
    ap.add_argument("--ingest", default=None,
                    help="OsmAnd ingest URL, used to plant the last known "
                         "position of NO SIGNAL units (default $TRACCAR_INGEST)")
    args = ap.parse_args(argv)

    path, cfg = load_units_config(args.units)
    all_specs = [s for s in cfg.get("units", []) if s.get("uniqueId")]
    # units.json documents enabled=false as "ignored entirely (no device, no
    # marker)" - so honour that here instead of creating a device that can
    # never report and just clutters the list.
    specs = [s for s in all_specs if s.get("enabled", True)]
    disabled = [s for s in all_specs if not s.get("enabled", True)]
    if not specs:
        sys.exit(f"{BAD} no enabled units in {path}")
    print(f"{INFO} {len(specs)} enabled units in {path}"
          + (f" ({len(disabled)} disabled)" if disabled else ""))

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
        # The resource API (spec section 4) requires addedAt on every resource.
        # Stamp it once, the first time a device is seen, and never touch it
        # again - re-running the seeder must not reset when a unit joined.
        want_attrs["resourceType"] = ("mobile_person" if cat == "person"
                                      else "mobile_vehicle")
        # NB: read from `existing`, not `dev` - `dev` is assigned further down,
        # so using it here would pick up the PREVIOUS unit's attributes.
        prior_attrs = (existing.get(uid) or {}).get("attributes") or {}
        want_attrs["addedAt"] = prior_attrs.get("addedAt") or SEEDED_AT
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

    # ---- retire units that were switched off in the config -----------------
    # Only ever touches ids that appear in units.json with enabled=false.
    # Devices added through the API are never in that file, so they can never
    # be pruned by accident.
    pruned = 0
    if disabled:
        names = ", ".join(s["uniqueId"] for s in disabled)
        if not args.prune:
            stale = [s["uniqueId"] for s in disabled if s["uniqueId"] in existing]
            print(f"{INFO} {len(disabled)} units disabled in the config: {names}")
            if stale:
                print(f"{INFO} {len(stale)} of them still exist in Traccar. "
                      f"Re-run with --prune to remove them.")
        else:
            for s in disabled:
                dev = existing.get(s["uniqueId"])
                if not dev:
                    continue
                if args.dry_run:
                    print(f"{INFO} would remove {s['uniqueId']} (disabled)")
                else:
                    try:
                        tc._request("DELETE", f"/api/devices/{dev['id']}")
                        print(f"{OK} removed   id={dev['id']:<4} {s['uniqueId']:<14} "
                              f"(disabled in config)")
                    except TraccarError as e:
                        print(f"{BAD} remove {s['uniqueId']}: {e}")
                        continue
                pruned += 1

    print(f"\n{INFO} created {created}, updated {updated}, unchanged {unchanged}"
          + (f", removed {pruned}" if pruned else ""))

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
