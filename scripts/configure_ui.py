#!/usr/bin/env python3
"""Set the Traccar web UI's server-side defaults for the 999 demo.

Two things the stock UI gets wrong for us, both fixable through supported
API fields on /api/server - no patching of the compiled web app:

  1. THE MAP IS BLANK. Traccar 6.5 defaults to the 'locationIqStreets' layer,
     using a demo LocationIQ key baked into the bundle. That key still answers
     200 but serves EMPTY vector tiles at city zoom (36 bytes for a tile over
     Dhaka), so the map renders as a plain cream rectangle with no error in the
     console. Switching the default layer to 'osm' - plain OpenStreetMap
     raster, no key required - fixes it.

  2. IT OPENS ON THE WHOLE WORLD. Default centre is 0,0 zoom 0, so the fleet is
     a speck in the Atlantic. We centre on Dhaka at a useful zoom.

The web UI reads the layer as usePersistedState('selectedMapStyle',
usePreference('map', 'locationIqStreets')), and usePreference falls back to the
server record - so setting it here changes the default for every browser that
has not already chosen a layer by hand.

    python3 scripts/configure_ui.py
    python3 scripts/configure_ui.py --dry-run
"""
from __future__ import annotations

import argparse
import sys

from traccar_client import (OK, BAD, INFO, TraccarError, add_common_args,
                            client_from_args)

# Centre of the patrol area, and a zoom that shows the whole fleet.
DHAKA = {"latitude": 23.7800, "longitude": 90.4000, "zoom": 11}

# 'osm' needs no API key and is known good. Dropping locationIqStreets from the
# picker stops anyone selecting the broken layer during the demo.
MAP_STYLE = "osm"
ACTIVE_STYLES = "osm,carto,openTopoMap"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    add_common_args(ap)
    ap.add_argument("--dry-run", action="store_true", help="show what would change")
    args = ap.parse_args(argv)

    tc = client_from_args(args)
    try:
        server = tc.get("/api/server")
    except TraccarError as e:
        sys.exit(f"{BAD} {e}")

    wanted = dict(DHAKA)
    wanted["map"] = MAP_STYLE
    wanted["coordinateFormat"] = server.get("coordinateFormat") or "dd"

    changes = []
    for k, v in wanted.items():
        cur = server.get(k)
        if isinstance(v, float) and cur is not None:
            same = abs(float(cur) - v) < 1e-6
        else:
            same = cur == v
        if not same:
            changes.append((k, cur, v))

    attrs = dict(server.get("attributes") or {})
    if attrs.get("activeMapStyles") != ACTIVE_STYLES:
        changes.append(("attributes.activeMapStyles",
                        attrs.get("activeMapStyles"), ACTIVE_STYLES))

    for k, cur, new in changes:
        print(f"{INFO} server {k}: {cur!r} -> {new!r}")
    if not changes:
        print(f"{OK} server defaults already correct "
              f"(map={server.get('map')}, zoom={server.get('zoom')})")

    if args.dry_run:
        print(f"{INFO} dry run - nothing written")
        return 0

    if changes:
        server.update(wanted)
        attrs["activeMapStyles"] = ACTIVE_STYLES
        server["attributes"] = attrs
        try:
            tc.put("/api/server", server)
        except TraccarError as e:
            sys.exit(f"{BAD} could not update server settings: {e}")

    # Apply the same defaults to the admin user record. usePreference reads the
    # user first and falls back to the server, and the user arrives with the
    # session - earlier than /api/server - so the map camera settles on Dhaka
    # instead of briefly showing the whole world while the server record loads.
    try:
        for user in tc.get("/api/users") or []:
            uattrs = dict(user.get("attributes") or {})
            needs = (user.get("map") != MAP_STYLE
                     or abs(float(user.get("latitude") or 0) - DHAKA["latitude"]) > 1e-6
                     or (user.get("zoom") or 0) != DHAKA["zoom"]
                     or uattrs.get("activeMapStyles") != ACTIVE_STYLES)
            if not needs:
                print(f"{OK} user {user.get('email')}: defaults already correct")
                continue
            user.update(wanted)
            uattrs["activeMapStyles"] = ACTIVE_STYLES
            user["attributes"] = uattrs
            tc.put(f"/api/users/{user['id']}", user)
            print(f"{OK} user {user.get('email')}: map={MAP_STYLE} "
                  f"centre={DHAKA['latitude']},{DHAKA['longitude']} zoom={DHAKA['zoom']}")
    except TraccarError as e:
        print(f"{INFO} could not update user defaults ({e}); server defaults still apply")

    check = tc.get("/api/server")
    ok = (check.get("map") == MAP_STYLE
          and abs(float(check.get("latitude") or 0) - DHAKA["latitude"]) < 1e-6
          and (check.get("attributes") or {}).get("activeMapStyles") == ACTIVE_STYLES)
    print(f"{OK if ok else BAD} saved: map={check.get('map')} "
          f"centre={check.get('latitude')},{check.get('longitude')} "
          f"zoom={check.get('zoom')} styles={(check.get('attributes') or {}).get('activeMapStyles')}")
    print(f"{INFO} a browser that already picked a layer by hand keeps it - that "
          f"choice lives in localStorage. Clear site data, or use the layers "
          f"button, to pick up the new default.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
