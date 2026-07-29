#!/usr/bin/env python3
"""Tests for the resource API's pure logic - parsing, geo, and the
Traccar <-> spec Resource mapping. No network, no running server.

    python3 -m unittest discover -s api -p 'test_*.py'
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bdgeo                     # noqa: E402
import locationparse as lp       # noqa: E402
import resource_api as api       # noqa: E402

GEO_JSON = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        os.pardir, "config", "bd-geo.json")


# --------------------------------------------------------------------------
class TestParse(unittest.TestCase):
    """Spec 7.2 - seven patterns, first match wins."""

    def assertPoint(self, text, lat, lng, pattern=None):
        r = lp.parse_location(text)
        self.assertIn("lat", r, f"{text!r} did not parse: {r}")
        self.assertAlmostEqual(r["lat"], lat, places=3, msg=text)
        self.assertAlmostEqual(r["lng"], lng, places=3, msg=text)
        if pattern:
            self.assertEqual(r["pattern"], pattern)

    def test_1_decimal_pair(self):
        self.assertPoint("23.7935, 90.3803", 23.7935, 90.3803, "decimal_pair")
        self.assertPoint("23.7935 90.3803", 23.7935, 90.3803, "decimal_pair")

    def test_2_hemisphere_suffix(self):
        self.assertPoint("23.7935N, 90.3803E", 23.7935, 90.3803, "decimal_hemisphere")

    def test_2_southern_western_go_negative(self):
        r = lp.parse_location("23.7935S, 90.3803W")
        self.assertLess(r["lat"], 0)
        self.assertLess(r["lng"], 0)

    def test_3_dms(self):
        self.assertPoint("23°47'36\"N 90°22'49\"E", 23.7933, 90.3803, "dms")

    def test_4_maps_url_q(self):
        self.assertPoint("https://maps.google.com/?q=23.7935,90.3803",
                         23.7935, 90.3803, "maps_url_query")

    def test_5_maps_url_at(self):
        self.assertPoint("https://www.google.com/maps/@23.7935,90.3803,15z",
                         23.7935, 90.3803, "maps_url_at")

    def test_6_maps_url_3d4d_wins_over_at(self):
        """A place URL carries BOTH; !3d/!4d is the actual place."""
        self.assertPoint(
            "https://www.google.com/maps/place/X/@23.9000,90.9000,17z/data=!3d23.7935!4d90.3803",
            23.7935, 90.3803, "maps_url_3d4d")

    def test_7_geo_uri(self):
        self.assertPoint("geo:23.7935,90.3803", 23.7935, 90.3803, "geo_uri")

    def test_short_link_is_flagged_not_parsed(self):
        r = lp.parse_location("https://maps.app.goo.gl/aBcD123")
        self.assertIn("shortLink", r)
        self.assertNotIn("lat", r)

    def test_garbage_gives_the_spec_message(self):
        r = lp.parse_location("where is the police station")
        self.assertEqual(r["error"], lp.NO_MATCH)

    def test_empty_input_never_crashes(self):
        for v in ("", "   ", None):
            self.assertIn("error", lp.parse_location(v))

    def test_expand_rejects_a_non_short_link_without_network(self):
        r = lp.expand_short_link("https://example.com/not-a-maps-link")
        self.assertIn("error", r)


# --------------------------------------------------------------------------
class TestGeo(unittest.TestCase):
    """Spec 8 - dataset shape and nearest-centroid resolution."""

    @classmethod
    def setUpClass(cls):
        cls.g = bdgeo.Geo(os.path.abspath(GEO_JSON))

    def test_all_eight_divisions(self):
        self.assertEqual(len(self.g.divisions), 8)

    def test_all_sixty_four_districts(self):
        self.assertEqual(len(self.g.districts), 64)

    def test_every_district_points_at_a_real_division(self):
        ids = {d["id"] for d in self.g.divisions}
        for d in self.g.districts:
            self.assertIn(d["division_id"], ids, d["en"])

    def test_every_upazila_points_at_a_real_district(self):
        ids = {d["id"] for d in self.g.districts}
        for u in self.g.upazilas:
            self.assertIn(u["district_id"], ids, u["en"])

    def test_every_entry_has_bangla_and_english(self):
        for row in self.g.divisions + self.g.districts + self.g.upazilas:
            self.assertTrue(row["en"].strip(), row)
            self.assertTrue(row["bn"].strip(), row)

    def test_every_coordinate_is_inside_bangladesh(self):
        for row in self.g.divisions + self.g.districts + self.g.upazilas:
            self.assertTrue(bdgeo.in_bangladesh(row["lat"], row["lng"]),
                            f"{row['en']} at {row['lat']},{row['lng']}")

    def test_ids_are_unique(self):
        for coll in (self.g.divisions, self.g.districts, self.g.upazilas):
            ids = [r["id"] for r in coll]
            self.assertEqual(len(ids), len(set(ids)))

    def test_the_spec_example_resolves(self):
        """Spec 12.2 - 23.7935, 90.3803 must give Dhaka > Dhaka > Kafrul."""
        r = self.g.resolve(23.7935, 90.3803)
        self.assertEqual(r["division"], "Dhaka")
        self.assertEqual(r["district"], "Dhaka")
        self.assertEqual(r["upazila"], "Kafrul")

    def test_resolution_falls_back_when_far_from_any_upazila(self):
        # Sylhet has no upazilas loaded, so it must fall back to a district.
        r = self.g.resolve(24.8949, 91.8687)
        self.assertIsNotNone(r["division"])
        self.assertIn(r["matchedOn"], ("district", "division"))

    def test_bbox_rejects_outside_points(self):
        self.assertFalse(bdgeo.in_bangladesh(48.8584, 2.2945))   # Paris
        self.assertFalse(bdgeo.in_bangladesh(28.6139, 77.2090))  # Delhi
        self.assertTrue(bdgeo.in_bangladesh(23.7935, 90.3803))

    def test_browse_gives_exact_names_without_reverse_lookup(self):
        kafrul = next(u for u in self.g.upazilas if u["en"] == "Kafrul")
        names = self.g.names_for_upazila(kafrul["id"])
        self.assertEqual((names["division"], names["district"], names["upazila"]),
                         ("Dhaka", "Dhaka", "Kafrul"))

    def test_partial_coverage_is_declared(self):
        self.assertTrue(self.g.partial_note.strip(),
                        "partial upazila coverage must be stated, spec 8.1")
        covered = {u["district_id"] for u in self.g.upazilas}
        self.assertEqual(covered, {"18", "10"}, "Dhaka and Chattogram only")


# --------------------------------------------------------------------------
class TestResourceMapping(unittest.TestCase):
    """Traccar device -> spec Resource (spec 4)."""

    def dev(self, **kw):
        base = {"id": 1, "uniqueId": "patrol-101", "name": "Patrol Car 101",
                "category": "car", "status": "online",
                "lastUpdate": "2026-07-27T07:00:00.000+00:00",
                "contact": "SI Rafiqul Islam", "phone": "+8801700000101",
                "model": "Toyota Hilux",
                "attributes": {"callsign": "ALPHA-101", "plate": "DM-GA-11-4501",
                               "station": "Motijheel PS", "addedAt": "2026-07-25T00:00:00+00:00"}}
        base.update(kw)
        return base

    def pos(self, lat=23.7935, lng=90.3803):
        return {"deviceId": 1, "latitude": lat, "longitude": lng,
                "speed": 24.3, "course": 315}

    def test_car_becomes_mobile_vehicle(self):
        self.assertEqual(api.derive_type(self.dev()), "mobile_vehicle")

    def test_person_becomes_mobile_person(self):
        self.assertEqual(api.derive_type(self.dev(category="person")), "mobile_person")

    def test_static_flag_becomes_location(self):
        d = self.dev(attributes={"static": True})
        self.assertEqual(api.derive_type(d), "location")

    def test_explicit_resource_type_wins(self):
        d = self.dev(attributes={"resourceType": "location"})
        self.assertEqual(api.derive_type(d), "location")

    def test_status_online_is_on_duty(self):
        self.assertEqual(api.derive_status(self.dev()), "on_duty")

    def test_anything_not_online_is_offline(self):
        """Traccar walks online -> unknown -> offline; both mean lost."""
        for s in ("unknown", "offline"):
            self.assertEqual(api.derive_status(self.dev(status=s)), "offline")

    def test_static_resources_are_available_even_when_traccar_says_unknown(self):
        d = self.dev(status="unknown", attributes={"static": True})
        self.assertEqual(api.derive_status(d), "available")

    def test_full_shape_has_every_spec_field(self):
        g = bdgeo.Geo(os.path.abspath(GEO_JSON))
        r = api.to_resource(self.dev(), self.pos(), g)
        for k in ("id", "type", "label", "meta", "location", "status", "addedAt"):
            self.assertIn(k, r)
        for k in ("lat", "lng", "division", "district", "upazila", "source"):
            self.assertIn(k, r["location"])

    def test_speed_is_converted_from_knots(self):
        g = bdgeo.Geo(os.path.abspath(GEO_JSON))
        r = api.to_resource(self.dev(), self.pos(), g)
        self.assertAlmostEqual(r["live"]["speedKmh"], 45.0, delta=0.2)

    def test_registration_survives_the_round_trip_key(self):
        """meta.registration is stored as the `plate` attribute; if those two
        ever drift the field silently disappears."""
        g = bdgeo.Geo(os.path.abspath(GEO_JSON))
        r = api.to_resource(self.dev(), self.pos(), g)
        self.assertEqual(r["meta"]["registration"], "DM-GA-11-4501")

    def test_no_position_yields_null_location_not_a_crash(self):
        g = bdgeo.Geo(os.path.abspath(GEO_JSON))
        r = api.to_resource(self.dev(), None, g)
        self.assertIsNone(r["location"])

    def test_browsed_admin_names_are_kept_and_not_marked_approx(self):
        g = bdgeo.Geo(os.path.abspath(GEO_JSON))
        d = self.dev(attributes={"division": "Dhaka", "district": "Dhaka",
                                 "upazila": "Kafrul",
                                 "locationSource": "admin_browse"})
        r = api.to_resource(d, self.pos(), g)
        self.assertFalse(r["location"]["approx"])
        self.assertEqual(r["location"]["source"], "admin_browse")

    def test_resolved_admin_names_are_marked_approx(self):
        g = bdgeo.Geo(os.path.abspath(GEO_JSON))
        r = api.to_resource(self.dev(), self.pos(), g)
        self.assertTrue(r["location"]["approx"])


# --------------------------------------------------------------------------
class TestPatrolLoop(unittest.TestCase):
    """Mock movement generated for API-created resources."""

    def test_loop_is_closed_enough_and_the_right_size(self):
        pts = api.patrol_loop(23.7935, 90.3803, 1.0, 5, "veh-001")
        self.assertEqual(len(pts), 5)
        for lat, lng in pts:
            d = bdgeo.haversine_km(23.7935, 90.3803, lat, lng)
            self.assertLess(d, 1.3, "waypoint further out than the requested radius")
            self.assertGreater(d, 0.3, "waypoint collapsed onto the centre")

    def test_loop_is_deterministic_per_unit(self):
        a = api.patrol_loop(23.79, 90.38, 1.0, 5, "veh-001")
        b = api.patrol_loop(23.79, 90.38, 1.0, 5, "veh-001")
        c = api.patrol_loop(23.79, 90.38, 1.0, 5, "veh-002")
        self.assertEqual(a, b, "same unit must always get the same beat")
        self.assertNotEqual(a, c, "different units should not overlap exactly")

    def test_every_waypoint_stays_inside_bangladesh(self):
        for lat, lng in api.patrol_loop(23.7935, 90.3803, 1.2, 6, "x"):
            self.assertTrue(bdgeo.in_bangladesh(lat, lng))

    def test_loop_survives_the_feeders_route_normaliser(self):
        """The generated route must be drivable by feeder.Unit."""
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        os.pardir, "feeder"))
        import feeder                                        # noqa: E402
        pts = api.patrol_loop(23.7935, 90.3803, 1.0, 5, "veh-001")
        u = feeder.Unit({"uniqueId": "veh-001", "speedKmh": 35, "route": pts},
                        jitter_deg=0)
        self.assertFalse(u.stationary)
        self.assertGreater(u.total_km, 0.5)
        start = u.position()[:2]
        u.advance(u.loop_seconds)          # exactly one lap
        self.assertLess(feeder.dist_km(start, u.position()[:2]), 0.01)

    def test_foot_officers_get_a_smaller_slower_beat(self):
        vr, vs, _ = api.PATROL["mobile_vehicle"]
        pr, ps, _ = api.PATROL["mobile_person"]
        self.assertLess(pr, vr)
        self.assertLess(ps, vs)

    def test_static_locations_get_no_movement(self):
        self.assertNotIn("location", api.PATROL)


class TestLineRoute(unittest.TestCase):
    """Line-wise movement: a drawn path becomes an out-and-back beat."""

    def test_a_dispatch_keeps_the_line_open(self):
        """The default is a dispatch: drive there once, stop. No mirroring -
        the feeder is told to hold at the far end instead."""
        r = api.line_route([[23.70, 90.40], [23.72, 90.42], [23.75, 90.45]])
        self.assertEqual(r, [[23.70, 90.40], [23.72, 90.42], [23.75, 90.45]])

    def test_a_standing_beat_is_mirrored(self):
        r = api.line_route([[23.70, 90.40], [23.72, 90.42], [23.75, 90.45]],
                           once=False)
        self.assertEqual(r, [[23.70, 90.40], [23.72, 90.42],
                             [23.75, 90.45], [23.72, 90.42]])

    def test_two_point_line_is_the_same_either_way(self):
        a = [[23.70, 90.40], [23.75, 90.45]]
        self.assertEqual(api.line_route(a), a)
        self.assertEqual(api.line_route(a, once=False), a)

    def test_consecutive_duplicates_are_dropped(self):
        r = api.line_route([[23.70, 90.40], [23.70, 90.40], [23.75, 90.45]])
        self.assertEqual(len(r), 2)

    def test_a_standing_beat_traverses_the_line_and_returns(self):
        """The unit must retrace the drawn line, not cut across from the far
        end back to the start."""
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        os.pardir, "feeder"))
        import feeder                                          # noqa: E402
        drawn = [[23.7300, 90.4100], [23.7400, 90.4150], [23.7500, 90.4100]]
        u = feeder.Unit({"uniqueId": "veh-line", "speedKmh": 40,
                         "route": api.line_route(drawn, once=False)}, jitter_deg=0)
        seen, prev = [], u.position()[:2]
        biggest = 0.0
        for _ in range(int(u.loop_seconds) + 2):
            u.advance(1.0)
            cur = u.position()[:2]
            biggest = max(biggest, feeder.dist_km(prev, cur))
            seen.append(cur)
            prev = cur
        # 40 km/h for 1 s is 11 m; no step may exceed that, which proves it
        # never teleports from the far end back to the start.
        self.assertLess(biggest, 0.02, "unit jumped instead of retracing the line")
        # And it must actually reach the far end.
        far = min(feeder.dist_km(p, (23.7500, 90.4100)) for p in seen)
        self.assertLess(far, 0.05, "never reached the end of the line")

    def test_path_round_trips_through_the_attribute_string(self):
        path = [[23.7, 90.4], [23.75, 90.45]]
        self.assertEqual(api.parse_path(json.dumps(path)), path)
        self.assertEqual(api.parse_path(path), path)
        self.assertIsNone(api.parse_path(None))
        self.assertIsNone(api.parse_path("not json"))
        self.assertIsNone(api.parse_path("[[1,2]]"), "a 1-point path is not a line")


class TestRemainingAlongPath(unittest.TestCase):
    """ETA is only honest if the distance follows the route, not the crow."""

    # An L: 1 km east, then 1 km north-ish. Straight-line end-to-end is much
    # shorter than the road, which is exactly the case that matters.
    L = [[23.7000, 90.4000], [23.7000, 90.4098], [23.7090, 90.4098]]

    def test_at_the_start_the_whole_path_is_left(self):
        r = api.remaining_along_path(23.7000, 90.4000, self.L)
        self.assertGreater(r, 1900)
        self.assertLess(r, 2100)

    def test_at_the_corner_only_the_second_leg_is_left(self):
        r = api.remaining_along_path(23.7000, 90.4098, self.L)
        self.assertGreater(r, 900)
        self.assertLess(r, 1100)

    def test_at_the_end_nothing_is_left(self):
        self.assertLess(api.remaining_along_path(23.7090, 90.4098, self.L), 30)

    def test_it_beats_straight_line_at_the_corner(self):
        """Straight-line from the corner to the end is ~1 km; so is the road
        here, but from the START the road is 2 km while the crow flies 1.35."""
        road = api.remaining_along_path(23.7000, 90.4000, self.L)
        crow = bdgeo.haversine_km(23.7000, 90.4000, 23.7090, 90.4098) * 1000
        self.assertGreater(road, crow * 1.3,
                           "route distance should exceed straight-line on a bend")

    def test_a_point_off_the_route_still_projects_onto_it(self):
        r = api.remaining_along_path(23.7005, 90.4050, self.L)   # 55 m north
        self.assertGreater(r, 1400)
        self.assertLess(r, 1700)

    def test_degenerate_paths_do_not_crash(self):
        self.assertIsNone(api.remaining_along_path(23.7, 90.4, None))
        self.assertIsNone(api.remaining_along_path(23.7, 90.4, [[23.7, 90.4]]))


class TestObjectsAndAssignment(unittest.TestCase):
    def test_object_is_a_known_type_and_is_static(self):
        self.assertIn("object", api.RESOURCE_TYPES)
        self.assertIn("object", api.STATIC_TYPES)
        self.assertNotIn("object", api.PATROL, "objects must never move")

    def test_object_devices_derive_correctly(self):
        d = {"id": 1, "uniqueId": "obj-001", "name": "Gate 3", "category": "default",
             "status": "unknown", "attributes": {"resourceType": "object",
                                                 "static": True}}
        self.assertEqual(api.derive_type(d), "object")
        self.assertEqual(api.derive_status(d), "available")

    def test_assignment_is_exposed_from_both_sides(self):
        veh = {"uniqueId": "veh-001", "attributes": {
            "assignedObject": "obj-001",
            "patrolPath": json.dumps([[23.7, 90.4], [23.75, 90.45]])}}
        obj = {"uniqueId": "obj-001", "attributes": {"assignedVehicle": "veh-001"}}
        a, b = api.derive_assignment(veh), api.derive_assignment(obj)
        self.assertEqual(a["objectId"], "obj-001")
        self.assertEqual(a["vehicleId"], "veh-001")
        self.assertEqual(len(a["path"]), 2)
        self.assertEqual(b["objectId"], "obj-001")
        self.assertEqual(b["vehicleId"], "veh-001")

    def test_unassigned_resources_report_no_assignment(self):
        self.assertIsNone(api.derive_assignment({"uniqueId": "x", "attributes": {}}))


class TestMockDataStillMaps(unittest.TestCase):
    """The seeded fleet must survive the mapping - spec asked for the API to
    match our existing mock data, so guard that it does."""

    def test_units_json_types_are_all_representable(self):
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         os.pardir, "config", "units.json")
        with open(os.path.abspath(p), encoding="utf-8") as fh:
            cfg = json.load(fh)
        for u in cfg["units"]:
            if not u.get("uniqueId"):
                continue
            fake = {"id": 1, "uniqueId": u["uniqueId"], "name": u["name"],
                    "category": u["category"], "status": "online",
                    "attributes": {"callsign": u.get("callsign", "")}}
            self.assertIn(api.derive_type(fake), api.RESOURCE_TYPES)
            self.assertIn(api.derive_status(fake), api.STATUSES)


if __name__ == "__main__":
    unittest.main(verbosity=2)
