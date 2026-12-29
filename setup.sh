#!/usr/bin/env bash
#
# snap-platform setup script (Ubuntu 24.04, run as root on the target server)
#
#   1. Detects (or creates) the Python virtualenv
#      - uses ./.venv if it already exists, otherwise creates ./venv
#      - override with: VENV_DIR=/some/path ./setup.sh
#   2. Installs dependencies
#   3. Runs migrations (SQLite, WAL mode)
#   4. Collects static files for the admin dashboard
#   5. Seeds RoutingEngine + ModeRouteMapping records
#   6. --install-services  installs + enables the systemd units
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

# ---------------------------------------------------------------------------
# virtualenv: reuse .venv or venv if usable, otherwise create venv/
# ---------------------------------------------------------------------------
if [ -x ".venv/bin/pip" ]; then
    VENV_DIR=".venv"
    echo "==> Using existing virtual environment (.venv)"
elif [ -x "venv/bin/pip" ]; then
    VENV_DIR="venv"
    echo "==> Using existing virtual environment (venv)"
else
    VENV_DIR="venv"
    echo "==> Creating virtual environment (venv/)"
    "$PYTHON_BIN" -m venv "$VENV_DIR"
fi
PIP="$SCRIPT_DIR/$VENV_DIR/bin/pip"
PY="$SCRIPT_DIR/$VENV_DIR/bin/python"

echo "==> Installing dependencies"
"$PIP" install --upgrade pip wheel >/dev/null
"$PIP" install -r requirements.txt

echo "==> Preparing directories"
mkdir -p logs

echo "==> Running migrations"
"$PY" manage.py migrate --noinput

echo "==> Collecting static files"
"$PY" manage.py collectstatic --noinput >/dev/null

echo "==> Provisioning engines into engines/ (jar + config)"
if ! "$PY" manage.py install_engines; then
    echo "WARNING: engine provisioning incomplete — see message above." >&2
    echo "         ORR needs maven (apt install -y git maven) or --orr-jar; GraphHopper" >&2
    echo "         jar is downloaded from GitHub releases automatically." >&2
fi

echo "==> Seeding engines and mode mappings"
"$PY" manage.py seed_engines

# ---------------------------------------------------------------------------
# Optional: install systemd units (--install-services)
# ---------------------------------------------------------------------------
if [ "${1:-}" = "--install-services" ]; then
    if ! command -v systemctl >/dev/null 2>&1; then
        echo "WARNING: systemctl not available (not a systemd host) — skipping service install."
    elif [ "$(id -u)" -ne 0 ]; then
        echo "WARNING: not running as root — systemd install skipped."
        echo "         Re-run as root:  sudo $0 --install-services"
    else
        echo "==> Installing systemd units"
        for unit in orr graphhopper snap-platform snap-worker; do
            # NOTE: the venv-specific rule must run FIRST — after the generic
            # /root/snap-platform rewrite, the venv path no longer matches.
            sed "s|/root/snap-platform/venv|$SCRIPT_DIR/$VENV_DIR|g; s|/root/snap-platform|$SCRIPT_DIR|g" \
                deploy/systemd/$unit.service > /etc/systemd/system/$unit.service
            echo "    installed /etc/systemd/system/$unit.service"
        done
        if [ ! -x "$SCRIPT_DIR/$VENV_DIR/bin/gunicorn" ]; then
            echo "WARNING: $SCRIPT_DIR/$VENV_DIR/bin/gunicorn not found!"
            echo "         snap-platform.service will fail (203/EXEC)."
            echo "         Re-run './setup.sh' to install dependencies first."
        fi
        systemctl daemon-reload
        systemctl enable orr.service graphhopper.service snap-worker.service snap-platform.service
        echo "    units enabled. Start them with:"
        echo "      systemctl start orr graphhopper snap-worker snap-platform"
        echo "    (orr/graphhopper only if those engines are installed at their usual paths)"
    fi
fi

cat <<EOF

============================================================
snap-platform setup complete.

Project directory : $SCRIPT_DIR
Virtualenv        : $SCRIPT_DIR/$VENV_DIR

Next steps (run these manually as root):

1. Create the Django superuser:
       $SCRIPT_DIR/$VENV_DIR/bin/python manage.py createsuperuser

2. Java + build tools for the engines (ORR is built from source):
       apt install -y openjdk-21-jre-headless git maven
       $SCRIPT_DIR/$VENV_DIR/bin/python manage.py install_engines

3. Install systemd units — either re-run with the flag:
       ./setup.sh --install-services
   or copy them manually:
       cp deploy/systemd/*.service /etc/systemd/system/
       systemctl daemon-reload
       systemctl enable --now orr graphhopper snap-worker snap-platform

3. Reverse proxy + HTTPS (pick one):
   Traefik (Docker):
       see deploy/traefik/README.md — router points at host.docker.internal:8000
   Nginx:
       cp deploy/nginx/snap-nextstoplabs.conf /etc/nginx/sites-available/
       ln -sf /etc/nginx/sites-available/snap-nextstoplabs.conf /etc/nginx/sites-enabled/
       nginx -t && systemctl reload nginx
       certbot --nginx -d snap.nextstoplabs.org
   Caddy:
       cp deploy/caddy/Caddyfile /etc/caddy/Caddyfile
       systemctl reload caddy      # HTTPS is automatic

4. Verify:       curl http://127.0.0.1:8000/api/
       curl http://127.0.0.1:8000/api/health
       open https://snap.nextstoplabs.org/admin/      # operations dashboard
       open https://snap.nextstoplabs.org/api/docs    # OpenAPI docs

Notes:
- The web app binds to 127.0.0.1:8000 (Gunicorn); expose via the proxy only.
- The import worker (snap-worker.service) handles PBF downloads + java
  imports so they survive web restarts. Queue imports from the admin.
- If your ORR jar requires a different start command (e.g. not 'server'),
  adjust /etc/systemd/system/orr.service ExecStart accordingly.
============================================================
EOF

echo "==> Done."
