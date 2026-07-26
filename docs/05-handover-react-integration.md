# 5. Handover — embedding the tracker in the React meet project

Everything a React developer needs to take the standalone dashboard and mount it
inside another app as a **Live Tracking** screen. No Traccar knowledge required.

---

## 1. What this project actually is

Three moving parts. Only the third is UI.

```
mobility-feeder (python, systemd)      Traccar 6.5 (docker)          dashboard/serve.py
  fake GPS for 19 units, every 2s  ──►  :7084 OsmAnd ingest           :7085
  4 more units deliberately dark        :7083 REST + web UI     ──►   static page
                                             ▲                        + /api proxy
                                             └────────────────────────┘
```

- **Traccar** is the tracking engine. It owns devices and positions. We never
  wrote a tracking server.
- **The feeder** invents movement. In production it is replaced by a Spring Boot
  service consuming real device positions — *nothing downstream changes*.
- **The dashboard** is a single static HTML file plus a small proxy. **This is
  the only part you are porting.**

> **After the merge, `:7085` should be deleted.** It only exists because the CRM
> page did not. Traccar's own UI on `:7083` should stay, admin-only — it gives
> you route replay, device/user admin, geofences and alarms that we never built.

---

## 2. The only API you need

Three read-only GETs. That is the entire contract.

| Endpoint | Returns | Poll |
|---|---|---|
| `GET /api/devices` | the fleet + who is in charge of each unit | every 2 s |
| `GET /api/positions` | latest position per device | every 2 s |
| `GET /api/server` | server info (health check only) | once |

**Device** (the fields we use):

```jsonc
{
  "id": 1,                      // numeric key, joins to position.deviceId
  "uniqueId": "patrol-101",     // stable business key - use this in URLs
  "name": "Patrol Car 101 - Motijheel",
  "category": "car",            // car | motorcycle | person -> picks the icon
  "status": "online",           // "online" | "unknown" | "offline"  (see §5)
  "lastUpdate": "2026-07-26T06:12:01.000+00:00",
  "contact": "SI Rafiqul Islam",        // officer in charge
  "phone":   "+8801700000101",          // tel: link
  "model":   "Toyota Hilux Double Cab",
  "attributes": {
    "callsign": "ALPHA-101",
    "area":     "Motijheel",
    "station":  "Motijheel PS",
    "shift":    "A · 06:00-14:00",
    "crew":     4,
    "plate":    "DHAKA METRO-GA-11-4501"
  }
}
```

**Position**:

```jsonc
{
  "deviceId": 1,
  "latitude": 23.746972, "longitude": 90.396952,
  "speed": 24.3,          // KNOTS - multiply by 1.852 for km/h
  "course": 315,          // degrees, 0 = north
  "fixTime": "2026-07-26T06:12:01.000+00:00"
}
```

Two gotchas that will bite you:

- **`speed` is in knots.** `km/h = speed * 1.852`.
- **Join on `position.deviceId === device.id`**, not `uniqueId`.

### Auth

The browser never sees Traccar credentials. `dashboard/serve.py` injects HTTP
Basic auth server-side and relays exactly those three GET paths; anything else
returns 403. **Reproduce this in the React app** — put a small server-side route
(Next.js route handler / BFF) in front of Traccar. Do **not** call Traccar from
the browser with credentials, and do **not** enable `WEB_ORIGIN='*'` on the
container to make CORS work.

---

## 3. What to port, file by file

| File | Lines | What to do with it |
|---|---|---|
| `dashboard/static/index.html` | ~640 | **The whole port.** Markup → JSX, CSS → your styling system, the `tick()` polling loop → a hook |
| `dashboard/serve.py` | ~120 | Reference for the proxy. Reimplement as a server route |
| `dashboard/static/google-maps.html` | ~60 | Only if the client insists on Google Maps |

Nothing else in the repo is UI.

### Suggested component split

```
<LiveTracking>                     // owns polling + selection state
  ├── useFleet()                   // the 2s poll -> { devices, positions }
  ├── <FleetPanel>                 // the glass side panel (collapsible)
  │     ├── <StatCounters/>        // 23 units / 19 online / 4 no signal
  │     ├── <SearchAndFilters/>    // text + Cars/Bikes/Officers/No-signal chips
  │     ├── <UnitList/>            // rows -> onSelect(deviceId)
  │     └── <UnitDetail/>          // officer, vehicle, location, actions
  └── <FleetMap>                   // Leaflet/MapLibre + markers + trails
```

`useFleet()` is the only thing that talks to the network:

```js
export function useFleet(pollMs = 2000) {
  const [devices, setDevices] = useState([]);
  const [positions, setPositions] = useState({});
  useEffect(() => {
    let alive = true;
    const tick = async () => {
      const [d, p] = await Promise.all([
        fetch("/api/tracking/devices").then(r => r.json()),
        fetch("/api/tracking/positions").then(r => r.json()),
      ]);
      if (!alive) return;
      setDevices(d);
      setPositions(Object.fromEntries(p.map(x => [x.deviceId, x])));
    };
    tick();
    const id = setInterval(tick, pollMs);
    return () => { alive = false; clearInterval(id); };
  }, [pollMs]);
  return { devices, positions };
}
```

Two upgrades worth doing while you are in there:

- Traccar has a **WebSocket** at `/api/socket` — swap polling for it and updates
  become instant instead of up to 2 s late. Polling was chosen only because it
  is trivial to proxy.
