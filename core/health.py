"""HTTP health checks for the upstream Java routing engines."""
import time

import requests

_CACHE = {}  # engine.slug -> (expires_at, result)


def check_engine_health(engine, max_age_seconds: float = 5.0) -> dict:
    """Return a health snapshot for an engine, cached briefly.

    Tries the app port first (`/health`, GraphHopper style), then falls back
    to the Dropwizard admin port (`/healthcheck`).
    """
    now = time.monotonic()
    cached = _CACHE.get(engine.slug)
    if cached and cached[0] > now:
        return cached[1]

    result = {"healthy": False, "latency_ms": None, "http_status": None, "error": None}
    urls = [
        f"http://127.0.0.1:{engine.app_port}/health",
        f"http://127.0.0.1:{engine.admin_port}/healthcheck",
    ]
    for url in urls:
        start = time.monotonic()
        try:
            resp = requests.get(url, timeout=3)
            result["latency_ms"] = round((time.monotonic() - start) * 1000, 1)
            result["http_status"] = resp.status_code
            if resp.status_code < 500:
                result["healthy"] = True
                break
        except requests.RequestException as exc:
            result["error"] = str(exc)

    _CACHE[engine.slug] = (now + max_age_seconds, result)
    return result
