#!/usr/bin/env python3
"""mobility-feeder - streams fake patrol movement into Traccar (999 demo).

Each unit drives an endless loop over real Dhaka road waypoints. Every TICK
seconds we advance each unit along its route by its speed, interpolate the
position, add a little jitter, and push it to Traccar using the OsmAnd
protocol (one plain HTTP GET per unit per tick).

Python 3 standard library only - nothing to install.

Units come from config/units.json, the same file scripts/seed_resources.py
uses, so a unit is defined in exactly one place.

    ./feeder.py                       # run forever (what systemd does)
    ./feeder.py --dry-run --once      # print one tick, send nothing
    ./feeder.py --only patrol-101     # drive a single unit
    ./feeder.py --list                # show the fleet and route lengths
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

EARTH_RADIUS_KM = 6371.0

# Search order for units.json: --units, $FEEDER_UNITS, next to this file
# (repo layout), then the installed location on it_vm.
_HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_UNITS_PATHS = [
    os.path.join(_HERE, os.pardir, "config", "units.json"),
    "/opt/mobility-feeder/units.json",
]


# --------------------------------------------------------------------------
# geometry
# --------------------------------------------------------------------------
def dist_km(a, b):
    """Great-circle distance between two (lat, lon) points, in km."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (math.sin((lat2 - lat1) / 2) ** 2
         + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2)
    return EARTH_RADIUS_KM * 2 * math.asin(math.sqrt(min(1.0, h)))


def bearing_deg(a, b):
    """Initial compass bearing from a to b, in degrees (0 = north)."""
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    y = math.sin(lon2 - lon1) * math.cos(lat2)
    x = (math.cos(lat1) * math.sin(lat2)
         - math.sin(lat1) * math.cos(lat2) * math.cos(lon2 - lon1))
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def normalize_route(points):
    """Clean a raw route into a closed ring of at least one point.

    - drops consecutive duplicates (they would be zero-length segments)
    - closes the loop if the author did not repeat the first point at the end

    Closing here is what lets the unit wrap from the last waypoint back to the
    first without a teleport, no matter how the route was written in the JSON.
    """
    pts = []
    for p in points:
        if len(p) < 2:
            raise ValueError(f"waypoint needs [lat, lon], got {p!r}")
        pt = (float(p[0]), float(p[1]))
        if not pts or pt != pts[-1]:
            pts.append(pt)
    if not pts:
        raise ValueError("route has no waypoints")
    if len(pts) > 1 and pts[0] != pts[-1]:
        pts.append(pts[0])       # close the ring
    while len(pts) > 2 and pts[-1] == pts[-2]:
        pts.pop()
    return pts


# --------------------------------------------------------------------------
# a unit driving its loop
# --------------------------------------------------------------------------
class Unit:
    def __init__(self, spec, jitter_deg=1e-4):
        self.unique_id = str(spec["uniqueId"])
        self.name = spec.get("name", self.unique_id)
        self.speed_kmh = float(spec.get("speedKmh", 30))
        self.jitter = float(jitter_deg)
        # "live" (default) = streamed every tick.
        # "lost"           = never streamed. scripts/seed_resources.py plants a
        #                    single last known position; Traccar then ages it
        #                    into NO SIGNAL. That is what a control room really
        #                    sees when a vehicle drops off the network.
        # There is no "how stale" knob: Traccar stamps lastUpdate with its own
        # receive time and ignores a backdated `timestamp`, so the age shown is
        # simply the time since the demo was seeded.
        self.signal = str(spec.get("signal", "live")).lower()
        self.route = normalize_route(spec["route"])

        # Pre-compute the segments once: (from, to, length_km).
        self.segments = [
            (self.route[i], self.route[i + 1], dist_km(self.route[i], self.route[i + 1]))
            for i in range(len(self.route) - 1)
        ]
        self.total_km = sum(s[2] for s in self.segments)
        # A one-point route (or zero speed) is a valid unit that simply parks.
        self.stationary = not self.segments or self.total_km <= 0.0 or self.speed_kmh <= 0

        self.seg = 0
        self.done_km = 0.0
        self.sent = 0
        self.failed = 0

    def advance(self, dt):
        """Move the unit forward dt seconds along its route."""
        if self.stationary:
            return
        self.done_km += self.speed_kmh / 3600.0 * dt
        # Cross as many segment boundaries as the step covers. The modulo is
        # over the SEGMENT count, and self.segments is built from the closed
        # ring, so index wrap-around is always in range.
        while self.done_km >= self.segments[self.seg][2]:
            self.done_km -= self.segments[self.seg][2]
            self.seg = (self.seg + 1) % len(self.segments)

    def position(self):
        """Current (lat, lon, bearing) with jitter applied."""
        if self.stationary:
            lat, lon = self.route[0]
            bearing = 0.0
        else:
            a, b, seg_km = self.segments[self.seg]
            f = self.done_km / seg_km if seg_km else 0.0
            lat = a[0] + (b[0] - a[0]) * f
            lon = a[1] + (b[1] - a[1]) * f
            bearing = bearing_deg(a, b)
        if self.jitter:
            lat += random.uniform(-self.jitter, self.jitter)
            lon += random.uniform(-self.jitter, self.jitter)
        return lat, lon, bearing

    @property
    def is_lost(self):
        return self.signal == "lost"

    def park_at(self, fraction):
        """Place the unit somewhere along its route without any ticking.

        Used to scatter the dark units over their patrol areas so they do not
        all sit on their first waypoint.
        """
        if self.stationary:
            return
        target = self.total_km * (fraction % 1.0)
        for i, (_a, _b, seg_km) in enumerate(self.segments):
            if target <= seg_km:
                self.seg, self.done_km = i, target
                return
            target -= seg_km

    @property
    def loop_seconds(self):
        """How long one full lap takes - handy for --list."""
        if self.stationary:
            return float("inf")
        return self.total_km / self.speed_kmh * 3600.0


