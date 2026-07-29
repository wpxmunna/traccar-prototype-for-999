# 6. Resource API — backend for the "Add resource" frontend

Implements the backend for `docs/resource-tracker-prototype-spec.md`. The
frontend gets a real place to POST resources to, and the same records drive the
live tracking map.

```bash
sudo ./scripts/install-api.sh          # it_vm, port 7086
python3 api/resource_api.py            # locally, 127.0.0.1:7086
```

> **Building the frontend? Read `docs/07-frontend-api-guide.md` instead** — this
> file is the backend's own documentation. The guide has the base URL, the data
> model, worked examples for all three location modes, and the list of things
> that will bite you.

**Base URL for the frontend team:** `http://192.168.24.125:7086`
(office LAN). Also live on `http://10.10.185.1:7086` over WireGuard — the
service binds each address explicitly, never `0.0.0.0`. Set `BIND_ADDR` to a
comma-separated list to add more.

Standard library only — no pip install, same as everything else here.

---

## Where the data lives

**There is no second database.** Traccar is the store, so the 23 seeded mock
units appear through this API immediately, and anything the frontend adds shows
up on the live map.

| Spec field (§4) | Traccar |
|---|---|
| `id` | `device.uniqueId` — `patrol-101`, or generated `veh-001` / `per-001` / `loc-001` |
| `type` | `attributes.resourceType`, else derived from `category` |
| `label` | `attributes.callsign`, else `device.name` |
| `meta.driver` / `personName` | `device.contact` |
| `meta.mobile` | `device.phone` |
| `meta.registration` | `attributes.plate` |
| `meta.*` (rest) | device attributes |
| `location.lat` / `lng` | latest position for the device |
| `location.division/district/upazila` | stored if browsed, else resolved (§8.2) |
| `status` | `attributes.status`, else derived from `device.status` |
| `addedAt` | `attributes.addedAt` |

Two deviations from the spec, both deliberate:

- **`id` is the `uniqueId`** (`patrol-101`), not a synthetic `RES-001`. It is
  the key the tracking side already uses and it survives re-seeding.
- Each resource carries an extra **`live`** block (`speedKmh`, `course`,
  `lastUpdate`). The spec's model has no room for telemetry — this is §11.5's
  open question showing up in practice. Ignore it if the form doesn't need it.

---

## Endpoints

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | is the API up, is Traccar reachable |
| GET | `/api/resources` | list — `?type=`, `?status=`, `?q=` |
| POST | `/api/resources` | **add a resource** |
| GET | `/api/resources/{id}` | one resource |
| PATCH | `/api/resources/{id}` | partial update — label, status, meta, location |
| DELETE | `/api/resources/{id}` | remove |
| GET | `/api/geo/tree` | everything the Browse dropdowns need, one call |
| GET | `/api/geo/divisions` | 8 divisions |
| GET | `/api/geo/districts?division=3` | districts of a division |
| GET | `/api/geo/upazilas?district=18` | upazilas + the partial-coverage note |
| POST | `/api/geo/resolve` | `{lat,lng}` → admin names (§8.2) |
| POST | `/api/geo/parse` | `{text}` → coordinates (§7.2, all 7 patterns) |
| POST | `/api/geo/expand` | `{url}` → short link resolved (§7.4) |

### Add a resource

```http
POST /api/resources
Content-Type: application/json

{
  "type": "mobile_vehicle",
  "label": "ALPHA-201",
  "meta": {
    "vehicleType": "Patrol car",
    "registration": "DHAKA METRO-GA-11-9001",
    "driver": "SI Rafiqul Islam",
    "mobile": "+8801700000901",
    "station": "Kafrul PS"
  },
  "location": { "lat": 23.7935, "lng": 90.3803,
                "source": "paste", "raw": "23.7935, 90.3803" }
}
```

`201` returns the created resource in full spec shape. `id` is optional — omit
it and the API allocates `veh-001` / `per-001` / `loc-001`.

`location.source` is one of `map_pin` · `paste` · `admin_browse`. When it is
`admin_browse`, send `division`/`district`/`upazila` too and they are stored
verbatim — that is the one case where the names are exact rather than guessed.

### Errors

| Code | When |
|---|---|
| 400 | validation — missing `type`, `label`, or `location.lat`/`lng` |
| 401 | bearer token required and missing/wrong |
| 409 | that `id` already exists |
| 422 | **`That point is outside Bangladesh. Check the coordinates.`** (§4), or unparseable paste |
| 502 | Traccar rejected the write |

---

## The three input modes converge — verified

This is the spec's stated punchline (§4, §12). All three produce the same record:

| Input | Result |
|---|---|
| `23.7935, 90.3803` | `Dhaka › Dhaka › Kafrul`, `approx` |
| `https://www.google.com/maps/place/Kafrul/@23.7935,90.3803,15z` | identical |
| Browse Dhaka → Dhaka → Kafrul | identical, **not** `approx` |

`approx` is `true` whenever the admin names were reverse-resolved rather than
chosen by the user — that is the §8.2 honesty flag, and the frontend should show
it as the small `approx` tag on the resolution strip.

### Dragging the pin after browsing

Handled server-side per §7.3: PATCH with `source: "map_pin"` and the stored
exact names are dropped so the new coordinate re-resolves. Browse Kafrul, drag
to Khilgaon, and the record says Khilgaon.

---

## Short links — no longer a stub

Spec §7.4 says short links can't be resolved from the browser (CORS) and §11.3
lists a backend handler as a production item. That handler exists now:

