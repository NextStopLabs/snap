"""API key auth + rate limiting for /api/snap/... .

Rules:
  - Browser requests from a first-party context are allowed without a key:
    `Sec-Fetch-Site: same-origin`, or an Origin/Referer host in
    SNAP_PUBLIC_ORIGINS / Admin "Authorized domains".
  - Every other request must present `X-API-Key: <key>` (or
    `Authorization: Bearer <key>`) matching an active ApiKey in the DB.
  - Per-key rate limits are configurable in Django Admin.
"""
from urllib.parse import urlparse

from django.utils import timezone
from ninja.errors import HttpError

from api.rate_limit import check_rate_limit
from core.models import ApiKey


def _request_domain(request) -> str:
    """Host of the browser-supplied Origin header, falling back to Referer.

    Browsers cannot spoof these headers cross-site, so they reliably identify
    the site making the request. Non-browser clients (curl etc.) typically
    send neither, which correctly falls through to API-key auth.
    """
    source = request.headers.get("Origin") or request.headers.get("Referer", "")
    if not source:
        return ""
    try:
        return (urlparse(source).hostname or "").lower()
    except ValueError:
        return ""


def _trusted_origin(request) -> bool:
    # Strongest signal: every modern browser asserts Sec-Fetch-Site on
    # fetch/form-triggered requests, including same-origin POSTs that lack
    # an Origin header (Firefox) or a Referer (no-referrer policy).
    if request.headers.get("Sec-Fetch-Site") == "same-origin":
        return True

    from django.conf import settings

    host = _request_domain(request)
    if not host:
        return False
    for allowed in getattr(settings, "SNAP_PUBLIC_ORIGINS", []):
        if allowed.startswith("."):
            if host == allowed[1:] or host.endswith(allowed):
                return True
        elif host == allowed:
            return True
    from core.models import PublicOrigin

    return any(o.matches(host) for o in PublicOrigin.objects.filter(is_active=True))


def authorize_request(request):
    """Raise HttpError(401/403/429) when the request is not allowed."""
    if _trusted_origin(request):
        return None

    api_key_value = request.headers.get("X-API-Key")
    if not api_key_value:
        auth = request.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            api_key_value = auth[7:].strip()
    if not api_key_value:
        raise HttpError(
            401, "API key required (X-API-Key header) or first-party origin."
        )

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
