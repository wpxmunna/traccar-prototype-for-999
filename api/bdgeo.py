#!/usr/bin/env python3
"""Bangladesh administrative lookup for the resource tracker (spec section 8).

Nearest-centroid resolution, not point-in-polygon. That is a deliberate
prototype shortcut, stated in spec 8.2: it will be wrong near boundaries, so
every result carries `approx` unless the user chose the area themselves.

Standard library only.
"""
from __future__ import annotations

import json
import math
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
GEO_PATH = os.environ.get("BD_GEO_FILE") or os.path.join(
    _HERE, os.pardir, "config", "bd-geo.json")

# Spec section 4: anything outside this box is rejected.
BD_BBOX = {"minLat": 20.5, "maxLat": 26.7, "minLng": 88.0, "maxLng": 92.7}
OUTSIDE_MESSAGE = "That point is outside Bangladesh. Check the coordinates."

# Spec 8.2 fallback ladder.
UPAZILA_MAX_KM = 25.0
DISTRICT_MAX_KM = 60.0


def haversine_km(lat1, lon1, lat2, lon2):
    r = math.pi / 180
    dlat = (lat2 - lat1) * r
    dlon = (lon2 - lon1) * r
    h = (math.sin(dlat / 2) ** 2
         + math.cos(lat1 * r) * math.cos(lat2 * r) * math.sin(dlon / 2) ** 2)
    return 6371.0 * 2 * math.asin(math.sqrt(min(1.0, h)))


class Geo:
    def __init__(self, path=None):
        with open(os.path.abspath(path or GEO_PATH), encoding="utf-8") as fh:
            raw = json.load(fh)
        self.partial_note = raw.get("partialNote", "")
        self.divisions = raw["divisions"]
        self.districts = raw["districts"]
        self.upazilas = raw["upazilas"]
        self._div = {d["id"]: d for d in self.divisions}
        self._dis = {d["id"]: d for d in self.districts}

    # -- browse ------------------------------------------------------------
    def districts_of(self, division_id):
        return [d for d in self.districts if d["division_id"] == str(division_id)]

    def upazilas_of(self, district_id):
        return [u for u in self.upazilas if u["district_id"] == str(district_id)]

    def tree(self):
        """Everything the Browse-by-area dropdowns need, in one call."""
        return {
            "partialNote": self.partial_note,
            "divisions": self.divisions,
            "districts": self.districts,
            "upazilas": self.upazilas,
            "districtsWithUpazilas": sorted({u["district_id"] for u in self.upazilas}),
        }

    def names_for_upazila(self, upazila_id):
        """Walk the parent chain - used by Browse, where nothing is approximate."""
        up = next((u for u in self.upazilas if u["id"] == str(upazila_id)), None)
        if not up:
            return None
        dis = self._dis.get(up["district_id"])
        div = self._div.get(dis["division_id"]) if dis else None
        return {
            "division": div["en"] if div else None,
            "district": dis["en"] if dis else None,
            "upazila": up["en"],
            "lat": up["lat"], "lng": up["lng"],
        }

    # -- reverse lookup ----------------------------------------------------
    def resolve(self, lat, lng):
        """Coordinate -> admin names by nearest centroid (spec 8.2).

        Returns division/district/upazila (any may be None) plus the distance
        to whatever matched, so callers can show how rough the guess is.
        """
        best_u, best_ud = None, float("inf")
        for u in self.upazilas:
            d = haversine_km(lat, lng, u["lat"], u["lng"])
            if d < best_ud:
                best_ud, best_u = d, u
        if best_u and best_ud <= UPAZILA_MAX_KM:
            dis = self._dis.get(best_u["district_id"])
            div = self._div.get(dis["division_id"]) if dis else None
            return {"division": div["en"] if div else None,
                    "district": dis["en"] if dis else None,
                    "upazila": best_u["en"],
                    "matchedOn": "upazila", "distanceKm": round(best_ud, 2)}

        best_d, best_dd = None, float("inf")
        for d_ in self.districts:
            d = haversine_km(lat, lng, d_["lat"], d_["lng"])
            if d < best_dd:
                best_dd, best_d = d, d_
        if best_d and best_dd <= DISTRICT_MAX_KM:
            div = self._div.get(best_d["division_id"])
            return {"division": div["en"] if div else None,
                    "district": best_d["en"], "upazila": None,
                    "matchedOn": "district", "distanceKm": round(best_dd, 2)}

        best_v, best_vd = None, float("inf")
        for v in self.divisions:
            d = haversine_km(lat, lng, v["lat"], v["lng"])
            if d < best_vd:
                best_vd, best_v = d, v
        if best_v:
            return {"division": best_v["en"], "district": None, "upazila": None,
                    "matchedOn": "division", "distanceKm": round(best_vd, 2)}

        return {"division": None, "district": None, "upazila": None,
                "matchedOn": None, "distanceKm": None}


def in_bangladesh(lat, lng):
    return (BD_BBOX["minLat"] <= lat <= BD_BBOX["maxLat"]
            and BD_BBOX["minLng"] <= lng <= BD_BBOX["maxLng"])


_geo = None


def geo():
    global _geo
    if _geo is None:
        _geo = Geo()
    return _geo
