#!/usr/bin/env python
"""
snap-platform background import worker.

A dedicated, DB-backed task runner (no Redis needed): it polls the SQLite
database for PENDING ImportJobs and executes them one at a time, streaming
progress back into the database so the Django admin can monitor live.

Run via the snap-worker.service systemd unit:
    python /root/snap-platform/worker/snap_worker.py
"""
import os
import sys
import time

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "snap_platform.settings")

import django  # noqa: E402

django.setup()

from django.db import close_old_connections  # noqa: E402

from core.models import ImportJob  # noqa: E402
from core.services.runner import recover_orphaned_jobs, run_import_job  # noqa: E402

POLL_INTERVAL_SECONDS = 3


def main():
    recovered = recover_orphaned_jobs()
    if recovered:
        print(f"[worker] marked {recovered} orphaned import job(s) as FAILED")
    print("[worker] snap-platform import worker started; polling for jobs…")
    while True:
        try:
            close_old_connections()
            job = (
                ImportJob.objects.filter(status="PENDING")
                .select_related("engine")
                .order_by("created_at")
                .first()
            )
            if job is not None:
                print(f"[worker] picked up import job #{job.id} ({job.engine.slug})")
                run_import_job(job.id)
                print(f"[worker] import job #{job.id} finished")
            else:
                time.sleep(POLL_INTERVAL_SECONDS)
        except KeyboardInterrupt:
            print("[worker] shutting down")
            return 0
        except Exception as exc:  # keep the worker alive no matter what
            print(f"[worker] loop error: {exc!r}", file=sys.stderr)
            time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    sys.exit(main() or 0)
