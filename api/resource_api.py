#!/usr/bin/env python3
"""Resource API for the Police Mobile Resources Tracker prototype.

Exposes the spec's canonical `Resource` model (spec section 4) over HTTP so the
"Add resource" frontend has something real to talk to, and so the SAME records
back the live tracking map.

    python3 api/resource_api.py            # http://127.0.0.1:7086

WHERE THE DATA LIVES
There is no second database. Traccar is the store:

    spec field            Traccar
    --------------------  -----------------------------------------------
    id                    device.uniqueId      (stable business key)
    label                 attributes.callsign, else device.name
    type                  attributes.resourceType, else derived from category
    meta.*                device.contact / phone / model + attributes
    location.lat/lng      latest position for the device
    location.division..   resolved from the coordinate (bdgeo, spec 8.2)
    status                attributes.status, else derived from device.status
    addedAt               attributes.addedAt

That means the 23 seeded mock units show up through this API immediately, with
no migration, and anything added through it appears on the live map within one
feeder tick.

ENDPOINTS
    GET    /api/health
    GET    /api/resources                list, spec shape
    POST   /api/resources                add one
    GET    /api/resources/{id}
    PATCH  /api/resources/{id}           partial update
    DELETE /api/resources/{id}
    GET    /api/geo/tree                 divisions + districts + upazilas
    GET    /api/geo/divisions
    GET    /api/geo/districts?division=3
    GET    /api/geo/upazilas?district=18
    POST   /api/geo/resolve   {lat,lng}          -> admin names  (spec 8.2)
    POST   /api/geo/parse     {text}             -> coordinates  (spec 7.2)
    POST   /api/geo/expand    {url}              -> short link   (spec 7.4)

Standard library only.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(_HERE, os.pardir, "scripts"))

from bdgeo import (BD_BBOX, OUTSIDE_MESSAGE, geo,                # noqa: E402
                   haversine_km, in_bangladesh)
from locationparse import expand_short_link, parse_location      # noqa: E402
from traccar_client import (Traccar, TraccarError, load_dotenv,  # noqa: E402
                            read_password)

# 'object' is ours, not the spec's: a point on the map that a patrol gets
# assigned to (a guarded building, a checkpost, an incident scene). It is
# static like 'location', but it can own an assignment and a patrol path.
RESOURCE_TYPES = ("location", "object", "mobile_person", "mobile_vehicle")
STATIC_TYPES = ("location", "object")
STATUSES = ("available", "on_duty", "offline")

# Which Traccar category to use when the frontend adds a resource.
CATEGORY_FOR = {
    "mobile_person": "person",
    "location": "default",
    "object": "default",
    "Patrol car": "car", "Motorcycle": "motorcycle", "Van": "van", "APC": "truck",
}

ID_PREFIX = {"location": "loc", "object": "obj",
             "mobile_person": "per", "mobile_vehicle": "veh"}


# How close a unit must get to its object to count as arrived. The feeder's
# jitter is about 11 m, so anything under ~40 m would flap.
ARRIVED_M = 60.0


def remaining_along_path(lat, lng, path):
    """Metres still to drive along `path`, from the point nearest the unit.

    Straight-line distance flatters the ETA whenever the route bends, so walk
    the polyline instead: find the segment the unit is on, then add up what is
    left of that segment plus every segment after it.

    Planar approximation - over a few km in Dhaka the error is centimetres.
    """
    if not path or len(path) < 2:
        return None
    kx = 111320.0 * math.cos(math.radians(lat))     # metres per degree lng
    ky = 110574.0                                   # metres per degree lat
    px, py = lng * kx, lat * ky
    best_d2, best_rest = None, 0.0

    seg = []
    for i in range(len(path) - 1):
        ax, ay = path[i][1] * kx, path[i][0] * ky
        bx, by = path[i + 1][1] * kx, path[i + 1][0] * ky
        seg.append((ax, ay, bx, by, math.hypot(bx - ax, by - ay)))
    tail = [0.0] * (len(seg) + 1)                   # length after segment i
    for i in range(len(seg) - 1, -1, -1):
        tail[i] = tail[i + 1] + seg[i][4]

    for i, (ax, ay, bx, by, ln) in enumerate(seg):
        if ln == 0:
            continue
        t = max(0.0, min(1.0, ((px - ax) * (bx - ax) + (py - ay) * (by - ay)) / ln ** 2))
        qx, qy = ax + t * (bx - ax), ay + t * (by - ay)
        d2 = (px - qx) ** 2 + (py - qy) ** 2
        if best_d2 is None or d2 < best_d2:
            best_d2 = d2
            best_rest = (1.0 - t) * ln + tail[i + 1]
    return round(best_rest) if best_d2 is not None else None


def line_route(path, once=True):
    """Turn a drawn line into a route the feeder can drive.

    once=True (a dispatch): the line is left OPEN and the feeder is told to
    stop at the far end. The unit drives to the scene and holds there.

    once=False (a standing patrol beat): the feeder drives a CLOSED ring, so an
    open line A-B-C would jump C->A every lap. Mirroring to A-B-C-B gives a
    ring whose traversal is exactly the drawn line, out and back.
    """
    pts = []
    for p in path:
        pt = [round(float(p[0]), 6), round(float(p[1]), 6)]
        if not pts or pt != pts[-1]:
            pts.append(pt)
    if len(pts) < 2 or once:
        return pts
    return pts + [list(p) for p in reversed(pts[1:-1])]

# Mock movement for resources added through the API. A `location` never moves;
# a vehicle patrols a wider loop than a foot officer.
#   (loop radius km, speed km/h, waypoints)
PATROL = {
    "mobile_vehicle": (1.1, 40, 5),
    "mobile_person": (0.35, 5, 4),
}
PATROL_BY_VEHICLE = {          # refine by what it actually is
    "Motorcycle": (0.9, 35, 5),
    "Van": (1.2, 35, 5),
    "APC": (1.0, 30, 4),
}


def patrol_loop(lat, lng, radius_km, points, seed):
    """A closed loop of waypoints around a dropped pin.

    Deliberately a geometric loop, not a road-following route: real routing
    needs an OSRM/Valhalla instance, which is well outside a prototype. The
    unit will therefore cut corners across blocks. Kept small (under ~1.2 km)
    so it reads as local patrolling rather than driving through a river.
    The seed is the unit id, so the same resource always gets the same beat.
    """
    rnd = random.Random(seed)
    dlat = radius_km / 110.574
    dlng = radius_km / (111.320 * max(0.2, math.cos(math.radians(lat))))
    out = []
    for i in range(max(3, points)):
        a = 2 * math.pi * i / max(3, points) + rnd.uniform(-0.22, 0.22)
        r = rnd.uniform(0.65, 1.0)
        out.append([round(lat + dlat * r * math.sin(a), 6),
                    round(lng + dlng * r * math.cos(a), 6)])
    return out


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def audit(action, rid, detail=""):
    """Every write goes in the journal.

    Added after 13 devices vanished and there was no record of who removed
    them - the API kept no log, so it could not be ruled in or out. Reads stay
    silent; writes are rare and worth the line.
    """
    print(f"[audit] {now_iso()} {action} {rid}"
          + (f" {detail}" if detail else ""), flush=True)


# --------------------------------------------------------------------------
# mapping: Traccar device (+ position) <-> spec Resource
# --------------------------------------------------------------------------
def derive_type(dev):
    attrs = dev.get("attributes") or {}
    t = attrs.get("resourceType")
    if t in RESOURCE_TYPES:
        return t
    if attrs.get("static"):
        return "location"
    return "mobile_person" if dev.get("category") == "person" else "mobile_vehicle"


def parse_path(raw):
    """Patrol paths are stored as a JSON string in a device attribute -
    Traccar's attribute typing is happier with a string than a nested list."""
    if not raw:
        return None
    if isinstance(raw, list):
        return raw
    try:
        v = json.loads(raw)
        return v if isinstance(v, list) and len(v) >= 2 else None
    except (ValueError, TypeError):
        return None


