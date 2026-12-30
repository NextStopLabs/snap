# Snap Platform

A unified **map-matching API gateway + operations platform** for two Java
routing engines on one Ubuntu 24.04 host:

| Engine | Purpose | Ports | Service |
|---|---|---|---|
| **OpenRailRouting (ORR)** | rail / metro / tram | 8989 app, 8990 admin | `orr.service` |
| **GraphHopper 11.1** | road / bus / coach | 8991 app, 8992 admin | `graphhopper.service` |

Stack: **Django 5 + Django Ninja + SQLite (WAL)**, custom Django Admin with a
live HTMX operations dashboard, and a dedicated DB-backed import worker
(systemd `snap-worker.service`); no Redis required.

## Layout

```
snap-platform/
├── manage.py
├── setup.sh                     # venv + deps + engine provisioning + seed
├── requirements.txt
├── snap_platform/               # settings / urls / wsgi / asgi
├── core/                        # models, admin dashboard, systemd+health helpers
│   ├── models.py                # RoutingEngine, ModeRouteMapping, ImportJob, ApiKey
│   ├── services/runner.py       # download → import → atomic cache swap → restart
│   ├── services/progress.py     # java stdout → stage/progress parsing
│   └── management/commands/
│       ├── install_engines.py   # provisions jar + config into engines/
│       └── seed_engines.py
├── engines/                     # EVERYTHING engine-related lives here (gitignored)
│   ├── orr/                     #   railway_routing-1.1.jar, config.yml,
│   │   │                        #   graph-cache-global, staging/, logs/
│   │   ├── src/                 #   (only if built from source)
│   │   └── custom_models/       #   custom model JSONs (migrated/added)
│   └── graphhopper/             #   graphhopper-web-11.1.jar, config.yml, …
├── api/                         # Django Ninja: /api/, /api/snap/{mode}, /api/modes, /api/health
├── worker/snap_worker.py        # background import worker (systemd)
├── templates/admin/             # live dashboard (cards, progress bars, log tail)
└── deploy/                      # systemd units, engine config templates,
                                 # nginx + caddy configs, Traefik notes
```

The platform is **self-contained**: engine jars, configs, custom models,
graph caches, staging PBFs and import logs all live inside the project
directory. It provisions its own engines with `manage.py install_engines`
instead of hooking into pre-existing installs (legacy directories are only
used as a convenience source for jars/configs when they exist).

**Engine provisioning sources** (first match wins per engine):
1. already present in `engines/<slug>/`
2. copy from `/root/OpenRailRouting` / `/root/GraphHopper` (unless `--no-legacy`)
3. GraphHopper: download the official 11.1 release jar from GitHub
4. ORR: build from source (`git clone` + `mvn package`; ORR publishes no jar
   assets), or pass `--orr-jar /path/to/railway_routing-1.1.jar`

## Public API

Docs: `https://snap.nextstoplabs.org/api/docs` (auto-generated OpenAPI)

### Unified map matching: `POST /api/snap/{mode}`

`{mode}` ∈ `rail | metro | tram | road | bus | coach` (mapped to engine +
profile in Django Admin via **ModeRouteMapping**).

Every mode carries its own tuning values (stored per mode in SQLite, editable
live in Django Admin → *Mode route mappings*; see the Admin section below):

| Setting | Meaning |
|---|---|
| `default_gps_accuracy` | meters passed to `/match` (5.0 = exact stop pins, 15-25 = noisy live GPS) |
| `transition_probability_beta` | HMM transition beta (higher = penalizes detours/lane jumps more) |
| `max_visited_nodes` | max nodes searched between consecutive points (default 3000) |
| `endpoint_type` | `match` (HMM map matching) or `route` (point-to-point via `/route`) |
| `dynamic_custom_model_json` | optional per-request GraphHopper `custom_model` |
| `allow_request_override` | whether callers may override `gps_accuracy` per request |

**JSON input** (converted internally to GPX 1.1):

```json
POST /api/snap/rail
{
  "points": [
    {"lat": 51.5074, "lon": -0.1278, "timestamp": "2026-12-29T02:00:00Z"},
    {"lat": 51.5081, "lon": -0.1265, "timestamp": "2026-12-29T02:00:10Z"}
  ],
  "gps_accuracy": 20,
  "profile_override": null
}
```

`gps_accuracy` is optional: when omitted, the mode's `default_gps_accuracy`
from Django Admin is used; when provided it is honored only if the mode has
`allow_request_override` enabled.

