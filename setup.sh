#!/usr/bin/env bash
#
# snap-platform setup script (Ubuntu 24.04, run as root on the target server)
#
#   1. Creates a Python venv and installs dependencies
#   2. Runs migrations (SQLite, WAL mode)
#   3. Collects static files for the admin dashboard
#   4. Seeds RoutingEngine + ModeRouteMapping records
#   5. Prints instructions for creating a superuser + installing systemd units
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

PYTHON_BIN="${PYTHON_BIN:-python3}"

echo "==> snap-platform setup in $SCRIPT_DIR"

if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    echo "ERROR: $PYTHON_BIN not found. Install python3 (>= 3.11) first:" >&2
    echo "  apt update && apt install -y python3 python3-venv python3-pip" >&2
    exit 1
fi

echo "==> Creating virtual environment (venv/)"
if [ ! -d venv ]; then
    "$PYTHON_BIN" -m venv venv
fi

echo "==> Installing dependencies"
./venv/bin/pip install --upgrade pip wheel >/dev/null
./venv/bin/pip install -r requirements.txt

echo "==> Preparing directories"
mkdir -p logs

echo "==> Running migrations"
./venv/bin/python manage.py migrate --noinput

echo "==> Collecting static files"
./venv/bin/python manage.py collectstatic --noinput >/dev/null

echo "==> Seeding engines and mode mappings"
./venv/bin/python manage.py seed_engines

cat <<'EOF'

============================================================
snap-platform setup complete.

Next steps (run these manually as root):

1. Create the Django superuser:
       /root/snap-platform/venv/bin/python manage.py createsuperuser

2. Install systemd units:
       cp deploy/systemd/orr.service               /etc/systemd/system/orr.service
       cp deploy/systemd/graphhopper.service       /etc/systemd/system/graphhopper.service
       cp deploy/systemd/snap-platform.service     /etc/systemd/system/snap-platform.service
       cp deploy/systemd/snap-worker.service       /etc/systemd/system/snap-worker.service
       systemctl daemon-reload
       systemctl enable --now orr graphhopper snap-worker snap-platform

3. Reverse proxy + HTTPS (pick one):
   Nginx:
       cp deploy/nginx/snap-nextstoplabs.conf /etc/nginx/sites-available/
       ln -sf /etc/nginx/sites-available/snap-nextstoplabs.conf /etc/nginx/sites-enabled/
       nginx -t && systemctl reload nginx
       certbot --nginx -d snap.nextstoplabs.org
   Caddy:
       cp deploy/caddy/Caddyfile /etc/caddy/Caddyfile
       systemctl reload caddy      # HTTPS is automatic

4. Verify:
       curl http://127.0.0.1:8000/api/health
       open https://snap.nextstoplabs.org/admin/      # operations dashboard
       open https://snap.nextstoplabs.org/api/docs    # OpenAPI docs

Notes:
- The web app binds to 127.0.0.1:8000 (Gunicorn); expose via the proxy only.
- The import worker (snap-worker.service) handles PBF downloads + java
  imports so they survive web restarts. Queue imports from the admin.
- If your ORR jar requires a different start command (e.g. not `server`),
  adjust /etc/systemd/system/orr.service ExecStart accordingly.
============================================================
EOF

echo "==> Done."
