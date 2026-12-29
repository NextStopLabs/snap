"""Smoke test: API endpoints + admin dashboard rendering (dev environment)."""
import os

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "snap_platform.settings")
django.setup()

import json

from django.contrib.auth.models import User
from django.test import Client
from django.test.utils import setup_test_environment

setup_test_environment()
client = Client()

# --- API health (no auth) ---
r = client.get("/api/health")
print("GET /api/health ->", r.status_code)
print(json.dumps(r.json(), indent=2)[:400])

# --- API modes (public in dev: no active keys) ---
r = client.get("/api/modes")
print("\nGET /api/modes ->", r.status_code)
print(json.dumps(r.json(), indent=2)[:600])

# --- snap endpoint: unknown mode ---
r = client.post("/api/snap/unknownmode", data={}, content_type="application/json")
print("\nPOST /api/snap/unknownmode ->", r.status_code, r.json())

# --- snap endpoint: JSON points (upstream engines are down here, expect 502) ---
payload = {
    "points": [
        {"lat": 51.5074, "lon": -0.1278, "timestamp": "2026-12-29T02:00:00Z"},
        {"lat": 51.5081, "lon": -0.1265},
    ],
    "gps_accuracy": 20,
    "profile_override": None,
}
r = client.post(
    "/api/snap/rail", data=json.dumps(payload), content_type="application/json"
)
print("\nPOST /api/snap/rail (engines offline in dev) ->", r.status_code, r.json())

# --- bad GPX content type ---
r = client.post("/api/snap/bus", data=b"nope", content_type="text/plain")
print("\nPOST /api/snap/bus text/plain ->", r.status_code, r.json())

# --- API docs ---
r = client.get("/api/docs")
print("\nGET /api/docs ->", r.status_code)

# --- Admin dashboard ---
u, _ = User.objects.get_or_create(
    username="admin", is_staff=True, is_superuser=True
)
u.set_password("test1234")
u.save()
assert client.login(username="admin", password="test1234")
r = client.get("/admin/")
print("\nGET /admin/ ->", r.status_code)
assert r.status_code == 200
assert "snap-live".encode() in r.content, "dashboard container missing"
assert "Queue Import".encode() in r.content
print("dashboard renders OK (cards + quick-launch form present)")

# --- monitor status fragment + JSON ---
r = client.get("/admin/monitor/status/", HTTP_HX_REQUEST="true")
print("GET /admin/monitor/status/ (HTMX) ->", r.status_code, len(r.content), "bytes")
r = client.get("/admin/monitor/status/")
print("GET /admin/monitor/status/ (JSON) ->", r.status_code)
data = r.json()
assert "status_cards" in data and "active_jobs" in data
print(json.dumps(data["status_cards"][0], indent=2))

# --- trigger import (queued job) ---
r = client.post(
    "/admin/monitor/import/",
    {"engine": "orr", "preset": "england", "delete_pbf": "on"},
)
print("\nPOST /admin/monitor/import/ ->", r.status_code)
from core.models import ImportJob

job = ImportJob.objects.order_by("-id").first()
print("queued job:", job.id, job.status, job.pbf_source_url)

# --- log tail ---
r = client.get(f"/admin/monitor/log/{job.id}/")
print("GET log tail ->", r.status_code, r.json())

# --- cancel ---
r = client.post("/admin/monitor/cancel/", {"job_id": job.id})
print("POST cancel ->", r.status_code)
job.refresh_from_db()
print("job after cancel:", job.status)

print("\nALL SMOKE TESTS PASSED")
