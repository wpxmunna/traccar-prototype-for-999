# Police Mobile Resources Tracker — "Add Resource" Prototype Spec

**Status:** Demo / prototype only. Not the production build.
**Audience:** Implementing agent or developer.
**Goal:** A clickable prototype that demonstrates adding resources and, above all, that **three different ways of specifying a location all resolve to the same structured record**. That convergence is the demo's punchline — build everything else around it.

---

## 1. Original requirement (verbatim from stakeholder)

```
resources
    - add resources button
        - location (can browse)
        - mobile person
        - mobile vehicle
```

When browsing a location, the user can:
- paste a shared location from WhatsApp, or a map link
- paste raw GPS coordinates
- browse a map by Division / Zilla / Upazilla

---

## 2. Scope

### In scope
- Single-page app, single HTML file or a small Vite + React project. Implementer's choice.
- "Add resource" flow for all three resource types.
- Location picker with three input modes (Map / Paste / Browse).
- In-memory resource list with map markers.
- Seeded demo data so the screen is never empty on load.

### Explicitly out of scope
Do not build these. If a reviewer asks, they are noted as production items in §11.

- Any backend, database, or auth.
- Live GPS telemetry or tracking history.
- Self-hosted tiles (PMTiles), self-hosted geocoder (Photon/Nominatim).
- True point-in-polygon admin lookup with boundary GeoJSON.
- Resolving shortened links (`maps.app.goo.gl`) — impossible client-side, see §7.4.
- Offline support, i18n toggle, print/export, role permissions.

---

## 3. Stack

| Concern | Use | Note |
|---|---|---|
| Map | **Leaflet 1.9.x** via CDN | Simpler than MapLibre for a demo; plenty of plugins |
| Tiles | Public OSM raster tiles | Fine for a demo. Set the OSM attribution control — it is required by ODbL |
| React wrapper | `react-leaflet` **only if** the project is already React | Plain Leaflet is fine and has fewer moving parts |
| Coordinate parsing | Hand-rolled regex, ~60 lines | See §7.2. Don't pull in a library for this |
| Admin data | Trimmed JSON embedded in the source | See §8 |
| Styling | Plain CSS or Tailwind | No component library needed |

**Do not use the Google Maps JS SDK.** Google's terms don't permit their tiles inside Leaflet, and the API key needs international billing. OSM tiles look close enough for a stakeholder demo.

If tile requests fail in the demo environment, catch Leaflet's `tileerror` and show a muted "Basemap unavailable — pin placement still works" overlay. Markers and coordinates must remain functional on a blank canvas.

---

## 4. Canonical data model

Everything in the app reduces to this. **All three input modes must produce this identical shape** — that is the single most important requirement in this document.

```ts
type ResourceType = 'location' | 'mobile_person' | 'mobile_vehicle';

interface ResolvedLocation {
  lat: number;              // decimal degrees, 6 dp
  lng: number;
  division: string | null;  // e.g. "Dhaka"
  district: string | null;  // zilla, e.g. "Dhaka"
  upazila: string | null;   // e.g. "Kafrul"
  source: 'map_pin' | 'paste' | 'admin_browse';
  raw?: string;             // whatever the user pasted, kept for the demo readout
}

interface Resource {
  id: string;               // "RES-001"
  type: ResourceType;
  label: string;            // callsign / person name / place name
  meta: Record<string, string>;  // type-specific fields, see §6.2
  location: ResolvedLocation;
  status: 'available' | 'on_duty' | 'offline';
  addedAt: string;          // ISO
}
```

Validation rule for the demo: reject any point outside the Bangladesh bounding box
`lat 20.5–26.7, lng 88.0–92.7` with the message *"That point is outside Bangladesh. Check the coordinates."*

---

## 5. Screen layout

Two-column desktop, stacked on mobile (breakpoint ~900px).

```
┌───────────────────────────────────────────────────────────────┐
│  HEADER: app name · resource count · [ + Add resource ]        │
├──────────────────────────┬────────────────────────────────────┤
│  RESOURCE LIST           │                                    │
│  ┌────────────────────┐  │                                    │
│  │ RES-001  vehicle   │  │            LEAFLET MAP             │
│  │ Kafrul, Dhaka      │  │       (markers for every           │
│  │ 23.7935, 90.3803   │  │        resource, colour            │
│  └────────────────────┘  │        coded by type)              │
│  ┌────────────────────┐  │                                    │
│  │ RES-002  person    │  │                                    │
│  └────────────────────┘  │                                    │
└──────────────────────────┴────────────────────────────────────┘
```

Clicking a list row pans the map to that marker and highlights it. Clicking a marker highlights the row. Keep both directions wired — reviewers always try it.

