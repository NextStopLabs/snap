"""API key auth + rate limiting for /api/snap/... .

Rules:
  - If at least one active ApiKey exists in the DB, requests must present
    `X-API-Key: <key>` (or `Authorization: Bearer <key>`).
  - If no active keys exist, access is public but rate limited
    (SNAP_ANONYMOUS_RATE_LIMIT_PER_MINUTE) per client IP.
  - Per-key rate limits are configurable in Django Admin.
"""
import threading

from ninja.errors import HttpError

from api.rate_limit import check_rate_limit

_cache_lock = threading.Lock()
_cache = {"has_keys": None, "expires": 0.0}


def _has_active_keys() -> bool:
    import time

    from django.utils import timezone

    from core.models import ApiKey

    now = time.monotonic()
    with _cache_lock:
        if _cache["has_keys"] is None or _cache["expires"] < now:
            _cache["has_keys"] = ApiKey.objects.filter(is_active=True).exists()
            _cache["expires"] = now + 10.0
        return _cache["has_keys"]


def _invalidate_key_cache():
    with _cache_lock:
        _cache["has_keys"] = None
        _cache["expires"] = 0.0


def client_ip(request) -> str:
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "unknown")


def authorize_request(request):
    """Raise HttpError(401/403/429) when the request is not allowed."""
    from django.conf import settings
    from django.utils import timezone

    from core.models import ApiKey

    if not _has_active_keys():
        if not check_rate_limit(
            f"ip:{client_ip(request)}", settings.SNAP_ANONYMOUS_RATE_LIMIT_PER_MIN
        ):
            raise HttpError(429, "Rate limit exceeded. Try again in a minute.")
        return None

    api_key_value = request.headers.get("X-API-Key")
    if not api_key_value:
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            api_key_value = auth[7:].strip()
    if not api_key_value:
        raise HttpError(401, "API key required (X-API-Key header).")

    api_key = ApiKey.objects.filter(key=api_key_value, is_active=True).first()
    if api_key is None:
        raise HttpError(403, "Invalid or inactive API key.")

    if not check_rate_limit(
        f"key:{api_key.key}", api_key.rate_limit_per_minute
    ):
        raise HttpError(429, "Rate limit exceeded for this API key.")

    # bookkeeping (cheap, throttled writes)
    ApiKey.objects.filter(pk=api_key.pk).update(
        last_used_at=timezone.now(), total_requests=api_key.total_requests + 1
    )
    return api_key
