"""
Import runner: downloads a PBF, imports it into a fresh graph cache while the
live service keeps serving traffic, then atomically swaps the cache and
restarts the systemd service.

Weighted overall progress:
  0-30%   download  (30%)
  30-90%  java import (60%)
  90-100% stop/swap/restart (10%)
"""
import os
import re
import shutil
import signal
import subprocess
import time
from datetime import datetime, timezone as dt_timezone  # stdlib (django.utils shadows `timezone` below)

import requests
import yaml
from django.conf import settings
from django.utils import timezone

from core.health import check_engine_health
from core.models import ImportJob
from core.services.progress import ImportProgressParser
from core.systemd import start_service, stop_service

DOWNLOAD_WEIGHT = 30.0
IMPORT_WEIGHT = 60.0
CHUNK_SIZE = 1024 * 1024  # 1 MiB
STAGING_FILENAME = "planet-new.osm.pbf"
HEALTH_WAIT_SECONDS = 180
DB_UPDATE_INTERVAL = 2.0


class JobCancelled(Exception):
    pass


class ImportFailure(Exception):
    pass


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def _update(job, **fields):
    ImportJob.objects.filter(pk=job.pk).update(**fields)
    for key, value in fields.items():
        setattr(job, key, value)


def _log(job, line: str):
    """Append a timestamped line to the job's log file."""
    if not job.log_file_path:
        return
    try:
        os.makedirs(os.path.dirname(job.log_file_path), exist_ok=True)
        ts = datetime.now(dt_timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")
        with open(job.log_file_path, "a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] {line}\n")
    except OSError:
        pass


def _check_cancel(job):
    fresh = ImportJob.objects.get(pk=job.pk)
    if fresh.cancel_requested or fresh.status == "CANCELLED":
        raise JobCancelled()
    return fresh


def _cleanup_import_artifacts(job, engine, remove_staging=True):
    if remove_staging:
        staging = os.path.join(engine.staging_dir, STAGING_FILENAME)
        try:
            if os.path.exists(staging):
                os.remove(staging)
        except OSError:
            pass
    new_cache = engine.new_cache_dir()
    try:
        if os.path.isdir(new_cache):
            shutil.rmtree(new_cache, ignore_errors=True)
    except OSError:
        pass
    temp_config = os.path.join(engine.working_dir, f"config-import-{job.id}.yml")
    try:
        if os.path.exists(temp_config):
            os.remove(temp_config)
    except OSError:
        pass


def recover_orphaned_jobs():
    """Called on worker startup: fail jobs that were mid-flight when the
    worker died so the queue doesn't deadlock."""
    qs = ImportJob.objects.filter(status__in=ImportJob.RUNNING_STATUSES)
    for job in qs:
        ImportJob.objects.filter(pk=job.pk).update(
            status="FAILED",
            finished_at=timezone.now(),
            error_message=(
                "Worker restarted while this job was running "
                f"(status was {job.status}). Please re-queue the import."
            ),
        )
        if job.log_file_path:
            _log(job, "Job marked FAILED: worker restarted mid-import.")
    if qs:
        return len(qs)
    return 0


# ---------------------------------------------------------------------------
# step 1: download
# ---------------------------------------------------------------------------
def _download(job, engine):
    _update(
        job,
        status="DOWNLOADING",
        started_at=timezone.now(),
        current_stage="Resolving source…",
        progress_percent=0.0,
        pid=os.getpid(),
    )
    staging_dir = engine.staging_dir
    os.makedirs(staging_dir, exist_ok=True)
    staging_path = os.path.join(staging_dir, STAGING_FILENAME)
    _log(job, f"Downloading {job.pbf_source_url} -> {staging_path}")

    # Pre-flight: resolve Content-Length so we can enforce the disk rule.
    total_size = None
    try:
        head = requests.head(
            job.pbf_source_url, timeout=30, allow_redirects=True,
            headers={"User-Agent": "snap-platform-importer/1.0"},
        )
        length = head.headers.get("Content-Length") or head.headers.get(
            "X-Content-Length", ""
        )
        if length.isdigit():
            total_size = int(length)
    except requests.RequestException as exc:
        _log(job, f"HEAD probe failed ({exc}); will fall back to streaming size.")

    free_bytes = shutil.disk_usage("/").free
    if total_size:
        free_gb = free_bytes / 1024**3
        need_gb = total_size * settings.SNAP_MIN_DISK_FREE_FACTOR / 1024**3
        _log(
            job,
            f"Pre-flight disk check: {free_gb:.1f} GB free, "
            f"{need_gb:.1f} GB required (2.5x of {total_size / 1024**3:.1f} GB).",
        )
        if free_bytes < total_size * settings.SNAP_MIN_DISK_FREE_FACTOR:
            raise ImportFailure(
                f"Aborting: only {free_gb:.1f} GB free but {need_gb:.1f} GB "
                f"({settings.SNAP_MIN_DISK_FREE_FACTOR}x PBF size) required."
            )
    else:
        free_gb = free_bytes / 1024**3
        _log(job, f"Unknown PBF size; requiring >= {settings.SNAP_MIN_FREE_GB_FALLBACK} GB free ({free_gb:.1f} GB free).")
        if free_gb < settings.SNAP_MIN_FREE_GB_FALLBACK:
            raise ImportFailure(
                f"Aborting: only {free_gb:.1f} GB free and PBF size unknown "
                f"(minimum {settings.SNAP_MIN_FREE_GB_FALLBACK} GB required)."
            )

    # Stream the download with live progress.
    last_update = 0.0
    written = 0
    try:
        with requests.get(
            job.pbf_source_url,
            stream=True,
            timeout=(30, 120),
            allow_redirects=True,
            headers={"User-Agent": "snap-platform-importer/1.0"},
        ) as resp:
            resp.raise_for_status()
            if total_size is None:
                length = resp.headers.get("Content-Length", "")
                if length.isdigit():
                    total_size = int(length)
            with open(staging_path, "wb") as fh:
                for chunk in resp.iter_content(chunk_size=CHUNK_SIZE):
                    if not chunk:
                        continue
                    fh.write(chunk)
                    written += len(chunk)
                    now = time.monotonic()
                    _check_cancel(job)
                    if now - last_update >= DB_UPDATE_INTERVAL:
                        last_update = now
                        if total_size:
                            pct = min(100.0, written / total_size * 100)
                            _update(
                                job,
                                progress_percent=pct / 100 * DOWNLOAD_WEIGHT,
                                current_stage=(
                                    f"Downloading PBF "
                                    f"({written / 1024**3:.1f} / {total_size / 1024**3:.1f} GB)"
                                ),
                            )
                        else:
                            _update(
                                job,
                                progress_percent=min(DOWNLOAD_WEIGHT, written / 1024**3 * 2),
                                current_stage=f"Downloading PBF ({written / 1024**3:.1f} GB)",
                            )
    except requests.RequestException as exc:
        raise ImportFailure(f"Download failed after {written / 1024**3:.2f} GB: {exc}")

    if total_size and written != total_size:
        raise ImportFailure(
            f"Download incomplete: wrote {written} bytes, expected {total_size}."
        )
    _log(job, f"Download complete: {written / 1024**3:.2f} GB written.")
    _update(job, progress_percent=DOWNLOAD_WEIGHT, current_stage="Download complete")


# ---------------------------------------------------------------------------
# step 2: java import into graph-cache-new
# ---------------------------------------------------------------------------
def _set_yaml_value(data, dotted_key, value):
    """Set `a.b.c: value` on a nested dict only if the parent path exists;
    returns True if applied."""
    parts = dotted_key.split(".")
    node = data
    for part in parts[:-1]:
        if not isinstance(node, dict) or part not in node:
            return False
        node = node[part]
    if isinstance(node, dict):
        node[parts[-1]] = value
        return True
    return False


def write_import_config(engine, pbf_path, job) -> str:
    """Create a per-job config copy pointing at the staging PBF and the
    temporary `graph-cache-new` cache directory."""
    temp_config_path = os.path.join(engine.working_dir, f"config-import-{job.id}.yml")
    if not os.path.exists(engine.config_path):
        raise ImportFailure(
            f"Config not found: {engine.config_path} "
            "(run manage.py install_engines to provision engines)."
        )
    with open(engine.config_path, "r", encoding="utf-8") as fh:
        raw = fh.read()

    data = None
    try:
        data = yaml.safe_load(raw)
        if not isinstance(data, dict):
            data = None
    except yaml.YAMLError:
        data = None

    new_cache = engine.new_cache_dir()

    if data is not None:
        # Graph cache location: engines nest it under a top-level
        # `graphhopper:` section (graphhopper.graph.location); older configs
        # may use flat `graph.location`.
        applied_loc = False
        for key in ("graphhopper.graph.location", "graph.location"):
            if _set_yaml_value(data, key, new_cache):
                applied_loc = True
                break
        if not applied_loc:
            data.setdefault("graphhopper", {})["graph.location"] = new_cache
        # datareader input: `graphhopper.datareader.file` (current engines),
        # or GH11 `graphhopper.import.osm.path`, or flat fallbacks.
        applied_reader = False
        for key in (
            "graphhopper.datareader.file",
            "graphhopper.import.osm.path",
            "datareader.file",
            "import.osm.path",
        ):
            if _set_yaml_value(data, key, pbf_path):
                applied_reader = True
                break
        if not applied_reader:
            data.setdefault("graphhopper", {})["datareader.file"] = pbf_path
        with open(temp_config_path, "w", encoding="utf-8") as fh:
            yaml.safe_dump(data, fh, sort_keys=False, default_flow_style=False)
    else:
        # Non-standard config (custom YAML tags etc.): regex-substitute the
        # values in the raw text instead of re-serializing.
        text = re.sub(
            r"(graph\.location\s*:\s*)\S+",
            rf"\g<1>{new_cache}",
            raw,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"(location\s*:\s*)\S+graph-cache\S*",
            rf"\g<1>{new_cache}",
            text,
            flags=re.IGNORECASE,
        )
        text = re.sub(
            r"(file\s*:\s*)\S+\.osm\.pbf\S*",
            rf"\g<1>{pbf_path}",
            text,
            flags=re.IGNORECASE,
        )
        with open(temp_config_path, "w", encoding="utf-8") as fh:
            fh.write(text)

    _log(job, f"Wrote import config {temp_config_path} (cache: {new_cache})")
    return temp_config_path


def _import(job, engine, staging_path):
    _update(job, status="IMPORTING", current_stage="Preparing import…")
    new_cache = engine.new_cache_dir()
    if os.path.isdir(new_cache):
        shutil.rmtree(new_cache, ignore_errors=True)
        _log(job, f"Removed stale {new_cache}")

    temp_config = write_import_config(engine, staging_path, job)
    cmd = [
        "java",
        f"-Xmx{engine.java_heap_import}",
        "-jar",
        engine.jar_path,
        "import",
        temp_config,
    ]
    _log(job, "Import command: " + " ".join(cmd))

    proc = subprocess.Popen(
        cmd,
        cwd=engine.working_dir,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        bufsize=1,
        start_new_session=True,  # own process group -> killable via killpg
    )
    _update(job, pid=proc.pid)
    _log(job, f"Import process started (pid {proc.pid}).")

    parser = ImportProgressParser()
    last_update = time.monotonic()
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip()
            if not line:
                continue
            _log(job, line)
            _check_cancel(job)
            now = time.monotonic()
            if now - last_update >= DB_UPDATE_INTERVAL:
                last_update = now
                stage, within = parser.feed(line, now)
                _update(
                    job,
                    current_stage=stage,
                    progress_percent=DOWNLOAD_WEIGHT + within / 100 * IMPORT_WEIGHT,
                )
        rc = proc.wait()
    except JobCancelled:
        _kill_process_group(proc)
        raise
    finally:
        _update(job, pid=None)

    if rc != 0:
        raise ImportFailure(f"Java import exited with code {rc}. See log for details.")
    if not os.path.isdir(new_cache) or not os.listdir(new_cache):
        raise ImportFailure(f"Import reported success but {new_cache} is empty.")

    _update(
        job,
        progress_percent=DOWNLOAD_WEIGHT + IMPORT_WEIGHT,
        current_stage="Import complete",
    )


def _kill_process_group(proc):
    try:
        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            proc.wait(timeout=10)
    except (ProcessLookupError, PermissionError):
        pass


# ---------------------------------------------------------------------------
# step 3: atomic swap + service restart
# ---------------------------------------------------------------------------
def _swap_and_restart(job, engine):
    # stop service
    _update(job, status="STOPPING_SERVICE", current_stage="Stopping routing service…", progress_percent=91.0)
    _log(job, f"Stopping {engine.systemd_service_name}…")
    ok, out = stop_service(engine.systemd_service_name)
    _log(job, f"systemctl stop -> {'ok' if ok else 'FAILED'}: {out}")
    if not ok:
        raise ImportFailure(f"Could not stop {engine.systemd_service_name}: {out}")

    # swap caches
    _update(job, status="SWAPPING_CACHE", current_stage="Swapping graph caches…", progress_percent=94.0)
    backup = engine.backup_cache_dir()
    new_cache = engine.new_cache_dir()
    old_backed_up = False
    try:
        if os.path.isdir(engine.graph_cache_dir):
            if os.path.isdir(backup):
                shutil.rmtree(backup, ignore_errors=True)
            os.rename(engine.graph_cache_dir, backup)
            old_backed_up = True
            _log(job, f"Old cache moved to {backup}")
        os.rename(new_cache, engine.graph_cache_dir)
        _log(job, f"New cache installed at {engine.graph_cache_dir}")
    except OSError as exc:
        # rollback the swap
        if old_backed_up and not os.path.isdir(engine.graph_cache_dir):
            os.rename(backup, engine.graph_cache_dir)
            _log(job, "Swap failed; old cache restored.")
        if os.path.isdir(engine.graph_cache_dir) and ok:
            start_service(engine.systemd_service_name)
        raise ImportFailure(f"Cache swap failed: {exc}")

    if job.delete_pbf_after_import:
        staging = os.path.join(engine.staging_dir, STAGING_FILENAME)
        try:
            if os.path.exists(staging):
                size_gb = os.path.getsize(staging) / 1024**3
                os.remove(staging)
                _log(job, f"Staging PBF deleted ({size_gb:.2f} GB freed).")
        except OSError as exc:
            _log(job, f"Could not delete staging PBF: {exc}")

    # restart service and wait for health
    _update(job, status="STARTING_SERVICE", current_stage="Starting routing service…", progress_percent=97.0)
    ok, out = start_service(engine.systemd_service_name)
    _log(job, f"systemctl start -> {'ok' if ok else 'FAILED'}: {out}")
    if not ok:
        raise ImportFailure(f"Could not start {engine.systemd_service_name}: {out}")

    deadline = time.monotonic() + HEALTH_WAIT_SECONDS
    healthy = False
    while time.monotonic() < deadline:
        if check_engine_health(engine, max_age_seconds=0)["healthy"]:
            healthy = True
            break
        time.sleep(3)
    if not healthy:
        _log(job, "Service did not become healthy in time; rolling back cache.")
        stop_service(engine.systemd_service_name)
        shutil.rmtree(engine.graph_cache_dir, ignore_errors=True)
        if os.path.isdir(backup):
            os.rename(backup, engine.graph_cache_dir)
            _log(job, "Old cache restored.")
        start_service(engine.systemd_service_name)
        raise ImportFailure(
            f"Service {engine.systemd_service_name} failed health check after swap; "
            "previous graph restored."
        )

    # success: drop backup
    if os.path.isdir(backup):
        shutil.rmtree(backup, ignore_errors=True)
        _log(job, f"Backup cache {backup} removed.")


# ---------------------------------------------------------------------------
# entry point
# ---------------------------------------------------------------------------
def run_import_job(job_id: int):
    job = ImportJob.objects.select_related("engine").get(pk=job_id)
    engine = job.engine
    # Set the log path FIRST so even pre-flight failures are captured on disk.
    job.log_file_path = os.path.join(engine.log_dir, f"import_{job.id}.log")
    _update(job, log_file_path=job.log_file_path)
    _log(job, f"Import job #{job.id} starting for {job.pbf_source_url}")
    try:
        if not engine.is_active:
            raise ImportFailure(f"Engine {engine.slug} is inactive.")
        if not os.path.exists(engine.jar_path):
            raise ImportFailure(f"Jar not found: {engine.jar_path}")
        if not os.path.exists(engine.config_path):
            raise ImportFailure(f"Config not found: {engine.config_path}")

        try:
            _download(job, engine)
            _check_cancel(job)
            _import(job, engine, os.path.join(engine.staging_dir, STAGING_FILENAME))
            _check_cancel(job)
            _swap_and_restart(job, engine)
        except JobCancelled:
            _log(job, "Job cancelled by operator; cleaning up.")
            _cleanup_import_artifacts(job, engine)
            _update(
                job,
                status="CANCELLED",
                current_stage="Cancelled",
                pid=None,
                finished_at=timezone.now(),
            )
            return

        _update(
            job,
            status="COMPLETED",
            current_stage="Completed",
            progress_percent=100.0,
            finished_at=timezone.now(),
            error_message="",
            pid=None,
        )
        _log(job, f"Import job #{job.id} completed successfully.")
    except JobCancelled:
        _cleanup_import_artifacts(job, engine)
        _update(job, status="CANCELLED", current_stage="Cancelled", pid=None, finished_at=timezone.now())
    except ImportFailure as exc:
        _log(job, f"FAILED: {exc}")
        # A download failure leaves a partial PBF: delete it to protect disk.
        # An import-failure keeps the staging PBF (re-use without re-download).
        remove_staging = job.status == "DOWNLOADING"
        _cleanup_import_artifacts(job, engine, remove_staging=remove_staging)
        _update(
            job,
            status="FAILED",
            error_message=str(exc),
            current_stage="Failed",
            pid=None,
            finished_at=timezone.now(),
        )
    except Exception as exc:  # pragma: no cover - safety net
        _log(job, f"UNEXPECTED FAILURE: {exc!r}")
        _cleanup_import_artifacts(job, engine)
        _update(
            job,
            status="FAILED",
            error_message=f"{type(exc).__name__}: {exc}",
            current_stage="Failed",
            pid=None,
            finished_at=timezone.now(),
        )