def derive_assignment(dev):
    attrs = dev.get("attributes") or {}
    obj, veh = attrs.get("assignedObject"), attrs.get("assignedVehicle")
    if not (obj or veh):
        return None
    return {
        "objectId": obj or dev.get("uniqueId"),
        "vehicleId": veh or dev.get("uniqueId"),
        "path": parse_path(attrs.get("patrolPath")),
        "assignedAt": attrs.get("assignedAt"),
    }


def derive_status(dev):
    attrs = dev.get("attributes") or {}
    if attrs.get("status") in STATUSES:
        return attrs["status"]
    if attrs.get("static"):
        return "available"
    # Traccar walks online -> unknown -> offline. Anything not online is lost.
    return "on_duty" if dev.get("status") == "online" else "offline"


def build_meta(dev, rtype):
    attrs = dev.get("attributes") or {}
    common = {k: str(attrs[k]) for k in
              ("station", "shift", "crew", "area", "callsign", "category", "rank",
               "badge", "driver", "vehicleType", "placeName")
              if attrs.get(k) not in (None, "")}
    if dev.get("name"):
        common.setdefault("name", dev["name"])
    if rtype == "mobile_vehicle":
        # Don't echo the model back when it is just the vehicle type again.
        if dev.get("model") and dev["model"] != attrs.get("vehicleType"):
            common.setdefault("vehicleModel", dev["model"])
        if attrs.get("plate"):
            common.setdefault("registration", str(attrs["plate"]))
        if dev.get("contact"):
            common.setdefault("driver", dev["contact"])
        if dev.get("phone"):
            common.setdefault("mobile", dev["phone"])
    elif rtype == "mobile_person":
        if dev.get("contact"):
            common.setdefault("personName", dev["contact"])
        if dev.get("phone"):
            common.setdefault("mobile", dev["phone"])
    return common


