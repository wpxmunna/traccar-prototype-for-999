# 4. dashboardAndDemoScript — what BD-Police sees

*Runnable form of the Trilium note `dashboardAndDemoScript (what bd-police sees)`.*

## Option A — Traccar's own web UI (zero extra work)

Open `http://10.10.185.1:7093`, log in as `admin999@999.local`, and you have the
demo screen: device list on the left (green = online), moving markers on the
map, live updates over WebSocket — no refresh. Click a unit to follow it;
**Reports → Route** replays where a unit drove — good for the "full lifecycle"
talk.

## Option B — our own dashboard (`:7095`)

```bash
python3 dashboard/serve.py --password-file /etc/orchestrix/traccar.pw
```

Leaflet + OpenStreetMap, **no API key**. Dark glass control-room styling,
4-minute breadcrumb trails, click a unit to follow it, and a live
online / no-signal counter.

Colour is used to carry meaning, not decoration: a cyan-to-blue accent for
anything interactive, **green** for a healthy unit (with a slow pulse on the
status dot so a live screen never looks frozen), **red** for a lost one. The
counter tiles are tinted the same green and red, so the health of the fleet is
readable from across the room without reading a single word.

### The panel floats in front of the map, and collapses

The map is full-bleed; the unit panel is a translucent glass card sitting on top
of it (`backdrop-filter: blur`), so the city reads through the panel instead of
being cut off by a solid column.

| To | Do |
|---|---|
| Hide the panel | the **&#10094;** button in its header, or press **B** |
| Bring it back | the **&#9776;** button top-left, or press **B** |
| Bring it back *and* jump to a unit | **click that vehicle on the map** — the panel reopens and scrolls to its row |

The state is remembered in `localStorage`, and `?panel=closed` opens straight
onto a bare map — useful for a wall display where nobody will click anything.

Leaflet is told to `invalidateSize()` after the slide finishes; without that the
map keeps the old viewport width and the tiles tear.

### Finding a unit (23 units is too many to scan by eye)

A search box and filter chips sit above the unit list.

- **Type anything** — unit name, `uniqueId`, type or area:
  `mirpur`, `101`, `moto`, `officer`, `dhanmondi`. Terms are ANDed, so
  `mirpur moto` narrows rather than widens, and matched text is highlighted in
  the list so it is obvious *why* a row matched.
- **Filter chips** — All / Cars / Bikes / Officers / **No signal**. The last one
  answers "which units have we lost?" in one click.
- **On the map**, non-matching units fade to 22% grey instead of vanishing, so
  the operator keeps a sense of the whole fleet while the matches stand out and
  keep their name plates at any zoom.
- **Enter** zooms to the current matches (one match → zoom to it; several → fit
  them all). **Esc** or the × clears. **/** focuses the box from anywhere.
- **The view is linkable** — `?q=` and `?filter=` prefill it:
  `http://10.10.185.1:7085/?q=mirpur`, `…/?filter=nosignal`,
  `…/?q=101&filter=car`. Useful for parking a filtered screen on a second
  monitor during the demo.

Area is **not** scraped out of the display name. Each unit carries an `area`
field in `config/units.json`, which `seed_resources.py` writes into the Traccar
device's `attributes`, so the dashboard reads it straight off `/api/devices`.
Adding an area to a new unit is one more line in the JSON.

### Marker design (built to be readable from across a room)

- **44 px white disc** carrying the vehicle glyph — 🚓 car, 🏍️ motorcycle,
  👮 foot officer — so it reads against any map tile.
- The **glyph stays upright and only the arrow rotates**. A rotated car emoji
  reads as a crashed car, not a heading, so heading is a separate triangle
  orbiting the badge.
- **Green ring + pulsing halo when live; red ring, greyed glyph and no speed
  when the signal is lost** — that is demo beat 3, visible at a glance.
- Name plate under each badge (`UNIT 101 · 45 km/h`). Units that patrol close
  together — the Paltan foot officer sits about 1 km from the Motijheel car —
  would stack their plates, so **odd-numbered units flip their plate above the
  badge** instead of below.
- The basemap is desaturated (`grayscale(.45)`) so the coloured units carry the
  eye, and the map **auto-frames the whole fleet** on first load rather than
  guessing a city-wide zoom.

Traccar's own UI draws its icons from each device's `category`, which
`seed_resources.py` already sets — so cars, the motorcycle and the officer are
distinct there too, without any extra work.

`dashboard/serve.py` also removes two problems from the original note's page:

| Original | Here |
|---|---|
| `btoa("admin999:PASSWORD")` in browser JavaScript | credentials injected server-side; the browser never sees them |
| needed `WEB_ORIGIN='*'` on the container to dodge CORS | same-origin `/api/*`, so no CORS hole |

The proxy relays exactly three GET paths — `/api/server`, `/api/devices`,
`/api/positions`. Anything else gets 403. Nothing can be written through it.

**If the client insists on Google Maps:** `http://…:7095/google-maps.html`, and
put your key in the last `<script>` tag. Same proxy, so still no password in the
page and still no CORS setting on the container.

## The demo script (what we say to BD-Police)

1. **"Every response resource — car, motorcycle, officer — is visible live."**
   *(show the map, markers moving)*
2. **"A 999 case is dispatched to the nearest unit."**
   *(point at Patrol 101 heading toward Motijheel — ties into the case
   DISPATCHED state in our CRM)*
3. **"And we already know which units we have lost."**
   *(point at the counter: 4 online, 2 no signal. Patrol 103 in Dhanmondi and
   Moto 202 in Jatrabari sit red at their last known position — the control
   room knows where they were last seen, not just that they are gone)*
4. **"If a unit loses signal now, we see it at once."**
   *(stop a live unit's feed — it goes red within 60 seconds, in front of them)*
5. **"And we replay any unit's route for the case record."**
   *(Traccar UI → Reports → Route)*

Beat 3 is free — those two units are dark from the moment the map opens, so the
monitoring story lands without stopping anything. Beat 4 then proves it happens
live.

### Running beat 3 live

```bash
# on it_vm, in another terminal
sudo systemctl stop mobility-feeder     # whole fleet goes dark
# or just one unit:
python3 feeder/feeder.py --only patrol-102 --only moto-201 --only officer-301
```

Within `status.timeout` (60s) the unit turns red on our dashboard and its list
row switches from speed/position to **"no signal 1m"**. Restart the feeder and
it goes green again within 2 seconds.

> **Say "no signal", not "offline".** A silent OsmAnd device does not go
> straight to `offline`. Traccar walks it through **`online` → `unknown`**
> (after `status.timeout`, 60s) **→ `offline`** only after it has been quiet a
> good deal longer. Both non-online states were observed on it_vm in the same
> API response: a unit dark for 2 minutes read `unknown`, one dark for 18
> minutes read `offline`.
>
> So **never test for `offline`** — test for *not* `online`. That is what
> `verify.py` and the dashboard both do. In the **stock Traccar UI** `unknown`
> renders yellow/grey rather than red; our dashboard deliberately paints every
> non-online unit red and labels it "no signal", because for a control room the
> distinction is meaningless — the unit is lost either way. Verified end to end:
> a unit went `unknown` 60s after its feed stopped and back to `online` 2s after
> it resumed.

## Later: inside the CRM

omi embeds this as a "Patrol Units" page in the plane UI (the same polling code
inside a React component — point it at `/api/devices` and `/api/positions`), and
the case form links the assigned unit, so DISPATCHED shows the car actually
moving toward the caller. Not needed for the first client demo.
