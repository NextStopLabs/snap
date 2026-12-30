from django.apps import AppConfig
from django.db.backends.signals import connection_created
from django.db.models.signals import post_delete, post_save


def _configure_sqlite(sender, connection, **kwargs):
    """Force WAL mode + sensible pragmas so the web app and the import
    worker can write concurrently without `database is locked` errors."""
    if connection.vendor != "sqlite":
        return
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA busy_timeout=10000;")
        cursor.execute("PRAGMA foreign_keys=ON;")


def _invalidate_mode_cache(sender, instance, **kwargs):
    """ModeRouteMapping saves/deletes must apply to /api/snap instantly.

    RoutingEngine changes (is_active, ports, profiles) also affect cached
    mappings, so engine saves invalidate every mode key (instance has no
    `mode` attribute -> full invalidation).
    """
    try:
        from api.mapping_cache import invalidate_mode_cache

        invalidate_mode_cache(getattr(instance, "mode", None))
    except Exception:
        pass


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"
    verbose_name = "Snap Platform"

    def ready(self):
        connection_created.connect(_configure_sqlite, dispatch_uid="snap-sqlite-pragmas")
        post_save.connect(
            _invalidate_mode_cache,
            sender="core.ModeRouteMapping",
            dispatch_uid="snap-mode-mapping-save",
        )
        post_delete.connect(
            _invalidate_mode_cache,
            sender="core.ModeRouteMapping",
            dispatch_uid="snap-mode-mapping-delete",
        )
        post_save.connect(
            _invalidate_mode_cache, sender="core.RoutingEngine", dispatch_uid="snap-engine-save"
        )
        post_delete.connect(
            _invalidate_mode_cache,
            sender="core.RoutingEngine",
            dispatch_uid="snap-engine-delete",
        )
