# 2. seedResources — create the fake patrol units

*Runnable form of the Trilium note `seedResources (create the fake patrol units)`.*

A "device" in Traccar is any tracked resource — a car, a motorcycle, a person.
We create four fake units for the demo. The `uniqueId` is the key the feeder
uses; the `category` picks the map icon.

## Run it

```bash
sudo python3 scripts/seed_resources.py
python3 scripts/seed_resources.py --dry-run    # show what would change
```

Idempotent — run it as often as you like. Units that already exist are left
alone unless their name or category drifted from `units.json`, in which case
they are updated.

## One place, not two

The original note defined each unit twice: once in a `curl` command and again in
the feeder's `ROUTES` table, with a warning to keep them in sync. Here both read
`config/units.json`:

```json
{
  "uniqueId": "patrol-101",
  "name": "Patrol Car 101 - Motijheel",
  "category": "car",
  "speedKmh": 45,
  "enabled": true,
  "route": [[23.7104, 90.4074], [23.7286, 90.4126], "..."]
}
```

**Adding a unit** = one JSON block + re-run `seed_resources.py` and restart the
feeder. Nothing else. The route may be left open — the feeder closes the loop
itself.

`category` should be one of Traccar's stock icons (`car`, `motorcycle`,
`person`, `truck`, `van`, `bus`, `bicycle`, `scooter`, …); anything else falls
back to the default marker, and the script warns you.

## The equivalent raw REST call

```bash
PASS=$(sudo cat /etc/orchestrix/traccar.pw)
T=http://10.10.185.1:7093

curl -su admin999@999.local:$PASS -H 'Content-Type: application/json' -X POST $T/api/devices \
  -d '{"name":"Patrol Car 101 - Motijheel","uniqueId":"patrol-101","category":"car"}'
```

## Verify

```bash
python3 scripts/verify.py       # checks this and everything after it
```

or by hand:

```bash
curl -su admin999@999.local:$PASS $T/api/devices | python3 -m json.tool | grep -E 'name|uniqueId'
```

Expect the 4 units. In the web UI they appear in the left device list, **grey**
— no data yet. They turn green once the feeder starts.
