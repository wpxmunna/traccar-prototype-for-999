# 7. Frontend guide — consuming the Resource API

Everything a frontend developer needs to build the "Add resource" screen
(`docs/resource-tracker-prototype-spec.md`) against the live backend.

No Traccar knowledge required. You never talk to Traccar — only to this API.

---

## 1. Base URL

```
http://192.168.24.125:7086
```

That is it_vm on the office LAN (`enp1s0`). Put it in one place:

```env
# .env  (Vite)
VITE_API_BASE=http://192.168.24.125:7086
```

```js
// src/api/base.js
export const API = import.meta.env.VITE_API_BASE ?? "http://192.168.24.125:7086";
```

| Where you are | Use |
|---|---|
| Office LAN (192.168.24.0/24) | `http://192.168.24.125:7086` |
| On WireGuard | `http://10.10.185.1:7086` |
| On it_vm itself | either |

Both addresses are live simultaneously — the service binds each one explicitly
(never `0.0.0.0`). **Traccar itself is *not* exposed on the LAN**, only on the
WireGuard address, and you should never need it.

### CORS

Already open — `Access-Control-Allow-Origin: *`, methods
`GET, POST, PATCH, DELETE, OPTIONS`. A Vite dev server on any port works with
no proxy config. Verified from origin `http://192.168.24.101:5173`.

No auth today. If a token is switched on later you send
`Authorization: Bearer <token>` and nothing else changes.

---

## 2. A 60-second smoke test

Before writing any code, confirm you can reach it:

```bash
curl http://192.168.24.125:7086/api/health
# {"service":"resource-api","traccar":"up", ...}

curl "http://192.168.24.125:7086/api/resources" | head -40
```

If `traccar` says `unreachable`, the backend is down — the frontend cannot
work around it. Report it rather than building a fallback.

---

## 3. The data model

One shape, everywhere. This is spec §4 with two additions marked.

```ts
// 'object' is an extension, not in the original spec: a point on the map that
// a patrol unit gets assigned to (a guarded gate, a checkpost, an incident).
type ResourceType = 'location' | 'object' | 'mobile_person' | 'mobile_vehicle';
type Status = 'available' | 'on_duty' | 'offline';

interface Assignment {
  objectId: string;       // the point being attended
  vehicleId: string;      // the unit dispatched to it
  path: [number, number][] | null;   // the drawn route, [lat,lng] pairs
  state: 'en_route' | 'on_scene';    // derived live from both positions
  distanceM: number | null;          // how far the unit still has to go
  assignedAt: string;
}

interface ResolvedLocation {
  lat: number;            // 6 dp
  lng: number;
  division: string | null;
  district: string | null;
  upazila:  string | null;
  source: 'map_pin' | 'paste' | 'admin_browse';
  approx: boolean;        // ADDED: true when we reverse-resolved the names
  raw?: string;           // whatever the user pasted
}

interface Resource {
  id: string;             // "patrol-101" | "veh-001" - use this in URLs
  traccarId: number;      // internal; ignore
  type: ResourceType;
  label: string;          // callsign / person name / place name
  meta: Record<string, string>;
  location: ResolvedLocation | null;   // null if it has never reported
  status: Status;
  assignment: Assignment | null;       // set on BOTH the object and the vehicle
  addedAt: string;        // ISO
  live: {                 // ADDED: telemetry, absent from the spec model
    speedKmh: number | null;
    course: number | null;
    lastUpdate: string | null;
  };
}
```

**`approx`** is the honesty flag from spec §8.2. It is `false` only when the
user picked the area themselves in Browse. Show the small `approx` tag on the
resolution strip whenever it is `true` — a nearest-centroid guess must not be
mistaken for a validated jurisdiction.

**`live`** exists because these records also drive the tracking map. Ignore it
if the form does not need it.

### `meta` by type