- Keep a **trail buffer** per device (we keep the last 120 fixes, ~4 minutes) in
  a `useRef`, not state — it changes every tick and would re-render the world.

---

## 4. The "Live Tracking" button → full screen

This is the integration point you asked for.

```jsx
const [tracking, setTracking] = useState(false);

<button className={meet.controlButton} onClick={() => setTracking(true)}>
  <MapPin size={18} /> Live Tracking
</button>

{tracking && (
  <FullScreenOverlay onClose={() => setTracking(false)} title="999 · Patrol Units">
    <LiveTracking initialUnit={caseUnitId} />
  </FullScreenOverlay>
)}
```

**Match the meet design, don't import ours.** The dashboard's palette lives in
one `:root` block — replace those tokens with the meet project's and everything
follows, because nothing else hard-codes a colour:

```css
:root{
  --bg:#060910;  --panel:rgba(12,18,31,.82);  --line:rgba(255,255,255,.09);
  --ink:#eaf2ff; --muted:#8ea3bd;
  --online:#22c55e; --offline:#fb3b5c; --accent:#22d3ee; --accent2:#3b82f6;
}
```

Practical notes for the overlay:

- **Call `map.invalidateSize()` after the overlay opens** (and after any
  transition). A map created in a hidden or mid-animating container renders at
  the wrong size and the tiles tear. We hit this with the collapsing panel; the
  standalone version calls it 340 ms after the slide.
- Mount the map **once** and keep it alive while the overlay is open. Tearing it
  down and rebuilding on every open is slow and loses the trails.
- If the meet UI is in a call, the tracker should not steal focus — render it as
  an overlay/sheet above the call surface, not a route change.

### Deep links already supported

The standalone page takes URL params; keep them as props:

| URL param | Prop | Effect |
|---|---|---|
| `?unit=patrol-101` | `initialUnit` | opens that unit's detail sheet |
| `?q=mirpur` | `initialQuery` | pre-filled search |
| `?filter=nosignal` | `initialFilter` | `all\|car\|motorcycle\|person\|nosignal` |
| `?panel=closed` | `panelOpen={false}` | full-bleed map, no side panel |

`?unit=` is the useful one for the CRM: from a 999 case, link straight to the
assigned unit's live position.

---

## 5. Behaviour you must not "fix" — it is deliberate

These cost real debugging time. Preserve them.

1. **Never test `status === "offline"`. Test `status !== "online"`.**
   A silent OsmAnd device goes `online → unknown` (after `status.timeout`, 60 s)
   `→ offline` only much later. Both non-online states were seen in one API
   response. Treat anything not `online` as lost.

2. **The vehicle glyph stays upright; only the heading arrow rotates.**
   A rotated car icon reads as a crashed car, not a bearing.

3. **Four units are dark on purpose** (`patrol-103`, `moto-202`, `patrol-111`,
   `officer-306`). They hold a last known position and read NO SIGNAL. That is
   the monitoring half of the demo, not a bug. They are never streamed by the
   feeder — restarting it must not turn them green.

4. **Speed is knots.** Again, because it is always the bug.

5. **Location text is derived locally** from a ~50-entry Dhaka landmark table
   ("560 m SE of Karwan Bazar"). Deliberately not reverse geocoding: instant, no
   API key, cannot rate-limit mid-demo. Swap in Nominatim/Google later if
   street-level addresses are wanted — one function, `describePlace()`.

6. **Labels hide below zoom 13** and every other unit flips its name plate above
   the badge. With 23 units at city zoom it is otherwise a wall of text.

---

## 6. Config and environment

| Env | Meaning | it_vm today |
|---|---|---|
| `TRACCAR_URL` | Traccar REST base | `http://10.10.185.1:7083` |
| `TRACCAR_USER` | admin email (Traccar logs in by **email**, not name) | `admin999@999.local` |
| `TRACCAR_PASSWORD_FILE` | file holding the password, chmod 600 | `/etc/orchestrix/traccar.pw` |

The fleet is defined in **`config/units.json`** — one entry per unit, including
`incharge`, `phone`, `station`, `shift`, `crew`, `plate`, `callsign`, `area`.
`scripts/seed_resources.py` pushes it into Traccar (native `contact`/`phone`/
`model` columns, the rest as device attributes) and is idempotent. Adding a unit
is one JSON block and a re-run.

---

## 7. Definition of done for the merge

- [ ] Server-side proxy route in the React app; **no Traccar credentials in the
      browser**, no CORS wildcard on the container
- [ ] `useFleet()` polling (or WebSocket) with cleanup on unmount
- [ ] Panel + map render with the meet project's tokens, not ours
- [ ] `Live Tracking` button opens full-screen; `invalidateSize()` after open
- [ ] `?unit=`/`initialUnit` deep link works from a case
- [ ] `status !== "online"` used everywhere; knots converted
- [ ] Standalone `:7085` (`dashboard-999.service`) decommissioned
- [ ] Traccar `:7083` kept, admin-only

---

## 8. Open questions for whoever picks this up

1. **Which meet design tokens?** I have not seen that project, so §4 gives a
   token contract rather than exact values. Point me at its palette/spacing and
   I can produce the themed component directly.
2. **Auth model** — does the CRM proxy Traccar with one service account, or map
   CRM users to Traccar users? One service account is far simpler and is what
   the standalone dashboard does.
3. **Case → unit linkage.** `?unit=` expects Traccar's `uniqueId`
   (`patrol-101`). The CRM case record needs to store that string against the
   dispatched unit.
