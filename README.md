# traccar-prototype-for-999

**Goal.** A small, working demo we can show to BD-Police: a live map dashboard
where patrol cars, motorcycles and foot officers move in real time. Nothing is
real — the vehicles are fake and a small feeder service streams mock GPS
positions non-stop. But on screen it looks exactly like a live fleet.

**The engine is Traccar** (open source, Apache-2.0, [traccar.org](https://www.traccar.org)).
We do not write a tracking server; we only feed it fake positions and show its map.

```
mobility-feeder (python, systemd)          Traccar (docker on it_vm)
  streams fake lat/lon every 2s   ──HTTP──►  :7094 position ingest (OsmAnd)
  one loop route per unit                    :7093 web UI + REST + WebSocket
                                                 │
                                                 ▼
                              dashboard: Traccar's own map (day 1)
                              or our Leaflet page on :7095 (no API key)
```

This repo is the runnable form of the Trilium note of the same name; the notes
are preserved verbatim under `traccar-prototype-for-999/` and converted, with
corrections, into `docs/`.

---

## Quick start

### On it_vm (the real target)

Prerequisites: WireGuard connected (`./wg-connect.sh btcl/clientX.conf`), ssh to
it_vm, docker present. No GPS hardware, no SIM, no Google key.

```bash
scp -r traccar-prototype-for-999 it_vm:/opt/999-demo
ssh it_vm
cd /opt/999-demo
cp .env.example .env && $EDITOR .env          # set BIND_ADDR=10.10.185.1

sudo ./scripts/install-traccar.sh                                         # 1. server
sudo python3 scripts/bootstrap_admin.py --password-file /etc/orchestrix/traccar.pw   # 2. admin
sudo python3 scripts/configure_ui.py                                      # 3. map defaults
sudo python3 scripts/seed_resources.py                                    # 4. units
sudo ./scripts/install-feeder.sh                                          # 5. movement
sudo ./scripts/install-dashboard.sh                                       # 6. our dashboard
python3 scripts/verify.py                                                 # 7. check
```

> **Do not skip step 3.** Without it Traccar's own map at `:7083` renders as a
> blank rectangle — its default LocationIQ layer serves empty tiles and logs no
> error. See `docs/01`.

Then open `http://10.10.185.1:7093`. Optional own dashboard:

```bash
python3 dashboard/serve.py --password-file /etc/orchestrix/traccar.pw   # :7095
```

### On a Windows laptop (rehearsal / development)

```powershell
.\run-local.ps1 -Verify      # everything on 127.0.0.1, then the four checks
.\run-local.ps1 -Down        # stop and wipe
```

---

## Ports

Bound to `$BIND_ADDR` only — **never 0.0.0.0** (house rule).

| Port | What | it_vm actual |
|---|---|---|
| 7093 | Traccar web UI + REST API (container 8082) | **7083** |
| 7094 | Position ingest, OsmAnd protocol (container 5055) | **7084** |
| 7095 | Our dashboard + read-only Traccar proxy (optional) | **7085** |

> **it_vm does not use the documented 7093/7094.** Port 7093 — and 7090, 7091,
> 7092 — belong to `sl-sync-proxy.service` (secure-link NATS/WS device gateway)
> and its siblings, which have been running for weeks. The deployment therefore
> sits on 7083/7084/7085, set in `/opt/999-demo/.env`. Nothing else about the
> setup changes; every script reads the ports from that file.

## Deployed on it_vm — 2026-07-25

Live at **http://10.10.185.1:7083** (Traccar UI) and
**http://10.10.185.1:7085** (our dashboard), reachable over WireGuard.
Log in with `admin999@999.local`; the password is in
`/etc/orchestrix/traccar.pw` on the host (chmod 600, root-owned).

| Piece | Where | Survives reboot |
|---|---|---|
| Traccar | docker, compose project `traccar999`, `/opt/999-demo` | `restart: unless-stopped` |
| H2 database | `/opt/traccar/data` on the host | yes |
| Feeder | `mobility-feeder.service` → `/opt/mobility-feeder` | `enabled` |
| Dashboard | `dashboard-999.service` → `/opt/999-demo/dashboard` | `enabled` |

it_vm is a **shared box** — it also runs the Plane CRM dev stack, Kafka, MySQL,
Postgres, MinIO, RabbitMQ, Redis, NATS and OpenBao. Traccar's JVM takes ~1.1 GB
and left roughly **1.7 GB free of 15.8 GB**. That is enough for the demo but
thin; if the box gets tight, `docker stop traccar` frees it instantly and
`docker start traccar` brings the demo back with its data intact.

```bash
# day-to-day, on it_vm
cd /opt/999-demo
sudo python3 scripts/verify.py                  # is the demo ready?
sudo systemctl restart mobility-feeder          # after editing config/units.json
sudo journalctl -u mobility-feeder -f           # watch the stream
```

---

## Done when

All five are checked automatically by `python3 scripts/verify.py`, which exits
non-zero if the demo is not ready:

- [x] `http://10.10.185.1:7083` opens and shows the map
- [x] 6 units exist: **4 green** (online, moving) and **2 red** (NO SIGNAL,
      holding their last known position — see `docs/03`)
- [x] Markers move on the map by themselves — no page refresh
- [x] Stop the feeder for a live unit → it goes red on the dashboard within 60s
- [x] Restarting the feeder does **not** revive the dark units
- [x] `python3 -m unittest discover -s feeder -p 'test_*.py'` — 28 tests pass

---

## Layout

```
config/units.json          the fleet - THE single source of truth
config/traccar.xml         server config (status.timeout=60 for the demo)
config/traccar-ui.css      theme for Traccar's own UI (mounted over styles.css)
docker-compose.yml         the Traccar container
feeder/feeder.py           mock movement stream (stdlib only)
feeder/test_feeder.py      21 tests for the route maths
scripts/install-traccar.sh   1. run the server            (it_vm)
scripts/bootstrap_admin.py   2. create admin999, store the password
scripts/configure_ui.py      3. map layer + centre        (or the map is blank)
scripts/seed_resources.py    4. create the units          (idempotent)
scripts/install-feeder.sh    5. install the systemd unit  (it_vm)
scripts/install-dashboard.sh 6. our dashboard as a service(it_vm)
scripts/verify.py            7. check the "done when" list
dashboard/serve.py         static host + read-only Traccar proxy
dashboard/static/          Leaflet page (default) and Google Maps page
systemd/                   mobility-feeder.service
docs/                      the four notes, converted and corrected
traccar-prototype-for-999/ the original Trilium export, untouched
```

## Adding a unit

One JSON block in `config/units.json` — the seeder and the feeder both read it,
so a unit is defined in exactly one place:

```json
{ "uniqueId": "patrol-112", "name": "Patrol Car 112 - Hazaribagh",
  "area": "Hazaribagh", "category": "car", "speedKmh": 40, "enabled": true,
  "route": [[23.7360, 90.3660], [23.7395, 90.3700], [23.7330, 90.3720]] }
```

`area` is what the dashboard's area search matches on — `seed_resources.py`
copies it into the Traccar device attributes. Add `"signal": "lost"` to make the
unit show as NO SIGNAL at a last known position instead of driving around.

Then `python3 scripts/seed_resources.py && sudo systemctl restart mobility-feeder`.
Routes may be left open — the feeder closes the loop itself.

## Secrets

No password in git, in any script, or on a command line. The admin password is
generated by `bootstrap_admin.py` and written to `/etc/orchestrix/traccar.pw`
(chmod 600, root-owned); everything else reads it from there via
`$TRACCAR_PASSWORD_FILE`. `.env` and `*.pw` are git-ignored.

The OsmAnd ingest on 7094 has **no authentication** — that is the protocol, not
an oversight. It identifies units by their `id`, so anyone who can reach that
port on the WireGuard network can inject positions for a known unit. Acceptable
for a demo on a private network; not for production.

## What changed from the original notes

| # | Note said | Why it changed |
|---|---|---|
| 1 | `config.default` → `./conf/default.xml` | that file does not exist in `traccar/traccar:6.5`; the container restart-loops **with empty logs**. Our config repeats the stock `database.*` entries instead. |
| 2 | units defined in both `curl` and `ROUTES` | one `config/units.json`, read by both — they cannot drift |
| 3 | `(self.seg + 1) % (len(self.route) - 1)` | only in range for explicitly-closed routes, while the note invites you to add open ones. Routes are now closed at load time. |
| 4 | log in as `admin999` | Traccar authenticates on the **email** — `admin999@999.local` |
| 5 | `btoa("admin999:PASSWORD")` in browser JS + `WEB_ORIGIN='*'` | server-side proxy: no credentials in the page, no CORS hole |
| 6 | "the unit goes offline/red" | A silent OsmAnd device reads `unknown` first and only becomes `offline` after much longer — so code must test for **not `online`**, never for `offline`. Our dashboard paints both red and says "no signal"; the stock Traccar UI shows `unknown` as yellow, not red. |
| 7 | `status.timeout` "e.g. 60s" suggested in prose | actually set to 60 in `config/traccar.xml` — the demo beat does not land otherwise |
| 8 | "open `:7093` and you have the demo screen" | **the stock map is blank.** Traccar 6.5's default LocationIQ layer answers 200 with empty 36-byte tiles at city zoom and logs nothing. `scripts/configure_ui.py` switches it to OpenStreetMap and centres on Dhaka. |

## Owner

Any developer can install this alone in ~30 minutes by following `docs/`
top to bottom. Embedding the map into the CRM UI (a "Patrol Units" page) is
omi's task later — the demo does not depend on it.