def to_resource(dev, pos, resolver):
    rtype = derive_type(dev)
    attrs = dev.get("attributes") or {}
    location = None
    if pos:
        lat, lng = round(pos["latitude"], 6), round(pos["longitude"], 6)
        src = attrs.get("locationSource")
        if src not in ("map_pin", "paste", "admin_browse"):
            src = "admin_browse" if attrs.get("upazila") else "map_pin"
        if attrs.get("upazila"):
            admin = {"division": attrs.get("division"),
                     "district": attrs.get("district"),
                     "upazila": attrs.get("upazila")}
            approx = False
        else:
            r = resolver.resolve(lat, lng)
            admin = {k: r[k] for k in ("division", "district", "upazila")}
            approx = True
        location = {"lat": lat, "lng": lng, **admin, "source": src, "approx": approx}
        if attrs.get("locationRaw"):
            location["raw"] = attrs["locationRaw"]
    return {
        "id": dev["uniqueId"],
        "traccarId": dev["id"],
        "type": rtype,
        "label": attrs.get("callsign") or dev.get("name") or dev["uniqueId"],
        "meta": build_meta(dev, rtype),
        "location": location,
        "status": derive_status(dev),
        "assignment": derive_assignment(dev),
        "addedAt": attrs.get("addedAt"),
        "live": {
            "speedKmh": round(pos["speed"] * 1.852, 1) if pos else None,
            "course": pos.get("course") if pos else None,
            "lastUpdate": dev.get("lastUpdate"),
        },
    }