# --------------------------------------------------------------------------
# transport (OsmAnd protocol: one plain HTTP GET per unit per tick)
# --------------------------------------------------------------------------
class Sender:
    def __init__(self, ingest, timeout=5.0, dry_run=False, verbose=False):
        self.ingest = ingest.rstrip("/")
        self.timeout = timeout
        self.dry_run = dry_run
        self.verbose = verbose
        self._warned = set()

    def send(self, unit, lat, lon, bearing, now=None):
        query = urllib.parse.urlencode({
            "id": unit.unique_id,
            "lat": f"{lat:.6f}",
            "lon": f"{lon:.6f}",
            "speed": f"{unit.speed_kmh / 1.852:.1f}",   # OsmAnd wants knots
            "bearing": f"{bearing:.0f}",
            "timestamp": int(now if now is not None else time.time()),
            "accuracy": 5,
        })
        url = f"{self.ingest}/?{query}"
        if self.dry_run:
            print(f"[dry-run] {unit.unique_id} {lat:.6f},{lon:.6f} "
                  f"bearing={bearing:.0f} {unit.speed_kmh:.0f}km/h", flush=True)
            unit.sent += 1
            return True
        try:
            with urllib.request.urlopen(url, timeout=self.timeout) as r:
                r.read()
            unit.sent += 1
            self._warned.discard(unit.unique_id)
            if self.verbose:
                print(f"[ok] {unit.unique_id} {lat:.6f},{lon:.6f}", flush=True)
            return True
        except Exception as e:                      # noqa: BLE001 - keep feeding
            unit.failed += 1
            # Log the first failure per unit, then stay quiet until it recovers,
            # so a dead Traccar does not flood the journal every 2 seconds.
            if unit.unique_id not in self._warned:
                self._warned.add(unit.unique_id)
                print(f"[warn] {unit.unique_id}: {e} ({self.ingest})", flush=True)
            return False


# --------------------------------------------------------------------------
# config
# --------------------------------------------------------------------------
def find_units_file(explicit=None):
    candidates = []
    if explicit:
        candidates.append(explicit)
    if os.environ.get("FEEDER_UNITS"):
        candidates.append(os.environ["FEEDER_UNITS"])
    candidates.extend(DEFAULT_UNITS_PATHS)
    for c in candidates:
        c = os.path.abspath(c)
        if os.path.isfile(c):
            return c
    raise SystemExit("units.json not found - looked in:\n  "
                     + "\n  ".join(os.path.abspath(c) for c in candidates))