---

## 6. The "Add resource" flow

### 6.1 Trigger
A single primary button in the header: **`+ Add resource`**. Opens a modal or slide-over panel.

### 6.2 Step 1 — type and identity

Three large selectable cards, one per type. Distinct icon and accent colour each; carry that same colour to the map marker and the list row so the three types are visually traceable end to end.

| Type | Fields | Marker |
|---|---|---|
| **Location** | Place name, category (`Station` / `Checkpost` / `Incident` / `Other`) | Square |
| **Mobile person** | Name, rank, badge/ID, mobile number | Circle |
| **Mobile vehicle** | Callsign, vehicle type (`Patrol car` / `Motorcycle` / `Van` / `APC`), registration no., driver | Triangle |

All three then proceed to the same location step. Do not fork the location UI per type.

### 6.3 Step 2 — location picker

Three tabs. Tab labels are user-facing, so use plain words: **`Pick on map`** · **`Paste a location`** · **`Browse by area`**.

Below the tabs, always visible regardless of which tab is active, sits the **resolution strip** — the signature element of this prototype:

```
┌──────────────────────────────────────────────────────────────┐
│  23.793512, 90.380319   ●  Dhaka › Dhaka › Kafrul            │
│  resolved from: pasted Google Maps link                      │
└──────────────────────────────────────────────────────────────┘
```

It updates live from whichever tab the user touches. When empty it reads *"No location yet. Pick, paste, or browse."* Animate the admin breadcrumb filling in — that visible moment of a raw coordinate turning into "Dhaka › Dhaka › Kafrul" is what sells the concept.

`Save resource` stays disabled until the strip holds a valid point.

---

## 7. Location input modes

### 7.1 Pick on map
Map centred on Dhaka (`23.8103, 90.4125`), zoom 12. Click anywhere to drop a draggable pin. Dragging updates the strip on `dragend`. Include a `Use my current location` button wired to `navigator.geolocation` — it demos well on a phone and is four lines of code.

### 7.2 Paste a location
A single textarea with placeholder:
`Paste a WhatsApp location, a map link, or coordinates`

Parse on paste and on input (debounce 300ms). Try each pattern in order, first match wins:

| # | Input | Example |
|---|---|---|
| 1 | Decimal pair | `23.7935, 90.3803` or `23.7935 90.3803` |
| 2 | Signed / hemisphere suffix | `23.7935N, 90.3803E` |
| 3 | DMS | `23°47'36"N 90°22'49"E` |
| 4 | Maps URL, `q=` param | `https://maps.google.com/?q=23.7935,90.3803` |
| 5 | Maps URL, `@` segment | `https://www.google.com/maps/@23.7935,90.3803,15z` |
| 6 | Maps URL, `!3d…!4d…` | `…!3d23.7935!4d90.3803` |
| 7 | Geo URI | `geo:23.7935,90.3803` |

WhatsApp location shares paste as pattern 4 or as a short link (see 7.4).

On no match, show inline: *"Couldn't read a location from that. Try coordinates like 23.7935, 90.3803."* Never fail silently.

Include a **`Try a sample`** row of three chips that fill the textarea with a decimal pair, a DMS string, and a full Maps URL. Reviewers will not have a WhatsApp link handy, and watching the demo stall while someone hunts for one is avoidable.

### 7.3 Browse by area
Three dependent dropdowns: **Division → Zilla → Upazilla**. Each selection:
1. flies the map to that unit's centre coordinate at an appropriate zoom (division z9, district z11, upazila z13),
2. drops the pin at that centre,
3. fills the admin fields in the strip directly — no reverse lookup needed here, the user already told us.

The user can then fine-tune by dragging the pin; if they do, `source` flips to `map_pin` and the admin fields re-resolve per §8.2.

Show both Bangla and English names in the dropdown options (`ঢাকা / Dhaka`) — stakeholders notice this immediately and it costs nothing.

### 7.4 Short links — deliberate stub
`maps.app.goo.gl/...` and `goo.gl/maps/...` cannot be resolved from the browser; CORS blocks reading the redirect.

Detect the pattern and show an honest inline note:

> *Short links need a server to expand them. Not wired up in this prototype — paste the full link or the coordinates instead.*

Do not fake it and do not hide it. In production this is a three-line backend handler that follows the redirect and returns the `Location` header; saying so out loud during a demo is a better look than a mysteriously broken field.

---

## 8. Admin area data

### 8.1 Source
For the prototype, **embed a trimmed JSON** in the source. Do not fetch anything at runtime.