# --------------------------------------------------------------------------
class Api:
    def __init__(self, traccar, ingest, dynamic_path=None):
        self.tc = traccar
        self.ingest = ingest.rstrip("/")
        self.geo = geo()
        self.dynamic_path = dynamic_path
        self._lock = threading.Lock()

    # -- mock movement for API-created resources ---------------------------
    def _read_dynamic(self):
        try:
            with open(self.dynamic_path, encoding="utf-8") as fh:
                cfg = json.load(fh)
        except (OSError, ValueError):
            cfg = {}
        return [u for u in cfg.get("units", []) if u.get("uniqueId")]

    def _write_dynamic(self, units):
        """Atomic replace - the feeder may read this file at any moment."""
        payload = {
            "_comment": [
                "Generated by api/resource_api.py. DO NOT EDIT BY HAND.",
                "Resources added through the API get a synthetic patrol loop so",
                "they move like the seeded fleet instead of going silent.",
                "The feeder hot-reloads this file; config/units.json always wins",
                "on a duplicate uniqueId.",
            ],
            "units": units,
        }
        d = os.path.dirname(self.dynamic_path) or "."
        os.makedirs(d, exist_ok=True)
        tmp = self.dynamic_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        os.replace(tmp, self.dynamic_path)
        try:
            os.chmod(self.dynamic_path, 0o644)   # the feeder runs as another user
        except OSError:
            pass

    def set_movement(self, unique_id, rtype, lat, lng, meta, enabled=True):
        """Give a resource a patrol loop, or take it away. Returns a summary."""
        if not self.dynamic_path:
            return None
        with self._lock:
            units = [u for u in self._read_dynamic() if u["uniqueId"] != unique_id]
            info = None
            if enabled and rtype in PATROL:
                radius, speed, pts = PATROL[rtype]
                if rtype == "mobile_vehicle":
                    radius, speed, pts = PATROL_BY_VEHICLE.get(
                        meta.get("vehicleType", ""), (radius, speed, pts))
                # An assigned patrol drives the line that was drawn for it.
                # Only fall back to the generated loop when there is no line.
                drawn = parse_path(meta.get("patrolPath"))
                if drawn:
                    # A dispatch: drive the line once and hold at the scene.
                    route = line_route(drawn, once=True)
                    mode = "dispatch"
                else:
                    route = patrol_loop(lat, lng, radius, pts, unique_id)
                    mode = "loop"
                units.append({
                    "uniqueId": unique_id,
                    "name": meta.get("name") or unique_id,
                    "area": meta.get("area", ""),
                    "category": ("person" if rtype == "mobile_person"
                                 else CATEGORY_FOR.get(meta.get("vehicleType"), "car")),
                    "speedKmh": speed,
                    "enabled": True,
                    # A generated loop must never clobber a hand-tuned route in
                    # units.json. An ASSIGNED beat is different: the operator
                    # deliberately drew it, so it takes precedence.
                    "override": mode == "dispatch",
                    "stopAtEnd": mode == "dispatch",
                    "route": route,
                })
                info = {"mode": mode, "speedKmh": speed, "waypoints": len(route)}
                if mode == "loop":
                    info["loopRadiusKm"] = radius
            try:
                self._write_dynamic(units)
            except OSError as e:
                # Do not fail silently: a resource that exists but never moves
                # looks like a broken save. Tell the caller and the log.
                print(f"[warn] could not write {self.dynamic_path}: {e}", flush=True)
                return {"error": f"movement not started: {self.dynamic_path} "
                                 f"is not writable ({e.strerror}). If this "
                                 f"service is under ProtectSystem=strict it "
                                 f"needs ReadWritePaths for that directory."}
            return info

    # -- reads -------------------------------------------------------------
    def _fleet(self):
        devices = self.tc.devices()
        positions = {p["deviceId"]: p for p in self.tc.positions()}
        return devices, positions

    @staticmethod
    def _annotate(resources):
        """Fill in each assignment's live state.

        Derived from where the two actually are, rather than tracked in a
        background job: there is one source of truth (the positions) and
        nothing to get out of step if a service restarts.
        """
        pos = {r["id"]: (r["location"] or {}) for r in resources}
        for r in resources:
            a = r.get("assignment")
            if not a:
                continue
            here = pos.get(a["vehicleId"]) or {}
            there = pos.get(a["objectId"]) or {}
            if here.get("lat") is None or there.get("lat") is None:
                a["state"], a["distanceM"] = "en_route", None
                continue
            d = haversine_km(here["lat"], here["lng"],
                             there["lat"], there["lng"]) * 1000
            a["distanceM"] = round(d)
            # Near the object AND stopped. Distance alone would flip to
            # "on scene" while the unit is still covering the last few metres,
            # and "arrived" should mean it has actually pulled up.
            veh = next((x for x in resources if x["id"] == a["vehicleId"]), None)
            speed = ((veh or {}).get("live") or {}).get("speedKmh") or 0
            a["state"] = ("on_scene" if d <= ARRIVED_M and speed < 1
                          else "en_route")

            # How much road is left, and how long that takes at current speed.
            rest = remaining_along_path(here["lat"], here["lng"], a.get("path"))
            a["remainingM"] = 0 if a["state"] == "on_scene" else (
                rest if rest is not None else a["distanceM"])
            if a["state"] == "on_scene":
                a["etaSeconds"] = 0
            elif speed >= 1 and a["remainingM"] is not None:
                a["etaSeconds"] = round(a["remainingM"] / (speed * 1000 / 3600))
            else:
                a["etaSeconds"] = None      # stopped short: no honest estimate
        return resources

    def list_resources(self, qs):
        devices, positions = self._fleet()
        out = self._annotate(
            [to_resource(d, positions.get(d["id"]), self.geo) for d in devices])
        want = (qs.get("type") or [None])[0]
        if want:
            out = [r for r in out if r["type"] == want]
        status = (qs.get("status") or [None])[0]
        if status:
            out = [r for r in out if r["status"] == status]
        q = (qs.get("q") or [None])[0]
        if q:
            ql = q.lower()
            out = [r for r in out
                   if ql in json.dumps(r, ensure_ascii=False).lower()]
        return {"count": len(out), "resources": out}

    def get_resource(self, rid):
        devices, positions = self._fleet()
        dev = next((d for d in devices if d["uniqueId"] == rid), None)
        if not dev:
            return None
        # Annotate against the whole fleet - the assignment's state depends on
        # the OTHER end's position too.
        allr = self._annotate(
            [to_resource(d, positions.get(d["id"]), self.geo) for d in devices])
        return next((r for r in allr if r["id"] == rid), None)

    # -- writes ------------------------------------------------------------
    def _next_id(self, rtype, devices):
        pre = ID_PREFIX[rtype]
        used = set()
        for d in devices:
            m = re.match(rf"^{pre}-(\d+)$", d["uniqueId"])
            if m:
                used.add(int(m.group(1)))
        n = 1
        while n in used:
            n += 1
        return f"{pre}-{n:03d}"

    def _plant_position(self, unique_id, lat, lng):
        """Give a brand-new resource a position so it appears on the map at once.

        Same OsmAnd ingest the feeder uses. A mobile unit's real feed will
        overwrite this within one tick; a static location keeps it forever.
        """
        q = urllib.parse.urlencode({
            "id": unique_id, "lat": f"{lat:.6f}", "lon": f"{lng:.6f}",
            "speed": "0", "bearing": "0",
        })
        with urllib.request.urlopen(f"{self.ingest}/?{q}", timeout=10) as r:
            r.read()

    def create_resource(self, body):
        errors = []
        rtype = body.get("type")
        if rtype not in RESOURCE_TYPES:
            errors.append(f"type must be one of {', '.join(RESOURCE_TYPES)}")
        label = (body.get("label") or "").strip()
        if not label:
            errors.append("label is required")

        loc = body.get("location") or {}
        try:
            lat, lng = float(loc["lat"]), float(loc["lng"])
        except (KeyError, TypeError, ValueError):
            lat = lng = None
            errors.append("location.lat and location.lng are required numbers")
        if errors:
            return 400, {"error": "Validation failed", "details": errors}

        # Spec section 4 - the one hard validation rule, with its exact wording.
        if not in_bangladesh(lat, lng):
            return 422, {"error": OUTSIDE_MESSAGE, "field": "location", "bbox": BD_BBOX}

        devices = self.tc.devices()
        unique_id = (body.get("id") or "").strip() or self._next_id(rtype, devices)
        if any(d["uniqueId"] == unique_id for d in devices):
            return 409, {"error": f"A resource with id '{unique_id}' already exists."}

        meta = {str(k): str(v) for k, v in (body.get("meta") or {}).items()
                if v not in (None, "")}
        source = loc.get("source") if loc.get("source") in (
            "map_pin", "paste", "admin_browse") else "map_pin"

        attrs = {"resourceType": rtype, "callsign": label,
                 "addedAt": now_iso(), "locationSource": source}
        if loc.get("raw"):
            attrs["locationRaw"] = str(loc["raw"])[:400]
        if body.get("status") in STATUSES:
            attrs["status"] = body["status"]
        if rtype in STATIC_TYPES:
            attrs["static"] = True
        # Browse gave us the admin names outright - keep them, they are exact.
        if source == "admin_browse":
            for k in ("division", "district", "upazila"):
                if loc.get(k):
                    attrs[k] = loc[k]
        # Normalise on write so a resource added through the API is stored
        # exactly like the seeded fleet - otherwise `registration` goes in under
        # its own key and build_meta, which reads `plate`, silently drops it.
        ALIAS = {"registration": "plate"}
        for k, v in meta.items():
            if k in ("driver", "personName", "mobile", "vehicleModel"):
                continue           # these have real Traccar columns, set below
            attrs[ALIAS.get(k, k)] = v

        category = (CATEGORY_FOR.get(meta.get("vehicleType"))
                    or CATEGORY_FOR.get(rtype)
                    or "default")
        native = {
            "contact": meta.get("driver") or meta.get("personName") or "",
            "phone": meta.get("mobile") or "",
            "model": meta.get("vehicleModel") or meta.get("vehicleType") or "",
        }
        name = meta.get("name") or meta.get("placeName") or label

        try:
            dev = self.tc.create_device(name, unique_id, category, attrs, native)
            audit("CREATE", unique_id, f"type={rtype} label={label!r} "
                                       f"at={lat:.5f},{lng:.5f}")
        except TraccarError as e:
            return 502, {"error": f"Traccar rejected the device: {e}"}

        try:
            self._plant_position(unique_id, lat, lng)
        except Exception as e:                                  # noqa: BLE001
            # The device exists; say so rather than pretending it all worked.
            return 201, {"warning": f"Resource created but its initial position "
                                    f"could not be planted: {e}",
                         "resource": self.get_resource(unique_id) or {"id": unique_id}}

        # Mock movement. Without this a new mobile unit sits on its drop point
        # and Traccar marks it offline after status.timeout - which looks like
        # the save failed. `autoMove: false` opts out.
        movement = None
        if body.get("autoMove", True):
            movement = self.set_movement(unique_id, rtype, lat, lng, meta)

        for _ in range(10):                 # let Traccar store the position
            r = self.get_resource(unique_id)
            if r and r.get("location"):
                return 201, {"resource": r, "movement": movement}
            time.sleep(0.2)
        return 201, {"resource": self.get_resource(unique_id) or {"id": unique_id},
                     "movement": movement}

    def patch_resource(self, rid, body):
        devices = self.tc.devices()
        dev = next((d for d in devices if d["uniqueId"] == rid), None)
        if not dev:
            return 404, {"error": f"No resource with id '{rid}'."}
        attrs = dict(dev.get("attributes") or {})

        if body.get("label"):
            attrs["callsign"] = str(body["label"])
        if body.get("status"):
            if body["status"] not in STATUSES:
                return 400, {"error": f"status must be one of {', '.join(STATUSES)}"}
            attrs["status"] = body["status"]
        for k, v in (body.get("meta") or {}).items():
            attrs[str(k)] = str(v)

        loc = body.get("location") or {}
        move = None
        if "lat" in loc and "lng" in loc:
            try:
                lat, lng = float(loc["lat"]), float(loc["lng"])
            except (TypeError, ValueError):
                return 400, {"error": "location.lat and location.lng must be numbers"}
            if not in_bangladesh(lat, lng):
                return 422, {"error": OUTSIDE_MESSAGE, "field": "location"}
            move = (lat, lng)
            src = loc.get("source")
            attrs["locationSource"] = src if src in (
                "map_pin", "paste", "admin_browse") else "map_pin"
            # Dragging the pin after browsing invalidates the exact admin names
            # (spec 7.3) - drop them so the coordinate re-resolves.
            if attrs["locationSource"] != "admin_browse":
                for k in ("division", "district", "upazila"):
                    attrs.pop(k, None)
            else:
                for k in ("division", "district", "upazila"):
                    if loc.get(k):
                        attrs[k] = loc[k]

        dev["attributes"] = attrs
        try:
            self.tc.update_device(dev)
            audit("UPDATE", rid, f"moved={bool(move)}")
        except TraccarError as e:
            return 502, {"error": f"Traccar rejected the update: {e}"}
        if move:
            try:
                self._plant_position(rid, *move)
                time.sleep(0.4)
            except Exception as e:                              # noqa: BLE001
                return 200, {"warning": f"Updated, but the new position could "
                                        f"not be planted: {e}",
                             "resource": self.get_resource(rid)}
        after = self.get_resource(rid)

        # Movement: re-centre the loop if it moved, or turn it on/off if the
        # caller said so. Only ever touches resources WE generated a route for -
        # the curated fleet in units.json is never rewritten from here.
        generated = any(u["uniqueId"] == rid for u in self._read_dynamic())
        wants = body.get("autoMove")
        if generated or wants is not None:
            here = (after or {}).get("location") or {}
            lat = move[0] if move else here.get("lat")
            lng = move[1] if move else here.get("lng")
            if lat is not None and lng is not None:
                enabled = generated if wants is None else bool(wants)
                self.set_movement(rid, derive_type(dev), lat, lng,
                                  {k: str(v) for k, v in attrs.items()},
                                  enabled=enabled)
        return 200, {"resource": after}

    # -- assignment: a patrol vehicle works a line for an object -----------
    def assign(self, object_id, body):
        devices = self.tc.devices()
        by_uid = {d["uniqueId"]: d for d in devices}
        obj = by_uid.get(object_id)
        if not obj:
            return 404, {"error": f"No resource with id '{object_id}'."}
        if derive_type(obj) not in STATIC_TYPES:
            return 400, {"error": f"'{object_id}' is a {derive_type(obj)}. "
                                  f"Assign patrols to an object or location."}

        vid = (body.get("vehicleId") or "").strip()
        veh = by_uid.get(vid)
        if not veh:
            return 404, {"error": f"No resource with id '{vid}'."}
        vtype = derive_type(veh)
        if vtype not in PATROL:
            return 400, {"error": f"'{vid}' is a {vtype}; only a mobile "
                                  f"resource can be assigned to patrol."}

        # The path is what the user drew. If they drew nothing, run a beat
        # between the vehicle and the object - still a line, not a loop.
        path = body.get("path")
        if not path:
            pos = {p["deviceId"]: p for p in self.tc.positions()}
            here = pos.get(veh["id"])
            there = pos.get(obj["id"])
            if not (here and there):
                return 400, {"error": "No path given and one of the two has no "
                                      "position yet - draw the patrol line."}
            path = [[here["latitude"], here["longitude"]],
                    [there["latitude"], there["longitude"]]]
        try:
            path = [[float(p[0]), float(p[1])] for p in path]
        except (TypeError, ValueError, IndexError):
            return 400, {"error": "path must be a list of [lat, lng] pairs."}
        if len(path) < 2:
            return 400, {"error": "A patrol line needs at least two points."}
        outside = [p for p in path if not in_bangladesh(p[0], p[1])]
        if outside:
            return 422, {"error": OUTSIDE_MESSAGE, "field": "path"}

        stamp = now_iso()
        vattrs = dict(veh.get("attributes") or {})
        vattrs.update({"assignedObject": object_id,
                       "patrolPath": json.dumps([[round(a, 6), round(b, 6)]
                                                 for a, b in path]),
                       "assignedAt": stamp})
        veh["attributes"] = vattrs
        oattrs = dict(obj.get("attributes") or {})
        oattrs.update({"assignedVehicle": vid, "assignedAt": stamp})
        obj["attributes"] = oattrs
        try:
            self.tc.update_device(veh)
            self.tc.update_device(obj)
        except TraccarError as e:
            return 502, {"error": f"Traccar rejected the assignment: {e}"}

        moved = self.set_movement(vid, vtype, path[0][0], path[0][1],
                                  {k: str(v) for k, v in vattrs.items()})
        audit("ASSIGN", vid, f"-> {object_id} path={len(path)}pts")
        return 200, {"assignment": {"objectId": object_id, "vehicleId": vid,
                                    "path": path, "assignedAt": stamp},
                     "movement": moved,
                     "object": self.get_resource(object_id),
                     "vehicle": self.get_resource(vid)}

    def resolve(self, object_id):
        """Case closed: release the unit and send it back on patrol.

        Same mechanics as unassign - the point of the separate verb is that it
        reads correctly in the audit log and at the call centre.
        """
        code, payload = self.unassign(object_id)
        if code == 200:
            audit("RESOLVE", object_id, f"released {payload.get('vehicleId')}")
            payload["resolved"] = payload.pop("unassigned", object_id)
        return code, payload

    def unassign(self, object_id):
        devices = self.tc.devices()
        by_uid = {d["uniqueId"]: d for d in devices}
        obj = by_uid.get(object_id)
        if not obj:
            return 404, {"error": f"No resource with id '{object_id}'."}
        oattrs = dict(obj.get("attributes") or {})
        vid = oattrs.pop("assignedVehicle", None)
        oattrs.pop("assignedAt", None)
        obj["attributes"] = oattrs
        try:
            self.tc.update_device(obj)
        except TraccarError as e:
            return 502, {"error": f"Traccar rejected the update: {e}"}

        if vid and vid in by_uid:
            veh = by_uid[vid]
            vattrs = dict(veh.get("attributes") or {})
            for k in ("assignedObject", "patrolPath", "assignedAt"):
                vattrs.pop(k, None)
            veh["attributes"] = vattrs
            try:
                self.tc.update_device(veh)
            except TraccarError:
                pass
            # Back to a generated loop around wherever it is now.
            r = self.get_resource(vid) or {}
            loc = r.get("location") or {}
            if loc.get("lat") is not None:
                self.set_movement(vid, derive_type(veh), loc["lat"], loc["lng"],
                                  {k: str(v) for k, v in vattrs.items()})
        audit("UNASSIGN", object_id, f"was {vid}")
        return 200, {"unassigned": object_id, "vehicleId": vid,
                     "object": self.get_resource(object_id)}

    def delete_resource(self, rid):
        devices = self.tc.devices()
        dev = next((d for d in devices if d["uniqueId"] == rid), None)
        if not dev:
            return 404, {"error": f"No resource with id '{rid}'."}
        # Stop feeding it BEFORE removing the device, so the feeder is not
        # pushing positions for something that no longer exists. There is still
        # a window until the feeder next reloads (RELOAD_EVERY); its warn-once
        # logic keeps that to a single log line rather than one every 2s.
        self.set_movement(rid, derive_type(dev), 0, 0, {}, enabled=False)
        try:
            self.tc._request("DELETE", f"/api/devices/{dev['id']}")
            audit("DELETE", rid, f"traccarId={dev['id']}")
        except TraccarError as e:
            return 502, {"error": f"Traccar refused to delete it: {e}"}
        return 200, {"deleted": rid}