| type | keys you can send / expect |
|---|---|
| `mobile_vehicle` | `vehicleType` (`Patrol car`\|`Motorcycle`\|`Van`\|`APC`), `registration`, `driver`, `mobile`, `station`, `shift`, `crew`, `area` |
| `mobile_person` | `personName`, `rank`, `badge`, `mobile`, `station`, `shift`, `area` |
| `location` | `category` (`Station`\|`Checkpost`\|`Incident`\|`Other`), `placeName`, `area` |

`meta` is free-form — unknown keys are stored and returned. These are just the
ones the backend understands specially.

---

## 4. Endpoints

| Method | Path | Notes |
|---|---|---|
| `GET` | `/api/health` | liveness |
| `GET` | `/api/resources` | `?type=` `?status=` `?q=` |
| `POST` | `/api/resources` | **add** → `201 {resource}` |
| `GET` | `/api/resources/:id` | |
| `PATCH` | `/api/resources/:id` | partial: `label`, `status`, `meta`, `location` |
| `DELETE` | `/api/resources/:id` | |
| `GET` | `/api/geo/tree` | all three levels in one call — **use this** |
| `GET` | `/api/geo/divisions` | |
| `GET` | `/api/geo/districts?division=3` | |
| `GET` | `/api/geo/upazilas?district=18` | + `partialNote` |
| `POST` | `/api/geo/resolve` | `{lat,lng}` → admin names |
| `POST` | `/api/geo/parse` | `{text}` → coordinates |
| `POST` | `/api/geo/expand` | `{url}` → short link resolved |
| `POST` | `/api/resources/:objectId/assign` | dispatch a unit + its route |
| `POST` | `/api/resources/:objectId/resolve` | case closed — release the unit |
| `DELETE` | `/api/resources/:objectId/assign` | same as resolve, without the wording |

---

## 5. Building the three location modes

All three must produce the **same** `ResolvedLocation`. Keep one state object
and one render function — that is what makes the demo's punchline structural
rather than a matter of discipline.

```js
const [picked, setPicked] = useState(null);   // the ONLY location state
```

### 5.1 Pick on map

```js
async function onMapClick(lat, lng) {
  setPicked({ lat, lng, source: "map_pin", approx: true });   // instant feedback
  const r = await fetch(`${API}/api/geo/resolve`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ lat, lng }),
  });
  const j = await r.json();
  if (!r.ok) { setPicked(null); return setError(j.error); }   // e.g. outside BD
  setPicked(p => ({ ...p, division: j.division, district: j.district,
                    upazila: j.upazila, approx: true }));
}
```

Clear `picked` on a non-OK response. If you leave it set, Save looks enabled and
then fails at POST — that exact bug bit us.

> `navigator.geolocation` only works on a **secure origin**. On
> `http://192.168.24.125:5173` it will always error. Detect with
> `window.isSecureContext` and disable the button with an explanation rather
> than surfacing the browser's raw message.

### 5.2 Paste a location

Debounce 300 ms, then one call. The backend does all seven patterns from §7.2.

```js
const r = await fetch(`${API}/api/geo/parse`, {
  method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ text }),
});
const j = await r.json();

if (j.shortLink) {                      // spec 7.4 - but we have a server now
  const e = await fetch(`${API}/api/geo/expand`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url: j.shortLink }),
  });
  const ej = await e.json();
  if (!e.ok) return setError(ej.error);
  return setPicked({ ...ej, source: "paste", raw: text, approx: true });
}
if (!r.ok) { setPicked(null); return setError(j.error); }
setPicked({ lat: j.lat, lng: j.lng, division: j.division, district: j.district,
            upazila: j.upazila, source: "paste", raw: text, approx: true });
```

`j.pattern` tells you which rule matched (`decimal_pair`, `dms`,
`maps_url_3d4d`, `geo_uri`, …) — good for the "resolved from: …" line.

Give the user three `Try a sample` chips. Reviewers never have a WhatsApp link
handy and watching the demo stall is avoidable:

```
23.7935, 90.3803
23°47'36"N 90°22'49"E
https://www.google.com/maps/@23.7935,90.3803,15z
```

### 5.3 Browse by area

