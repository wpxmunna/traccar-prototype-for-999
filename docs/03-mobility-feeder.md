# 3. mobilityFeeder — the mock movement stream service

*Runnable form of the Trilium note `mobilityFeeder (the mock movement stream service)`.*

This is the service the demo lives on: it streams mock mobility changes
non-stop. Plain Python 3, standard library only — nothing to install. Each unit
follows an endless loop of real Dhaka road waypoints; every 2 seconds the feeder
moves it forward by its speed, adds tiny jitter (so the trail looks organic),
and pushes the position to Traccar over the OsmAnd protocol — one HTTP GET per
unit per tick.

The `id` in each GET must equal the `uniqueId` created in seedResources — that
is the whole linkage. Both come from `config/units.json`, so they cannot drift.

## Install as a service

```bash
sudo ./scripts/install-feeder.sh
```

Copies `feeder.py` + `units.json` to `/opt/mobility-feeder`, writes
`/etc/orchestrix/traccar.env`, installs and starts the systemd unit. Re-run it
after editing `units.json`.

```bash
journalctl -u mobility-feeder -n 5
# expect: feeding 4 units -> http://10.10.185.1:7094 every 2.0s (patrol-101, ...)
```

No password in `traccar.env`: the OsmAnd ingest identifies units by their `id`
and has no authentication. Only seeding and the dashboard need the admin
password.

The systemd unit runs under `DynamicUser` with `ProtectSystem=strict` and
`RestrictAddressFamilies=AF_INET AF_INET6` — it only ever makes outbound HTTP
calls, so it gets nothing else.

## Run it by hand

```bash
python3 feeder/feeder.py --list                  # the fleet, route length, lap time
python3 feeder/feeder.py --once --dry-run        # one tick, printed, nothing sent
python3 feeder/feeder.py --only patrol-101       # drive a single unit
python3 feeder/feeder.py --tick 1 --verbose      # faster, log every send
```

## How the movement works

- Routes are normalised on load: consecutive duplicate points are dropped and
  the ring is **closed** (last point joined back to the first).
- Segments and their lengths are pre-computed once; each tick advances
  `speed_kmh / 3600 * dt` km along them, crossing as many segment boundaries as
  the step covers.
- Position is a linear interpolation within the current segment, plus ±0.0001°
  of jitter; bearing is the great-circle bearing of the segment.
- `dt` is the **real** elapsed time (clamped to 5 ticks), so a slow network
  makes the fleet skip rather than crawl, and a suspended laptop does not
  teleport it across Dhaka.

> **Bug fixed from the original note.** The note's loop advanced with
> `self.seg = (self.seg + 1) % (len(self.route) - 1)` while indexing
> `self.route[self.seg + 1]`. That is only in range because every route in the
> note happened to repeat its first point at the end. The note then invites you
> to "add a route + a speed — that is all", and an open route walks off the end
> of the list. Closing the ring at load time makes both forms correct.
> `feeder/test_feeder.py::test_open_route_wraps_without_teleport` covers it.

## Verify the stream lands

```bash
python3 scripts/verify.py
```

or by hand — run it twice a few seconds apart, the latitudes must change:

```bash
PASS=$(sudo cat /etc/orchestrix/traccar.pw)
curl -su admin999@999.local:$PASS http://10.10.185.1:7093/api/positions \
  | python3 -m json.tool | grep -E 'deviceId|latitude'
```

## NO SIGNAL units (`"signal": "lost"`)

The demo ships 6 units: **4 live and 2 permanently dark** (`patrol-103`
Dhanmondi, `moto-202` Jatrabari). An all-green screen only tells half the
story; the dark ones show the monitoring half from the moment the map opens.

```json
{ "uniqueId": "patrol-103", "name": "Patrol Car 103 - Dhanmondi",
  "category": "car", "speedKmh": 40, "enabled": true,
  "signal": "lost", "route": [ "..." ] }
```

How it works — and why it is built this way:

- `seed_resources.py` plants **one** position for each dark unit, scattered
  along its own patrol route, and the feeder **never streams them at all**.
- Traccar ages that position past `status.timeout` (60 s) and the unit sits red
  at its last known place, permanently.
- Planting at seed time is deliberate. If the feeder sent it at startup instead,
  every `systemctl restart mobility-feeder` would flash the dark units green for
  a minute — exactly the wrong thing to happen in front of a client. There is a
  regression check for this: restart the feeder and re-run `verify.py`.
- Re-running the seeder is safe: a dark unit that already has a position is left
  alone, so it never gets refreshed back to green.

> **There is no "how many minutes ago" knob.** Traccar stamps `lastUpdate` with
> its own receive time and ignores a backdated `timestamp` in the OsmAnd query,
> so the age shown is simply how long ago the demo was seeded. An earlier
> version of this had a `lostMinutesAgo` field; it did nothing and was removed.

`verify.py` understands the distinction: live units must be online and moving,
dark units must be **not** online yet still hold a position (otherwise they
would not render at all). A dark unit that is somehow still reporting is a
failure, not a pass.

## Demo tricks

| Trick | How |
|---|---|
| **Unit goes down** | set `"enabled": false` on the unit in `units.json` and restart the feeder — it turns offline within `status.timeout` (60s, set in `config/traccar.xml`). Or just `--only` the others. |
| **Rush to a scene** | raise that unit's `speedKmh` to 90 and restart — the marker visibly speeds up while the others keep cruising. |
| **More units** | add a JSON block, re-run `seed_resources.py`, restart the feeder. |
| **Whole fleet dies** | `sudo systemctl stop mobility-feeder` — everything goes red in a minute. |

## Tests

```bash
python3 -m unittest discover -s feeder -p 'test_*.py' -v
```

21 tests: geometry, route normalisation, loop wrap-around, distance-vs-speed
accuracy, stationary units, unreachable ingest, and sanity checks on the shipped
`units.json` (every waypoint inside greater Dhaka, every lap under 40 minutes).

## Later, if we productize

This feeder is replaced by a Spring Boot service (the 999 stack rule) that
consumes real device positions. Traccar and the dashboard do not change — only
the source of the stream.