# --------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    api = None
    token = None
    cors = "*"
    quiet = True

    server_version = "resource-api/1.0"

    # -- plumbing ----------------------------------------------------------
    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors_headers()
        self.end_headers()
        self.wfile.write(body)

    def _cors_headers(self):
        if not self.cors:
            return
        self.send_header("Access-Control-Allow-Origin", self.cors)
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Allow-Methods",
                         "GET, POST, PATCH, DELETE, OPTIONS")
        self.send_header("Access-Control-Max-Age", "600")

    def _authorised(self):
        if not self.token:
            return True
        got = self.headers.get("Authorization", "")
        return got == f"Bearer {self.token}"

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return None

    def log_message(self, fmt, *a):
        if not self.quiet:
            super().log_message(fmt, *a)

    # -- routes ------------------------------------------------------------
    def do_OPTIONS(self):                                    # noqa: N802
        self.send_response(204)
        self._cors_headers()
        self.end_headers()

    def do_GET(self):                                        # noqa: N802
        path, _, query = self.path.partition("?")
        qs = urllib.parse.parse_qs(query)
        path = path.rstrip("/") or "/"

        if path in ("/", "/api", "/api/health"):
            try:
                self.api.tc.server()
                ok = True
            except Exception:                                # noqa: BLE001
                ok = False
            return self._send(200 if ok else 503, {
                "service": "resource-api", "traccar": "up" if ok else "unreachable",
                "endpoints": ["/api/resources", "/api/geo/tree", "/api/geo/resolve",
                              "/api/geo/parse", "/api/geo/expand"],
            })

        if not self._authorised():
            return self._send(401, {"error": "Missing or wrong bearer token."})

        g = self.api.geo
        if path == "/api/geo/tree":
            return self._send(200, g.tree())
        if path == "/api/geo/divisions":
            return self._send(200, {"divisions": g.divisions})
        if path == "/api/geo/districts":
            d = (qs.get("division") or [None])[0]
            return self._send(200, {"districts": g.districts_of(d) if d else g.districts})
        if path == "/api/geo/upazilas":
            d = (qs.get("district") or [None])[0]
            if not d:
                return self._send(400, {"error": "district query parameter required"})
            return self._send(200, {"upazilas": g.upazilas_of(d),
                                    "partialNote": g.partial_note})

        if path == "/api/resources":
            try:
                return self._send(200, self.api.list_resources(qs))
            except TraccarError as e:
                return self._send(502, {"error": str(e)})

        m = re.match(r"^/api/resources/([^/]+)$", path)
        if m:
            rid = urllib.parse.unquote(m.group(1))
            try:
                r = self.api.get_resource(rid)
            except TraccarError as e:
                return self._send(502, {"error": str(e)})
            return self._send(200, {"resource": r}) if r else \
                self._send(404, {"error": f"No resource with id '{rid}'."})

        return self._send(404, {"error": f"No such endpoint: {path}"})

    def do_POST(self):                                       # noqa: N802
        path = self.path.split("?")[0].rstrip("/") or "/"
        if not self._authorised():
            return self._send(401, {"error": "Missing or wrong bearer token."})
        body = self._body()
        if body is None:
            return self._send(400, {"error": "Body must be valid JSON."})

        if path == "/api/geo/resolve":
            try:
                lat, lng = float(body["lat"]), float(body["lng"])
            except (KeyError, TypeError, ValueError):
                return self._send(400, {"error": "lat and lng are required numbers"})
            if not in_bangladesh(lat, lng):
                return self._send(422, {"error": OUTSIDE_MESSAGE, "bbox": BD_BBOX})
            r = self.api.geo.resolve(lat, lng)
            return self._send(200, {"lat": round(lat, 6), "lng": round(lng, 6),
                                    **r, "approx": True})

        if path == "/api/geo/parse":
            res = parse_location(body.get("text", ""))
            if "shortLink" in res:
                return self._send(200, {
                    "shortLink": res["shortLink"],
                    "hint": "Short links need a server to expand them. "
                            "POST it to /api/geo/expand.",
                })
            if "error" in res:
                return self._send(422, res)
            if not in_bangladesh(res["lat"], res["lng"]):
                return self._send(422, {"error": OUTSIDE_MESSAGE, **res})
            res.update(self.api.geo.resolve(res["lat"], res["lng"]))
            res["approx"] = True
            return self._send(200, res)

        if path == "/api/geo/expand":
            res = expand_short_link(body.get("url", ""))
            if "error" in res:
                return self._send(422, res)
            if not in_bangladesh(res["lat"], res["lng"]):
                return self._send(422, {"error": OUTSIDE_MESSAGE, **res})
            res.update(self.api.geo.resolve(res["lat"], res["lng"]))
            res["approx"] = True
            return self._send(200, res)

        if path == "/api/resources":
            try:
                code, payload = self.api.create_resource(body)
            except TraccarError as e:
                code, payload = 502, {"error": str(e)}
            return self._send(code, payload)

        m = re.match(r"^/api/resources/([^/]+)/assign$", path)
        if m:
            try:
                code, payload = self.api.assign(
                    urllib.parse.unquote(m.group(1)), body)
            except TraccarError as e:
                code, payload = 502, {"error": str(e)}
            return self._send(code, payload)

        m = re.match(r"^/api/resources/([^/]+)/resolve$", path)
        if m:
            try:
                code, payload = self.api.resolve(urllib.parse.unquote(m.group(1)))
            except TraccarError as e:
                code, payload = 502, {"error": str(e)}
            return self._send(code, payload)

        return self._send(404, {"error": f"No such endpoint: {path}"})

    def do_PATCH(self):                                      # noqa: N802
        path = self.path.split("?")[0].rstrip("/")
        if not self._authorised():
            return self._send(401, {"error": "Missing or wrong bearer token."})
        m = re.match(r"^/api/resources/([^/]+)$", path)
        if not m:
            return self._send(404, {"error": f"No such endpoint: {path}"})
        body = self._body()
        if body is None:
            return self._send(400, {"error": "Body must be valid JSON."})
        code, payload = self.api.patch_resource(urllib.parse.unquote(m.group(1)), body)
        return self._send(code, payload)

    def do_DELETE(self):                                     # noqa: N802
        path = self.path.split("?")[0].rstrip("/")
        if not self._authorised():
            return self._send(401, {"error": "Missing or wrong bearer token."})
        m = re.match(r"^/api/resources/([^/]+)/assign$", path)
        if m:
            code, payload = self.api.unassign(urllib.parse.unquote(m.group(1)))
            return self._send(code, payload)
        m = re.match(r"^/api/resources/([^/]+)$", path)
        if not m:
            return self._send(404, {"error": f"No such endpoint: {path}"})
        code, payload = self.api.delete_resource(urllib.parse.unquote(m.group(1)))
        return self._send(code, payload)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bind", default=None, help="listen address (default $BIND_ADDR)")
    ap.add_argument("--port", type=int, default=None, help="listen port (default 7086)")
    ap.add_argument("--traccar", default=None, help="Traccar base URL")
    ap.add_argument("--ingest", default=None, help="Traccar OsmAnd ingest URL")
    ap.add_argument("--user", default=None)
    ap.add_argument("--password-file", default=None)
    ap.add_argument("--cors", default=None,
                    help="Access-Control-Allow-Origin value (default *)")
    ap.add_argument("--dynamic", default=None,
                    help="file the feeder reads for API-created units "
                         "(default $FEEDER_DYNAMIC)")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)

    load_dotenv()
    bind = args.bind or os.environ.get("BIND_ADDR") or "127.0.0.1"
    port = args.port or int(os.environ.get("RESOURCE_API_PORT", "7086"))
    traccar = args.traccar or os.environ.get("TRACCAR_URL") or "http://127.0.0.1:7093"
    ingest = args.ingest or os.environ.get("TRACCAR_INGEST") or "http://127.0.0.1:7094"
    user = args.user or os.environ.get("TRACCAR_USER") or "admin999@999.local"
    pw = read_password(args.password_file)
    if not pw:
        sys.exit("No password. Set TRACCAR_PASSWORD or TRACCAR_PASSWORD_FILE.")

    dynamic = (args.dynamic or os.environ.get("FEEDER_DYNAMIC")
               or "/opt/mobility-feeder/dynamic-units.json")
    Handler.api = Api(Traccar(traccar, user, pw), ingest, dynamic_path=dynamic)
    Handler.token = os.environ.get("RESOURCE_API_TOKEN") or None
    Handler.cors = args.cors or os.environ.get("RESOURCE_API_CORS", "*")
    Handler.quiet = not args.verbose

    # BIND_ADDR may be a comma-separated list, e.g.
    #   10.10.185.1,192.168.24.125
    # so the API answers on both the WireGuard address and the office LAN
    # without ever binding 0.0.0.0 (house rule). One listener per address.
    addrs = [a.strip() for a in str(bind).split(",") if a.strip()]
    servers, failed = [], []
    for a in addrs:
        try:
            servers.append((a, ThreadingHTTPServer((a, port), Handler)))
        except OSError as e:
            failed.append(f"{a}: {e}")
    if not servers:
        sys.exit("Could not bind any address:\n  " + "\n  ".join(failed))
    for f in failed:
        print(f"[warn] not listening on {f}")

    for a, s in servers:
        print(f"resource-api  http://{a}:{port}   -> traccar {traccar}")
    print(f"              auth: {'bearer token required' if Handler.token else 'open (private network)'}"
          f"   cors: {Handler.cors}")

    for _, s in servers[1:]:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        servers[0][1].serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