Fetch `/api/geo/tree` **once** and filter client-side — three round trips per
dropdown change is pointless for 8 + 64 + 80 rows.

```js
const tree = await fetch(`${API}/api/geo/tree`).then(r => r.json());
const districts = tree.districts.filter(d => d.division_id === divisionId);
const upazilas  = tree.upazilas.filter(u => u.district_id === districtId);
```

Each row is `{ id, en, bn, lat, lng }`. **Show both names** —
`` `${row.bn} / ${row.en}` `` → `ঢাকা / Dhaka`. Stakeholders notice immediately
and it costs nothing.

On each selection: fly the map (division z9, district z11, upazila z13), drop
the pin, and set the names **directly** — no resolve call, the user told you:

```js
setPicked({ lat, lng, division, district, upazila,
            source: "admin_browse", approx: false });   // note: NOT approx
```

**Partial coverage is real.** Upazilas exist for Dhaka and Chattogram districts
only. When `upazilas.length === 0`, disable the third dropdown and show
`tree.partialNote`. Do not hide it — visibly partial beats silently wrong.

If the user then drags the pin, flip `source` to `map_pin` and re-resolve
(§7.3). The backend enforces the same rule on PATCH.

---

## 6. Saving

```js
const res = await fetch(`${API}/api/resources`, {
  method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify({
    type: "mobile_vehicle",
    label: "ALPHA-201",
    meta: { vehicleType: "Patrol car", registration: "DHAKA METRO-GA-11-9001",
            driver: "SI Rafiqul Islam", mobile: "+8801700000901" },
    location: {
      lat: picked.lat, lng: picked.lng, source: picked.source,
      ...(picked.raw && { raw: picked.raw }),
      // only when browsed - these are exact and are stored verbatim
      ...(picked.source === "admin_browse" && {
        division: picked.division, district: picked.district,
        upazila: picked.upazila }),
    },
  }),
});
const body = await res.json();
if (!res.ok) return setError(body.error);
const created = body.resource;      // full Resource, id allocated
```

`id` is optional — omit it and you get `veh-001` / `per-001` / `loc-001`.

Keep `Save` disabled until `picked` is set **and** `label` is non-empty. Style
the disabled state; a bright button that does nothing reads as broken.

### Errors

Always render `body.error` — every message is written to be shown to a user.

| Code | Meaning |
|---|---|
| 400 | validation. `body.details[]` lists the fields |
| 401 | bearer token required (only if enabled) |
| 409 | that `id` already exists |
| 422 | out of Bangladesh, or unparseable paste |
| 502 | Traccar is down — surface it, do not retry silently |

The 422 for a point outside the country returns exactly:

> That point is outside Bangladesh. Check the coordinates.

---

## 6b. Objects and assigned patrol beats

An **object** is a static point you assign a unit to guard. Create it exactly
like any other resource, with `type: "object"`:

```js
await fetch(`${API}/api/resources`, { method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({
    type: "object", label: "Secretariat Gate 3",
    meta: { category: "Checkpost", note: "24h watch" },
    location: { lat: 23.7360, lng: 90.4030, source: "map_pin" },
  }) });
```

Objects never move and never report — the API returns them as
`status: "available"`. **Do not paint them red**: they are not lost units. The
portal gives them their own colour and excludes them from the no-signal count.

### Dispatching a unit to an object

This is a **dispatch lifecycle**, not a standing patrol:

```
assign ──► en_route ──► on_scene (stopped) ──► resolve ──► back on patrol
```

Let the user click along a road to lay the route, then post the points:

```js
await fetch(`${API}/api/resources/${objectId}/assign`, {
  method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify({
    vehicleId: "veh-001",
    path: [[23.7300, 90.4100], [23.7340, 90.4065], [23.7360, 90.4030]],
  }) });
```

The unit drives that exact line **once**, then **stops at the object** and
holds there — 0 km/h, position frozen — until the case is resolved. Omit `path`
and the API runs a straight line from wherever the unit is to the object.