Shape:
```json
{
  "divisions": [
    { "id": "3", "en": "Dhaka", "bn": "ঢাকা", "lat": 23.8103, "lng": 90.4125 }
  ],
  "districts": [
    { "id": "26", "division_id": "3", "en": "Dhaka", "bn": "ঢাকা", "lat": 23.7104, "lng": 90.4074 }
  ],
  "upazilas": [
    { "id": "204", "district_id": "26", "en": "Kafrul", "bn": "কাফরুল", "lat": 23.7935, "lng": 90.3803 }
  ]
}
```

Include **all 8 divisions**, and populate districts and upazilas fully for **Dhaka and Chattogram divisions only**. For the remaining six, include districts but leave the upazila list empty and disable the third dropdown with the hint *"Sample data — upazillas loaded for Dhaka and Chattogram only."* Being visibly partial is better than being silently wrong.

Real data for the production build comes from `nuhil/bangladesh-geocode` (division/district/upazila/union, Bangla + English, SQL/CSV/JSON) — same schema, so swapping it in later is a file replacement, not a refactor.

### 8.2 Reverse lookup (coordinate → admin names)
Proper point-in-polygon needs boundary GeoJSON, which is out of scope. For the demo use **nearest centroid**:

1. Find the upazila whose centre is closest to the point (plain Haversine).
2. If that distance exceeds ~25 km, fall back to nearest district; beyond ~60 km, nearest division; beyond that, leave admin fields `null` and show the coordinates alone.
3. Walk up the parent chain to fill division and district.

This will be wrong near boundaries. That is acceptable and expected — mark the resolution strip with a small `approx` tag whenever `source !== 'admin_browse'`, so nobody in the room mistakes it for a validated jurisdiction assignment.

---

## 9. Seed data

Load 5–6 resources on start so the map isn't bare:
- 2 vehicles (one `on_duty`, one `available`) around Dhaka
- 2 persons in different upazilas
- 1 station and 1 checkpost as `location` type

Spread them across at least two districts so the browse feature has something to fly between.

---

## 10. Visual direction

Utilitarian and legible, not a marketing page. This is a dispatch tool.

- **Palette:** cool light neutral background, deep ink navy for chrome and text, one signal accent (amber/orange) reserved for the active pin and the resolution strip. Separate hues per resource type, muted. Green only for `on_duty` status.
- **Type:** a condensed grotesk for UI and labels — it reads as signage and suits the domain. A **monospaced face with tabular figures for all coordinates, IDs, and registration numbers**, everywhere they appear. Coordinates in a proportional font look sloppy and are harder to scan.
- **Density:** tight. Field and control-room software is dense; airy consumer spacing will read as the wrong product.
- **Motion:** exactly one place — the resolution strip filling in. Everything else static.
- **Quality floor:** responsive to mobile, visible keyboard focus rings, `prefers-reduced-motion` respected on that one animation.

Copy rules: buttons say what happens (`Save resource`, not `Submit`), and the same verb persists into the confirmation. Errors state what went wrong and what to do next.

---

## 11. What this defers to production

List these in the demo's closing slide or README so the shortcuts are on the record:

1. Self-hosted OSM basemap — a single Bangladesh PMTiles file behind nginx. No API keys, no per-request billing, no map telemetry leaving the country, and it gives offline capability for free.
2. Real point-in-polygon jurisdiction resolution against adm3/adm4 boundary GeoJSON (`yasserius/bangladesh_geojson_shapefile` or `ifahimreza/bangladesh-geojson`, both traceable to BBS/geoBoundaries), so a coordinate yields the correct **thana** — which is the field dispatch actually acts on.
3. Backend endpoint for short-link expansion.
4. Self-hosted Photon or Nominatim for address-level reverse geocoding.
5. The open architectural question: for **mobile person** and **mobile vehicle**, is location a one-time field or a live track? If live, this picker only sets an initial position and the real system is telemetry ingest. Worth deciding before the production UI is designed, not after.

---

## 12. Acceptance checklist

- [ ] `+ Add resource` opens the flow; all three types reachable and savable.
- [ ] Pasting `23.7935, 90.3803` fills the strip with coordinates **and** `Dhaka › Dhaka › Kafrul`.
- [ ] Pasting a full Google Maps URL produces the identical result.
- [ ] Browsing Dhaka → Dhaka → Kafrul produces the identical result, without the `approx` tag.
- [ ] Dragging the pin after browsing updates the coordinates and re-resolves the area.
- [ ] A short link shows the honest stub message, not a silent failure.
- [ ] A point outside Bangladesh is rejected with the specific error.
- [ ] Saved resources appear in both list and map; clicking either highlights the other.
- [ ] Works at 390px wide.
- [ ] Nothing calls Google.
