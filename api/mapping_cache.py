"""Local-memory cache for active ModeRouteMapping lookups.

The /api/snap/{mode} gateway resolves the mode -> engine/profile/tuning mapping
on every request. Caching it for 10 seconds removes the per-request DB query
while keeping Admin edits near-instant: `core.apps` hooks post_save/post_delete
of ModeRouteMapping (and RoutingEngine) to invalidate the affected keys
immediately, so admin tweaks apply to the very next request.
"""
from django.core.cache import cache

from core.models import ModeRouteMapping

CACHE_KEY_PREFIX = "snap:mapping:"
CACHE_TTL_SECONDS = 10


def cache_key(mode: str) -> str:
    return f"{CACHE_KEY_PREFIX}{mode}"


def get_active_mapping(mode: str) -> ModeRouteMapping:
    """Return the active ModeRouteMapping for `mode` (cached, select_related).

    Raises ModeRouteMapping.DoesNotExist when no active mapping exists.
    """
    key = cache_key(mode)
    mapping = cache.get(key)
    if mapping is None:
        mapping = (
            ModeRouteMapping.objects.select_related("engine")
            .filter(mode=mode, is_active=True)
            .first()
        )
        if mapping is None:
            raise ModeRouteMapping.DoesNotExist(f"No active mapping for mode '{mode}'.")
        cache.set(key, mapping, CACHE_TTL_SECONDS)
    return mapping


def invalidate_mode_cache(mode=None):
    """Drop the cached mapping for one mode (or every known mode when None)."""
    if mode:
        cache.delete(cache_key(mode))
        return
    cache.delete_many([cache_key(m) for m, _ in ModeRouteMapping.MODE_CHOICES])