```http
POST /api/geo/parse   {"text": "https://maps.app.goo.gl/xYz"}
→ 200 {"shortLink": "...", "hint": "…POST it to /api/geo/expand."}

POST /api/geo/expand  {"url": "https://maps.app.goo.gl/xYz"}
→ 200 {"lat": …, "lng": …, "expandedUrl": "…", "division": …}
```

`/api/geo/parse` still returns the honest stub message so the frontend can keep
the §7.4 copy if it prefers — but it can now offer an "Expand it" button
instead of a dead end. **This needs outbound internet from the API host**; if
that is blocked, expansion fails with a clear message rather than hanging.

---

## The portal UI

The dashboard at `:7085` implements the spec's Add-resource flow (§6) against
this API. Press **`+`** in the panel header, or **`A`**.

It is a **sheet inside the panel, not a modal** — deliberately, so the map stays
fully visible and clickable while you are dropping a pin (§7.1). Escape or
Cancel backs out.

| Step | What it does |
|---|---|
| 1 · What are you adding | Three type cards — Vehicle / Person / Location — each with its own accent. Fields change per type (§6.2) |
| 2 · Where is it | Three tabs: **Pick on map** · **Paste a location** · **Browse by area** |
| Resolution strip | Sticky at the bottom, live from whichever tab you touch (§6.3) |

The strip is the signature element:

```
23.793500, 90.380300
Dhaka › Dhaka › Kafrul   [APPROX]
resolved from: pin dropped on the map
```

Coordinates are monospaced with tabular figures (§10). The breadcrumb animates
in — the one piece of motion in the app, and it respects
`prefers-reduced-motion`. `Save resource` stays disabled, and visibly greyed,
until the strip holds a valid point and the callsign is filled.

Behaviours worth knowing:

- **Paste** debounces 300 ms, calls `/api/geo/parse`, and offers three
  `Try a sample` chips so a reviewer never has to hunt for a WhatsApp link.
- **A short link** is detected and then *actually expanded* via `/api/geo/expand`
  — the frontend shows "Expanding…" rather than the dead end in §7.4.
- **Browse** flies the map (division z9 → district z11 → upazila z13), drops the
  pin, and fills the names directly — **no `approx` tag**, because the user told
  us. Drag the pin afterwards and it flips to `map_pin` and re-resolves (§7.3).
- **Out of Bangladesh** surfaces the API's 422 verbatim: *"That point is outside
  Bangladesh. Check the coordinates."*
- After saving, the new resource is polled in and its detail sheet opens.

### Same-origin, no CORS

`dashboard/serve.py` relays `/api/resources*` and `/api/geo/*` to the resource
API, so the page talks to one origin and needs no API host configured.

> That server was previously a strictly read-only proxy. It now has a write
> path — that is the point of the portal, but it is a real change: anyone who
> can reach `:7085` can add and delete resources. On a private WireGuard network
> for a demo that is acceptable; put the CRM session in front of it before it is
> not.

### Deep links

| URL | Opens |
|---|---|
| `?add=1` | the Add-resource flow |
| `?add=mobile_person` | …with that type pre-selected |
| `?add=1&loc=23.7935,90.3803` | …with the pin already placed and resolved |

The last one is the useful one for the CRM: "add a resource at this incident".

## Admin area data (§8)

`config/bd-geo.json`, schema-identical to `nuhil/bangladesh-geocode`, so the
production swap is a file replacement.

**Coverage is deliberately partial**, per §8.1's "visibly partial beats silently
wrong":

- all **8 divisions**
- all **64 districts**
- upazilas for **Dhaka and Chattogram districts only** — 55 and 25 entries

`GET /api/geo/upazilas` returns `partialNote` alongside the list; show it and
disable the third dropdown for the other 62 districts.

> These are metropolitan **thanas**, not rural upazilas, for Dhaka and
> Chattogram. That is what dispatch acts on inside a metro, and it matches the
> spec's own example — Kafrul is a thana. It also means the seeded fleet's areas
> (Motijheel, Gulshan, Mirpur, …) resolve to something meaningful.

The spec asks for Dhaka and Chattogram **divisions** filled completely (~220
upazilas). I loaded the two metro **districts** instead rather than invent
coordinates for upazilas I cannot verify — a wrong centroid silently misassigns
jurisdiction, which is worse than a disabled dropdown. Dropping in the real
dataset needs no code change.

---

## Security

- The API holds the Traccar admin password and is **the only component that
  writes**. Everything else is read-only.
- It listens on `$BIND_ADDR` (the WireGuard address on it_vm), never `0.0.0.0`.
- CORS is `*` by default so a Vite dev server can call it. Set
  `RESOURCE_API_CORS=https://your-app` for anything real.
- Optional bearer token: set `RESOURCE_API_TOKEN` (or run the installer with
  `RESOURCE_API_REQUIRE_TOKEN=yes`). The frontend then sends
  `Authorization: Bearer <token>`. **Off by default** — it is a prototype on a
  private network, and a token in a browser bundle is not real auth anyway. Put
  the CRM's own session in front of this before it leaves the demo.

---

## Tests

```bash
python3 -m unittest discover -s api -p 'test_*.py'     # 38 tests
```

Covers all seven paste patterns, the geo dataset's integrity (parent chains,
unique ids, every coordinate inside Bangladesh), the §8.2 fallback ladder, the
bbox rejection, and the Traccar↔Resource mapping — including a guard that
`meta.registration` and the `plate` attribute stay in sync, because when they
drifted the field vanished silently.
