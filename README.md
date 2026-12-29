# Snap Platform

A unified **map-matching API gateway + operations platform** for two Java
routing engines on one Ubuntu 24.04 host:

| Engine | Purpose | Ports | Service |
|---|---|---|---|
| **OpenRailRouting (ORR)** | rail / metro / tram | 8989 app, 8990 admin | `orr.service` |
| **GraphHopper 11.1** | road / bus / coach | 8991 app, 8992 admin | `graphhopper.service` |

Stack: **Django 5 + Django Ninja + SQLite (WAL)**, custom Django Admin with a
live HTMX operations dashboard, and a dedicated DB-backed import worker
(systemd `snap-worker.service`) — no Redis required.

## Layout

```
snap-platform/
├── manage.py
├── setup.sh                     # venv + migrations + seed + instructions
├── requirements.txt
├── snap_platform/               # settings / urls / wsgi / asgi
├── core/                        # models, admin dashboard, systemd+health helpers
│   ├── models.py                # RoutingEngine, ModeRouteMapping, ImportJob, ApiKey
│   ├── services/runner.py       # download → import → atomic cache swap → restart
│   ├── services/progress.py     # java stdout → stage/progress parsing
│   └── management/commands/seed_engines.py
├── api/                         # Django Ninja: /api/snap/{mode}, /api/modes, /api/health
├── worker/snap_worker.py        # background import worker (systemd)
├── templates/admin/             # live dashboard (cards, progress bars, log tail)
└── deploy/                      # systemd units, nginx + caddy configs
```

## Public API

Docs: `https://snap.nextstoplabs.org/api/docs` (auto-generated OpenAPI)

### Unified map matching — `POST /api/snap/{mode}`

`{mode}` ∈ `rail | metro | tram | road | bus | coach` (mapped to engine +
profile in Django Admin via **ModeRouteMapping**).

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

**Raw GPX input**: `Content-Type: application/gpx+xml`, body = GPX document
(forwarded directly to the upstream `/match` endpoint).

The engine is called as
`POST /match?profile=<mapped>&type=json&gps_accuracy=<n>&points_encoded=false`.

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
  "gps_accuracy": 20
}
```

Add `?debug=true` to include `raw_engine_response`.

### Metadata

- `GET /api/modes` — configured modes, mapped engines, live upstream health
- `GET /api/health` — gateway status, engine health, disk/memory

### Auth & rate limiting

- With **no active `ApiKey`** records: public access, rate limited per IP
  (`SNAP_ANONYMOUS_RATE_LIMIT_PER_MIN`, default 60/min).
- Create an API key in Django Admin → the gateway immediately requires
  `X-API-Key: <key>` (or `Authorization: Bearer <key>`), with per-key limits.

## Admin operations dashboard (`/admin/`)

- Live status cards per engine: systemd state, uptime, `/health` check +
  latency, RAM (psutil), ports, heaps; host disk usage bar.
- Active import jobs with 2s-polled progress bars, live 50-line log tail,
  and a **Cancel Import** button (kills the worker's process group).
- Quick-launch form: preset dropdown (England, Great Britain, Europe,
  Global Planet) or any custom Geofabrik/planet URL.

## Import workflow (safe atomic cache swap)

1. **Pre-flight**: HEAD the PBF for `Content-Length`; abort unless
   `free >= 2.5 × pbf_size` (`shutil.disk_usage("/")`).
2. **Download** → `<working_dir>/staging/planet-new.osm.pbf`, streamed with
   live `Content-Length` vs bytes-written progress (0–30%).
3. **Import** while the live service keeps serving traffic:
   `java -Xmx<java_heap_import> -jar <jar> import config-import-<id>.yml`
   where the temp config points `graph.location` at `<cache>-new` and the
   reader at the staging PBF (30–90%). Stdout is parsed line-by-line into
   `current_stage` ("Pass 1: Nodes", "Pass 2: Ways", "Subnetwork cleanup",
   …) and `progress_percent`.
4. **Swap** only after exit code 0: stop `<service>`, move
   `graph-cache-global → graph-cache-global.backup`, `graph-cache-new →
   graph-cache-global`, delete staging PBF (if `delete_pbf_after_import`),
   start the service and wait for health (90–100%). On failure the old cache
   is restored automatically.

## Server deployment (Ubuntu 24.04 as root)

```bash
# 1. Copy the project to the server
rsync -a snap-platform/ root@server:/root/snap-platform/

# 2. Run setup
cd /root/snap-platform && ./setup.sh

# 3. Create superuser
/root/snap-platform/venv/bin/python manage.py createsuperuser

# 4. Install systemd units (see setup.sh output)
cp deploy/systemd/*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now orr graphhopper snap-worker snap-platform

# 5. Reverse proxy + HTTPS
cp deploy/nginx/snap-nextstoplabs.conf /etc/nginx/sites-available/
ln -sf /etc/nginx/sites-available/snap-nextstoplabs.conf /etc/nginx/sites-enabled/
nginx -t && systemctl reload nginx
certbot --nginx -d snap.nextstoplabs.org     # or use deploy/caddy/Caddyfile
```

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

## Notes

- SQLite runs in **WAL** mode with `busy_timeout=10000` (set on every
  connection in `core/apps.py`) so the web app and worker write concurrently.
- `systemctl` calls degrade gracefully on non-systemd machines (local dev):
  service state shows `unknown` and health checks simply fail.
- The worker survives web restarts (systemd `snap-worker.service`) and marks
  orphaned in-flight jobs `FAILED` on startup.