def load_units(path, only=None):
    with open(path, "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    defaults = cfg.get("defaults", {})
    jitter = float(defaults.get("jitterDeg", 1e-4))
    tick = float(defaults.get("tickSeconds", 2.0))

    units, seen = [], set()
    for spec in cfg.get("units", []):
        uid = str(spec["uniqueId"])
        if uid in seen:
            raise SystemExit(f"duplicate uniqueId in {path}: {uid}")
        seen.add(uid)
        if not spec.get("enabled", True):
            continue
        if only and uid not in only:
            continue
        units.append(Unit(spec, jitter_deg=jitter))
    if only:
        missing = sorted(set(only) - {u.unique_id for u in units})
        if missing:
            raise SystemExit(f"--only: no enabled unit named {', '.join(missing)}")
    if not units:
        raise SystemExit(f"no enabled units in {path}")
    return units, tick


# --------------------------------------------------------------------------
def main(argv=None):
    ap = argparse.ArgumentParser(description="Stream fake patrol movement into Traccar.")
    ap.add_argument("--units", help="path to units.json")
    ap.add_argument("--ingest", default=os.environ.get("TRACCAR_INGEST", "http://127.0.0.1:7094"),
                    help="Traccar OsmAnd ingest base URL")
    ap.add_argument("--tick", type=float, default=None, help="seconds between updates")
    ap.add_argument("--only", action="append", default=[], metavar="UNIQUE_ID",
                    help="drive only this unit (repeatable)")
    ap.add_argument("--once", action="store_true", help="send a single tick and exit")
    ap.add_argument("--dry-run", action="store_true", help="print positions, send nothing")
    ap.add_argument("--list", action="store_true", help="show the fleet and exit")
    ap.add_argument("--verbose", action="store_true", help="log every successful send")
    args = ap.parse_args(argv)

    path = find_units_file(args.units)
    units, tick = load_units(path, only=set(args.only) or None)
    if args.tick is not None:
        tick = args.tick
    if os.environ.get("FEEDER_TICK") and args.tick is None:
        tick = float(os.environ["FEEDER_TICK"])

    if args.list:
        print(f"{path}\n")
        print(f"{'uniqueId':<14}{'signal':>10}{'km/h':>6}{'route km':>10}{'lap':>10}  name")
        for u in units:
            lap = "parked" if u.stationary else f"{u.loop_seconds / 60:.1f} min"
            sig = "NO SIGNAL" if u.is_lost else "live"
            print(f"{u.unique_id:<14}{sig:>10}{u.speed_kmh:>6.0f}"
                  f"{u.total_km:>10.2f}{lap:>10}  {u.name}")
        return 0

    sender = Sender(args.ingest, dry_run=args.dry_run, verbose=args.verbose)
    running = {"go": True}

    def stop(signum, _frame):
        running["go"] = False
        print(f"[info] signal {signum}, shutting down", flush=True)

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, stop)
        except (ValueError, AttributeError):        # not on the main thread / Windows
            pass

    live = [u for u in units if not u.is_lost]
    lost = [u for u in units if u.is_lost]

    # Dark units are NEVER streamed here. Their last known position is planted
    # once by scripts/seed_resources.py and then simply ages in Traccar's
    # database. Sending them from the feeder would mean every
    # `systemctl restart mobility-feeder` flashes them green for a minute -
    # which is precisely the wrong thing to happen during a live demo.
    if not live:
        print("[warn] every unit is marked lost - nothing left to stream", flush=True)
        return 0

    print(f"feeding {len(live)} units -> {sender.ingest} every {tick}s "
          f"({', '.join(u.unique_id for u in live)})"
          + (f" | {len(lost)} dark: {', '.join(u.unique_id for u in lost)}" if lost else ""),
          flush=True)
    units = live

    last = None
    while running["go"]:
        t0 = time.time()
        if last is None:
            dt = tick                # first tick: assume a nominal step
        else:
            # Advance by real elapsed time so a slow network does not make the
            # fleet crawl; clamp so a suspended laptop does not teleport it.
            dt = min(max(t0 - last, 0.0), tick * 5)
        last = t0
        for u in units:
            u.advance(dt)
            lat, lon, bearing = u.position()
            sender.send(u, lat, lon, bearing, now=t0)
        if args.once:
            break
        slept = tick - (time.time() - t0)
        if slept > 0:
            time.sleep(slept)

    ok = sum(u.sent for u in units)
    bad = sum(u.failed for u in units)
    print(f"[info] stopped after {ok} positions sent, {bad} failed", flush=True)
    return 1 if (args.once and bad) else 0


if __name__ == "__main__":
    sys.exit(main())
