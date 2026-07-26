# 1. installTraccar — run the tracking server

*Runnable form of the Trilium note `installTraccar (run the tracking server)`.*

We run Traccar as one docker container. It keeps its data in an embedded H2
database inside a mounted volume — fine for a demo, no MySQL needed.

## Run it

```bash
ssh it_vm
cd /opt/999-demo
cp .env.example .env          # set BIND_ADDR=10.10.185.1
sudo ./scripts/install-traccar.sh
```

That wraps `docker compose up -d`. The equivalent raw command, matching the
original note:

```bash
sudo docker run -d --name traccar --restart unless-stopped \
  -p 10.10.185.1:7093:8082 \
  -p 10.10.185.1:7094:5055 \
  -v /opt/999-demo/config/traccar.xml:/opt/traccar/conf/traccar.xml:ro \
  -v /opt/traccar/data:/opt/traccar/data \
  -v /opt/traccar/logs:/opt/traccar/logs \
  traccar/traccar:6.5
```

We publish **only** 8082 (web) and 5055 (OsmAnd ingest). Traccar supports ~200
device protocols on other ports; we do not expose them — our feeder speaks
OsmAnd, the simplest one (plain HTTP GET).

## Config — `config/traccar.xml`

Mounted over the container's config. Two things matter for the demo:

| key | value | why |
|---|---|---|
| `status.timeout` | `60` | how fast a silent unit turns offline. Traccar's default is 600 (10 min) — far too slow to show the "lost signal" beat live. |
| `web.registration` | `true` | lets `bootstrap_admin.py` create the first (admin) account over REST. |

> **Gotcha, learned the hard way.** `traccar/traccar:6.5` has **no**
> `conf/default.xml` — the defaults are inside the jar. If you add
> `<entry key='config.default'>./conf/default.xml</entry>`, the container
> restart-loops **with completely empty `docker logs` output**. Our
> `traccar.xml` therefore repeats the stock `database.*` entries verbatim
> instead of importing them.

## 2. Create the admin account

```bash
sudo python3 scripts/bootstrap_admin.py --password-file /etc/orchestrix/traccar.pw
```

The first account registered becomes the administrator. The script generates a
20-character password, writes it to `/etc/orchestrix/traccar.pw` (chmod 600,
root-owned) and never prints it — house secrets rule: not in any script, not in
git. Re-running is safe: if the stored password already authenticates it exits
without doing anything.

Doing it by hand instead works too — open the URL, click **Register** — but then
you must put the password in that file yourself, because every later step reads
it from there.

> Traccar authenticates with the **email**, not the display name. The account is
> `admin999` / `admin999@999.local`; log in with the email.

## 3. Make the Traccar UI usable — `configure_ui.py`

```bash
sudo python3 scripts/configure_ui.py
```

**Without this the map at `:7083` is a blank cream rectangle.** Two separate
problems, both fixed here through supported API fields on `/api/server` (and
mirrored onto the admin user) — nothing in the compiled web app is patched:

| Problem | Cause | Fix |
|---|---|---|
| Map is blank | Traccar 6.5 defaults to the `locationIqStreets` layer using a demo LocationIQ key baked into the bundle. That key still returns **HTTP 200 with empty 36-byte vector tiles** at city zoom, so nothing draws and **no error appears in the console**. | `map = osm` — plain OpenStreetMap raster, no key |
| Opens on the whole world | Default centre is 0,0 zoom 0 | `latitude/longitude/zoom` = Dhaka at zoom 11 |

It also sets `activeMapStyles = osm,carto,openTopoMap`, which removes the broken
LocationIQ entry from the layer picker so nobody can select it mid-demo.

> The chosen layer is remembered per browser in `localStorage`
> (`selectedMapStyle`). A browser that has already picked one keeps it — clear
> site data or use the layers button to pick up the new default.

### The look of the panel — `config/traccar-ui.css`

`docker-compose.yml` mounts this over `/opt/traccar/web/styles.css`, which
Traccar's own `index.html` already links. It is Traccar's supported
customisation hook, so the React bundle is untouched; delete the mount line to
get the stock look back.

It gives the device list a cleaner, denser layout: dark slate avatar discs,
bolder names, and the status turned into a coloured pill (**ONLINE** green,
**6 HOURS AGO** red).

Two hard-won rules are written into the top of that file — read them before
editing:

1. **The device list is virtualised.** Every row is absolutely positioned at a
   fixed 72px computed in JavaScript. Changing a row's height, margin or border
   box makes the list misalign. Padding and colour inside the row are safe.
2. **Never lighten the avatar.** Traccar renders the category glyph with
   `filter: brightness(0) invert(1)` — the glyph is forced to *white* because
   the stock disc is mid-grey. Setting the avatar background to white makes
   every vehicle icon silently vanish.

Only stable MUI class names are targeted (`.MuiListItemButton-root`,
`.MuiAvatar-root`, …); the hashed `muiltr-*` / `jss*` names change on every
Traccar release and are deliberately avoided. The status pill derives its tint
from `currentColor` via `color-mix`, so it stays correct for whatever colour
Traccar assigns without hard-coding one.

## 4. Quick health check

```bash
curl -s http://10.10.185.1:7093/api/server | head -c 200   # JSON => server is up
sudo docker logs --tail 20 traccar                        # no stack traces expected
docker compose ps                                         # STATUS should say (healthy)
```

## Troubleshooting

- **Port already in use** → another service took 7093/7094. Pick free 70xx ports
  in `.env`; every script reads them from there.
- **Map tiles grey** → it_vm has no outbound route for OpenStreetMap tiles. The
  demo needs tile downloads.
- **Container restarting, no logs** → almost always `config/traccar.xml`. See
  the gotcha above. Test it standalone:
  `docker run --rm -v $PWD/config/traccar.xml:/opt/traccar/conf/traccar.xml:ro traccar/traccar:6.5`
- **Forgot the admin password** → `docker compose down -v` wipes the database
  volume and you start clean.