**Raw GPX input**: `Content-Type: application/gpx+xml`, body = GPX document
(forwarded directly to the upstream `/match` endpoint).

Upstream calls (per the mode's stored settings):

- `endpoint_type=match`:
  `POST /match?profile=<mapped>&type=json&gps_accuracy=<n>&beta=<b>&max_visited_nodes=<m>&points_encoded=false`
  (engines that don't implement `beta` simply ignore it as an unknown hint).
- `endpoint_type=route`:
  `GET /route?point=<lat,lon>&…&profile=<mapped>&points_encoded=false` — used
  for connecting sparse stops (e.g. bus stops) directly instead of dense GPS
  traces. (GraphHopper 11's `POST /route` accepts only a JSON body, so the
  classic point-list request uses GET; with a `custom_model` set, the request
  becomes `POST /route` with a JSON body, which is the only way GH flex
  accepts dynamic custom models.)

**Unified response:**

```json
{
  "mode": "rail",
  "engine": "orr",
  "profile": "rail",
  "matched_geometry": {"type": "LineString", "coordinates": [[-0.1278, 51.5074], ...]},
  "distance_meters": 1234.5,
  "time_ms": 90500,
  "snapped_points": [
    {"lat": 51.5074, "lon": -0.1278, "snapped_lat": 51.50741, "snapped_lon": -0.12779, "edge_id": null}
  ],
  "gps_accuracy": 20,
  "applied_settings": {
    "gps_accuracy": 20.0,
    "beta": 2.0,
    "max_visited_nodes": 3000,
    "endpoint_type": "match",
    "custom_model": null,
    "gps_accuracy_source": "request",
    "engine": "orr",
    "profile": "rail"
  }
}
```

`applied_settings` reports the exact tuning that produced the snap so the
frontend can display it; `gps_accuracy_source` is `request` or `admin`.
The active mapping is cached for 10 seconds and invalidated immediately on
every Admin save, so tuning changes apply to the next request.
Add `?debug=true` to include `raw_engine_response`.

### Metadata

- `GET /api/modes`: configured modes, mapped engines, live upstream health
- `GET /api/health`: gateway status, engine health, disk/memory

### Auth & rate limiting

- Every request to `/api/snap/{mode}` and `/api/modes` requires an API key:
  `X-API-Key: <key>` (or `Authorization: Bearer <key>`), **unless** the
  request comes from an authorized first-party context — browsers send
  `Sec-Fetch-Site: same-origin`, or an `Origin`/`Referer` host matching an
  authorized domain. Authorized domains come
  from Django Admin → Authorized domains and the `SNAP_PUBLIC_ORIGINS` env
  var (comma separated, defaults to `ALLOWED_HOSTS`); both allowlists apply.
  Unauthenticated calls from elsewhere get `401`; unknown/inactive keys get
  `403`.
- Admin-managed domains accept a bare hostname (`snap.example.com`) or a
  pasted URL (reduced to the hostname); "include subdomains" covers every
  subdomain of the host.
- Create keys in Django Admin (API keys) with an optional per-key rate limit
  (`rate_limit_per_minute`, 0 = unlimited).
- `GET /health` stays public for monitoring.
- Before deploying: create the first key in Django Admin and distribute it;
  with no keys in the DB, third-party clients are rejected outright.

## Admin operations dashboard (`/admin/`)

- Live status cards per engine: systemd state, uptime, `/health` check +
  latency, RAM (psutil), ports, heaps; host disk usage bar.
- Active import jobs with 2s-polled progress bars, live 50-line log tail,
  and a **Cancel Import** button (kills the worker's process group).
- Quick-launch form: preset dropdown (England, Great Britain, Europe,
  Global Planet) or any custom Geofabrik/planet URL.
- **Mode route mappings** (per-mode tuning): edit `default_gps_accuracy`,
  `transition_probability_beta`, `endpoint_type` and `is_active` directly in
  the changelist table (`list_editable`) — e.g. drop `bus` from 20.0 to 5.0
  in one click — or open a record for the grouped form (Routing Target /
  Map-Matching Precision Tuning / Advanced Dynamic Custom Model with a
  pretty-printed, validated JSON widget).
- **Quick Test Snap**: select a mapping → *Quick Test Snap* action (or the
  button on the change form) → paste 2-5 `lat,lon` lines → **Test Snap** →
  the page shows the applied settings, snapped GeoJSON/polyline, snapped
  points and distance, using the saved `default_gps_accuracy` (an optional
  accuracy field is prefilled with it for quick experimentation).

### Seed presets

`manage.py seed_engines` (re)applies the default per-mode presets:

| Mode | Engine / profile | `endpoint_type` | `gps_accuracy` | `beta` | `max_visited_nodes` |
|---|---|---|---|---|---|
| `bus` | graphhopper / `bus` | match | **5.0** (prevents parallel bay jumps at bus stations/airports) | 2.0 | 3000 |
| `road` | graphhopper / `bus` | match | 15.0 | 2.0 | 3000 |
| `coach` | graphhopper / `bus` | match | 15.0 | 2.0 | 3000 |
| `rail` | orr / `rail` | match | 15.0 | 2.0 | 3000 |
| `metro` | orr / `tramtrain` | match | **10.0** | 2.0 | 3000 |
| `tram` | orr / `tramtrain` | match | 10.0 | 2.0 | 3000 |

By default re-running the seed **resets** these values (idempotent presets);
pass `--keep-tuning` to preserve admin-tuned values on existing mappings
(presets are then only applied to newly created mappings).

## Import workflow (safe atomic cache swap)

1. **Pre-flight**: HEAD the PBF for `Content-Length`; abort unless
   `free >= 2.5 × pbf_size` (`shutil.disk_usage("/")`).
2. **Download** → `<working_dir>/staging/planet-new.osm.pbf`, streamed with
   live `Content-Length` vs bytes-written progress (0-30%).
3. **Import** while the live service keeps serving traffic:
   `java -Xmx<java_heap_import> -jar <jar> import config-import-<id>.yml`
   where the temp config points `graph.location` at `<cache>-new` and the
   reader at the staging PBF (30-90%). Stdout is parsed line-by-line into
   `current_stage` ("Pass 1: Nodes", "Pass 2: Ways", "Subnetwork cleanup",
   …) and `progress_percent`.
4. **Swap** only after exit code 0: stop `<service>`, move
   `graph-cache-global → graph-cache-global.backup`, `graph-cache-new →
   graph-cache-global`, delete staging PBF (if `delete_pbf_after_import`),
   start the service and wait for health (90-100%). On failure the old cache
   is restored automatically.

## Server deployment (Ubuntu 24.04 as root)

```bash
# 1. Copy the project to the server
rsync -a snap-platform/ root@server:/root/snap-platform/

# 2. Run setup (venv, deps, migrate, collectstatic, engine provisioning, seed)
cd /root/snap-platform && ./setup.sh

# 3. Java + build tools (engines are Java; ORR is built from source)
apt install -y openjdk-21-jre-headless git maven
./venv/bin/python manage.py install_engines     # or: ./setup.sh (re-run)
./venv/bin/python manage.py seed_engines

# 4. Create superuser
./venv/bin/python manage.py createsuperuser

# 5. Install systemd units (see setup.sh output)
cp deploy/systemd/*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now orr graphhopper snap-worker snap-platform

# 6. Queue the FIRST graph import from the admin; the engines have no graph
#    until you import one (admin → Launch New Import → England preset).

# 7. Reverse proxy + HTTPS (pick one):
cp deploy/nginx/snap-nextstoplabs.conf /etc/nginx/sites-available/
ln -sf /etc/nginx/sites-available/snap-nextstoplabs.conf /etc/nginx/sites-enabled/
nginx -t && systemctl reload nginx
certbot --nginx -d snap.nextstoplabs.org     # or use deploy/caddy/Caddyfile
```

Note: the engine configs (written from `deploy/engine_templates/`) bind
0.0.0.0 so Docker reverse proxies (Traefik via `host.docker.internal`) can
reach ports 8989/8991; close those ports in the edge firewall.

## Local development

```bash
python3 -m venv venv && venv/bin/pip install -r requirements.txt
venv/bin/python manage.py migrate
venv/bin/python manage.py seed_engines        # paths point at /root/… (server)
venv/bin/python manage.py createsuperuser
venv/bin/python manage.py runserver
# worker in a second terminal:
venv/bin/python worker/snap_worker.py
```

Tests (mocked upstream engines, scratch DB):

```bash
venv/bin/python manage.py test
```

## Notes

- SQLite runs in **WAL** mode with `busy_timeout=10000` (set on every
  connection in `core/apps.py`) so the web app and worker write concurrently.
- `systemctl` calls degrade gracefully on non-systemd machines (local dev):
  service state shows `unknown` and health checks simply fail.
- The worker survives web restarts (systemd `snap-worker.service`) and marks
  orphaned in-flight jobs `FAILED` on startup.
