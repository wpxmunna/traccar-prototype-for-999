#!/usr/bin/env python3
"""Tests for the feeder's route maths.  python3 -m unittest discover feeder"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import feeder  # noqa: E402

UNITS_JSON = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          os.pardir, "config", "units.json")


class TestGeometry(unittest.TestCase):
    def test_dist_km_known_pair(self):
        # Motijheel -> Farmgate, roughly 5 km apart.
        d = feeder.dist_km((23.7104, 90.4074), (23.7509, 90.3935))
        self.assertAlmostEqual(d, 4.7, delta=0.6)

    def test_dist_km_identical_points_is_zero(self):
        self.assertEqual(feeder.dist_km((23.71, 90.40), (23.71, 90.40)), 0.0)

    def test_bearing_cardinals(self):
        self.assertAlmostEqual(feeder.bearing_deg((0, 0), (1, 0)), 0.0, places=3)     # N
        self.assertAlmostEqual(feeder.bearing_deg((0, 0), (0, 1)), 90.0, places=3)    # E
        self.assertAlmostEqual(feeder.bearing_deg((1, 0), (0, 0)), 180.0, places=3)   # S
        self.assertAlmostEqual(feeder.bearing_deg((0, 1), (0, 0)), 270.0, places=3)   # W


class TestNormalizeRoute(unittest.TestCase):
    def test_open_route_is_closed(self):
        r = feeder.normalize_route([[1, 1], [2, 2], [3, 3]])
        self.assertEqual(r[0], r[-1])
        self.assertEqual(len(r), 4)

    def test_already_closed_route_untouched(self):
        r = feeder.normalize_route([[1, 1], [2, 2], [3, 3], [1, 1]])
        self.assertEqual(len(r), 4)
        self.assertEqual(r[0], r[-1])

    def test_consecutive_duplicates_dropped(self):
        r = feeder.normalize_route([[1, 1], [1, 1], [2, 2], [2, 2]])
        self.assertEqual(r, [(1.0, 1.0), (2.0, 2.0), (1.0, 1.0)])

    def test_single_point_route_allowed(self):
        self.assertEqual(feeder.normalize_route([[23.7, 90.4]]), [(23.7, 90.4)])

    def test_empty_route_rejected(self):
        with self.assertRaises(ValueError):
            feeder.normalize_route([])

    def test_bad_waypoint_rejected(self):
        with self.assertRaises(ValueError):
            feeder.normalize_route([[23.7]])


class TestUnit(unittest.TestCase):
    def spec(self, **kw):
        base = {"uniqueId": "t-1", "speedKmh": 60,
                "route": [[23.70, 90.40], [23.71, 90.40], [23.71, 90.41]]}
        base.update(kw)
        return base

    def test_open_route_wraps_without_teleport(self):
        """The original bug: an open route walked off the end of the point list."""
        u = feeder.Unit(self.spec(), jitter_deg=0)
        prev = u.position()[:2]
        max_jump = 0.0
        # Two full laps, small steps.
        for _ in range(int(u.loop_seconds * 2)):
            u.advance(1.0)
            cur = u.position()[:2]
            max_jump = max(max_jump, feeder.dist_km(prev, cur))
            prev = cur
        # 60 km/h * 1 s = 16.7 m; nothing may ever exceed a single step.
        self.assertLess(max_jump, 0.030, "position teleported across the loop seam")

    def test_returns_to_start_after_one_lap(self):
        u = feeder.Unit(self.spec(), jitter_deg=0)
        start = u.position()[:2]
        u.advance(u.loop_seconds)
        self.assertLess(feeder.dist_km(start, u.position()[:2]), 0.001)

    def test_distance_covered_matches_speed(self):
        u = feeder.Unit(self.spec(speedKmh=50), jitter_deg=0)
        covered = 0.0
        prev = u.position()[:2]
        for _ in range(3600):            # one hour in 1 s steps
            u.advance(1.0)
            cur = u.position()[:2]
            covered += feeder.dist_km(prev, cur)
            prev = cur
        self.assertAlmostEqual(covered, 50.0, delta=0.5)

    def test_big_step_crossing_many_segments(self):
        u = feeder.Unit(self.spec(speedKmh=500), jitter_deg=0)
        u.advance(600.0)                 # ~83 km, many laps in one go
        lat, lon, _ = u.position()
        self.assertTrue(23.69 < lat < 23.72 and 90.39 < lon < 90.42)

    def test_stationary_unit_never_moves(self):
        u = feeder.Unit(self.spec(route=[[23.7, 90.4]]), jitter_deg=0)
        self.assertTrue(u.stationary)
        u.advance(1000.0)
        self.assertEqual(u.position()[:2], (23.7, 90.4))

    def test_zero_speed_is_stationary(self):
        u = feeder.Unit(self.spec(speedKmh=0), jitter_deg=0)
        self.assertTrue(u.stationary)

    def test_jitter_stays_small(self):
        u = feeder.Unit(self.spec(), jitter_deg=1e-4)
        lat, lon, _ = u.position()
        self.assertLess(abs(lat - 23.70), 0.0002)


class TestSender(unittest.TestCase):
    def test_dry_run_builds_a_position_without_network(self):
        u = feeder.Unit({"uniqueId": "moto-201", "speedKmh": 37,
                         "route": [[23.80, 90.36], [23.79, 90.35]]}, jitter_deg=0)
        s = feeder.Sender("http://127.0.0.1:1/", dry_run=True)
        lat, lon, bearing = u.position()
        self.assertTrue(s.send(u, lat, lon, bearing, now=1700000000))
        self.assertEqual(u.sent, 1)

    def test_unreachable_ingest_is_survivable(self):
        u = feeder.Unit({"uniqueId": "x", "speedKmh": 10,
                         "route": [[23.8, 90.36], [23.79, 90.35]]}, jitter_deg=0)
        s = feeder.Sender("http://127.0.0.1:9/", timeout=0.2)
        self.assertFalse(s.send(u, 23.8, 90.36, 0))
        self.assertEqual(u.failed, 1)


class TestLostSignalUnits(unittest.TestCase):
    def spec(self, **kw):
        base = {"uniqueId": "dark-1", "speedKmh": 40, "signal": "lost",
                "route": [[23.74, 90.37], [23.73, 90.38], [23.75, 90.38]]}
        base.update(kw)
        return base

    def test_lost_flag_parsed(self):
        self.assertTrue(feeder.Unit(self.spec(), jitter_deg=0).is_lost)

    def test_units_are_live_by_default(self):
        u = feeder.Unit(self.spec(signal=None), jitter_deg=0)
        self.assertFalse(u.is_lost)

    def test_signal_value_is_case_insensitive(self):
        self.assertTrue(feeder.Unit(self.spec(signal="LOST"), jitter_deg=0).is_lost)

    def test_park_at_scatters_along_route(self):
        a = feeder.Unit(self.spec(), jitter_deg=0)
        b = feeder.Unit(self.spec(), jitter_deg=0)
        a.park_at(0.25)
        b.park_at(0.75)
        self.assertGreater(feeder.dist_km(a.position()[:2], b.position()[:2]), 0.2)

    def test_park_at_stays_on_the_route(self):
        u = feeder.Unit(self.spec(), jitter_deg=0)
        for f in (0.0, 0.1, 0.5, 0.9, 1.5):
            u.park_at(f)
            lat, lon, _ = u.position()
            self.assertTrue(23.72 < lat < 23.76 and 90.36 < lon < 90.39)

    def test_park_at_does_not_move_a_parked_unit(self):
        u = feeder.Unit(self.spec(route=[[23.74, 90.37]]), jitter_deg=0)
        u.park_at(0.5)
        self.assertEqual(u.position()[:2], (23.74, 90.37))


class TestShippedConfig(unittest.TestCase):
    def test_units_json_loads_and_is_sane(self):
        units, tick = feeder.load_units(os.path.abspath(UNITS_JSON))
        self.assertGreaterEqual(len(units), 20, "fleet too small to fill the map")
        self.assertEqual(tick, 2.0)
        for u in units:
            self.assertFalse(u.stationary, f"{u.unique_id} would not move")
            self.assertGreater(u.total_km, 0.5)
            # Every waypoint must land inside greater Dhaka.
            for lat, lon in u.route:
                self.assertTrue(23.6 < lat < 24.0, f"{u.unique_id} lat {lat}")
                self.assertTrue(90.2 < lon < 90.6, f"{u.unique_id} lon {lon}")

    def test_lap_times_are_demo_friendly(self):
        units, _ = feeder.load_units(os.path.abspath(UNITS_JSON))
        for u in units:
            self.assertLess(u.loop_seconds, 40 * 60,
                            f"{u.unique_id} takes too long to lap for a live demo")

    def test_unique_ids_match_seed_config(self):
        with open(os.path.abspath(UNITS_JSON), encoding="utf-8") as fh:
            cfg = json.load(fh)
        ids = [u["uniqueId"] for u in cfg["units"]]
        self.assertEqual(len(ids), len(set(ids)))

    def test_demo_has_both_live_and_dark_units(self):
        """The demo must show the monitoring story, not just green dots."""
        units, _ = feeder.load_units(os.path.abspath(UNITS_JSON))
        live = [u for u in units if not u.is_lost]
        dark = [u for u in units if u.is_lost]
        self.assertGreaterEqual(len(live), 3, "too few moving units")
        self.assertGreaterEqual(len(dark), 1, "no NO SIGNAL unit to show")
        self.assertGreater(len(live), len(dark) * 2, "most of the fleet should be live")

    def test_every_unit_has_an_area(self):
        """The dashboard's area search reads this straight off the device."""
        with open(os.path.abspath(UNITS_JSON), encoding="utf-8") as fh:
            cfg = json.load(fh)
        units = [u for u in cfg["units"] if u.get("uniqueId")]
        missing = [u["uniqueId"] for u in units if not u.get("area", "").strip()]
        self.assertEqual(missing, [], f"units with no area: {missing}")
        areas = {u["area"] for u in units}
        self.assertGreaterEqual(len(areas), 10,
                                "areas too coarse to be worth searching")

    def test_every_unit_has_operational_details(self):
        """The dashboard's detail sheet renders these straight off the device."""
        with open(os.path.abspath(UNITS_JSON), encoding="utf-8") as fh:
            cfg = json.load(fh)
        units = [u for u in cfg["units"] if u.get("uniqueId")]
        for field in ("callsign", "incharge", "phone", "station", "shift", "crew"):
            missing = [u["uniqueId"] for u in units if not str(u.get(field, "")).strip()]
            self.assertEqual(missing, [], f"units with no {field}: {missing}")

    def test_phones_are_synthetic_and_well_formed(self):
        """Demo data must never carry a number that could reach a real person."""
        with open(os.path.abspath(UNITS_JSON), encoding="utf-8") as fh:
            cfg = json.load(fh)
        phones = [u["phone"] for u in cfg["units"] if u.get("uniqueId")]
        self.assertEqual(len(phones), len(set(phones)), "duplicate phone numbers")
        # Every demo number is +8801700000NNN, where NNN is the unit number.
        for p in phones:
            self.assertRegex(p, r"^\+8801\d{9}$", f"not a BD mobile format: {p}")
            self.assertTrue(p.startswith("+8801700000"),
                            f"{p} is outside the reserved synthetic block")

    def test_callsigns_unique_and_match_category(self):
        with open(os.path.abspath(UNITS_JSON), encoding="utf-8") as fh:
            cfg = json.load(fh)
        units = [u for u in cfg["units"] if u.get("uniqueId")]
        signs = [u["callsign"] for u in units]
        self.assertEqual(len(signs), len(set(signs)), "duplicate call signs")
        prefix = {"car": "ALPHA", "motorcycle": "BRAVO", "person": "CHARLIE"}
        for u in units:
            want = prefix.get(u["category"])
            if want:
                self.assertTrue(u["callsign"].startswith(want),
                                f"{u['uniqueId']} is a {u['category']} but "
                                f"call sign is {u['callsign']}")

    def test_vehicles_have_a_plate_and_foot_units_do_not(self):
        with open(os.path.abspath(UNITS_JSON), encoding="utf-8") as fh:
            cfg = json.load(fh)
        for u in cfg["units"]:
            if not u.get("uniqueId"):
                continue
            if u["category"] == "person":
                self.assertEqual(u.get("plate", ""), "",
                                 f"{u['uniqueId']} is on foot but has a plate")
            else:
                self.assertTrue(u.get("plate"), f"{u['uniqueId']} has no plate")

    def test_fleet_has_a_mix_of_resource_types(self):
        with open(os.path.abspath(UNITS_JSON), encoding="utf-8") as fh:
            cfg = json.load(fh)
        cats = [u["category"] for u in cfg["units"] if u.get("uniqueId")]
        for want in ("car", "motorcycle", "person"):
            self.assertGreaterEqual(cats.count(want), 3,
                                    f"only {cats.count(want)} of category {want}")

    def test_fleet_is_spread_across_the_city(self):
        """A fuller map means real coverage, not 20 units on one street."""
        units, _ = feeder.load_units(os.path.abspath(UNITS_JSON))
        lats = [u.route[0][0] for u in units]
        lons = [u.route[0][1] for u in units]
        self.assertGreater(max(lats) - min(lats), 0.10, "no north-south spread")
        self.assertGreater(max(lons) - min(lons), 0.08, "no east-west spread")

    def test_no_two_units_start_on_the_same_spot(self):
        units, _ = feeder.load_units(os.path.abspath(UNITS_JSON))
        for i, a in enumerate(units):
            for b in units[i + 1:]:
                if feeder.dist_km(a.route[0], b.route[0]) < 0.05:
                    # Shared start points are fine only for a foot officer
                    # working the same landmark as a vehicle.
                    self.assertNotEqual(a.speed_kmh, b.speed_kmh,
                                        f"{a.unique_id} and {b.unique_id} overlap exactly")

    def test_one_tick_of_traffic_is_sane(self):
        """23 units x 1 GET per tick must stay well inside the tick budget."""
        units, tick = feeder.load_units(os.path.abspath(UNITS_JSON))
        live = [u for u in units if not u.is_lost]
        self.assertLess(len(live) / tick, 30.0,
                        "more than 30 requests/second at this tick rate")


if __name__ == "__main__":
    unittest.main(verbosity=2)