Closing the case releases it:

```js
await fetch(`${API}/api/resources/${objectId}/resolve`, { method: "POST" });
```

It clears the assignment and the unit resumes its **own** patrol route
immediately. `DELETE .../assign` does the same thing; `resolve` exists because
it reads correctly in the audit log and at the call centre.

### Rendering the state

`assignment.state` is derived live from where the two actually are — nothing to
poll separately, nothing to get out of step:

| state | meaning | show |
|---|---|---|
| `en_route` | still driving | `${distanceM} m away`, speed > 0 |
| `on_scene` | arrived, holding | "On scene", speed 0 |

Threshold is **60 m** (the feeder's jitter is ~11 m, so anything tighter
flaps). Both sides carry the assignment, so you can render from the object or
the vehicle:

```js
// on the object:  assignment.vehicleId + state
// on the vehicle: assignment.objectId + path + distanceM
```

Draw `assignment.path` as a dashed polyline to show the route on the map.

> `movement.mode` in the assign response is `"dispatch"` (drive once, stop) for
> an assignment, and `"loop"` for the generated patrol a new resource gets.

## 7. Listing and the map

```js
const { count, resources } = await fetch(`${API}/api/resources`).then(r => r.json());
```

- Colour by `type`, consistently in the list and on the map (spec §6.2).
- `status`: `on_duty` green · `available` neutral · `offline` red.
- `location` can be `null` — guard before reading `.lat`.
- Poll every 2 s if you want the markers to move. Traccar also has a WebSocket,
  but it is not exposed through this API today.

**A resource you just added will go `offline` after ~60 s.** That is correct:
nothing is transmitting for it. Only the 19 seeded demo units have a mock feed.
Do not treat it as a save failure.

---

## 8. Things that will bite you

1. **`speedKmh` is already converted.** The raw Traccar value is knots; this API
   returns km/h. Do not multiply again.
2. **`id` vs `traccarId`.** Use `id` (`patrol-101`) everywhere. `traccarId` is
   an internal integer.
3. **`approx` matters.** Only Browse gives exact names. Everything else is a
   nearest-centroid guess and must be labelled.
4. **`location: null` is normal** for a resource that has never reported.
5. **Data persists** — Traccar's database survives restarts. But resources added
   through the API are *not* in `config/units.json`, so a full rebuild
   (`docker compose down -v`) keeps only the 23 seeded units.
6. **Geolocation needs HTTPS**, see §5.1.
7. **A static resource is not a lost unit.** Objects and locations never report;
   Traccar ages them to `unknown`, and the API reports `available`. Test
   `type === 'object' || type === 'location'` before deciding a colour — this
   was the single biggest source of false red on our own map.
8. **`assignment.path` is what the user drew** — render that, not the internal
   route the feeder is given.
9. **A dispatched unit at 0 km/h is not broken.** `state: "on_scene"` means it
   arrived and is holding, by design. It stays put until `/resolve`.

---

## 9. Reference: a complete working call sequence

```bash
BASE=http://192.168.24.125:7086

# 1. paste
curl -s -X POST $BASE/api/geo/parse -H 'Content-Type: application/json' \
  -d '{"text":"23.7935, 90.3803"}'
# {"lat":23.7935,"lng":90.3803,"pattern":"decimal_pair",
#  "division":"Dhaka","district":"Dhaka","upazila":"Kafrul","approx":true}

# 2. save
curl -s -X POST $BASE/api/resources -H 'Content-Type: application/json' \
  -d '{"type":"mobile_person","label":"CHARLIE-401",
       "meta":{"personName":"ASI Selina Akter","rank":"ASI","mobile":"+8801700000401"},
       "location":{"lat":23.7935,"lng":90.3803,"source":"paste","raw":"23.7935, 90.3803"}}'
# 201 {"resource":{"id":"per-001", ...}}

# 3. list, then remove
curl -s "$BASE/api/resources?type=mobile_person"
curl -s -X DELETE $BASE/api/resources/per-001
```
