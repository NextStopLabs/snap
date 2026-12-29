"""Live dashboard data builders for the Django admin operations view."""
import time

from core.health import check_engine_health
from core.models import ImportJob, RoutingEngine
from core.system_info import disk_summary, ram_mb_for_jar
from core.systemd import service_state, service_uptime_seconds


def _humanize_uptime(seconds):
    if seconds is None:
        return "-"
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    d, h = divmod(h, 24)
    if d:
        return f"{d}d {h}h {m}m"
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def build_engine_cards():
    cards = []
    for engine in RoutingEngine.objects.filter(is_active=True).order_by("slug"):
        health = check_engine_health(engine)
        cards.append(
            {
                "name": engine.name,
                "slug": engine.slug,
                "service": engine.systemd_service_name,
                "service_state": service_state(engine.systemd_service_name),
                "uptime": _humanize_uptime(
                    service_uptime_seconds(engine.systemd_service_name)
                ),
                "health": "healthy" if health["healthy"] else "unhealthy",
                "health_latency_ms": health["latency_ms"],
                "app_port": engine.app_port,
                "admin_port": engine.admin_port,
                "ram_mb": ram_mb_for_jar(engine.jar_path),
                "heap_server": engine.java_heap_server,
                "heap_import": engine.java_heap_import,
            }
        )
    return cards


def serialize_job(job, include_log=False):
    data = {
        "id": job.id,
        "engine": job.engine.slug,
        "engine_name": job.engine.name,
        "status": job.status,
        "progress_percent": round(job.progress_percent, 1),
        "current_stage": job.current_stage,
        "log_file_path": job.log_file_path,
        "pid": job.pid,
        "pbf_source_url": job.pbf_source_url,
        "delete_pbf_after_import": job.delete_pbf_after_import,
        "cancel_requested": job.cancel_requested,
        "error_message": job.error_message,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "created_at": job.created_at.isoformat() if job.created_at else None,
    }
    if include_log:
        data["log_lines"] = read_log_tail(job.log_file_path)
    return data


def read_log_tail(log_path, lines=50):
    try:
        with open(log_path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 200_000))
            data = fh.read().decode("utf-8", errors="replace")
        return data.splitlines()[-lines:]
    except OSError:
        return []


def build_live_context():
    disk = disk_summary()
    return {
        "status_cards": build_engine_cards(),
        "active_jobs": [
            serialize_job(job)
            for job in ImportJob.objects.filter(status__in=ImportJob.ACTIVE_STATUSES)
            .exclude(status="PENDING")
            .order_by("created_at")
        ],
        "pending_jobs": [
            serialize_job(job)
            for job in ImportJob.objects.filter(status="PENDING").order_by("created_at")
        ],
        "recent_jobs": [
            serialize_job(job)
            for job in ImportJob.objects.exclude(status__in=ImportJob.ACTIVE_STATUSES).order_by(
                "-created_at"
            )[:5]
        ],
        "disk": disk,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()),
    }
