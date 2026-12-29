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


def _invalidate_api_key_cache(sender, instance, **kwargs):
    # import lazily to avoid circular imports (api.auth imports core.models)
    try:
        from api.auth import _invalidate_key_cache

        _invalidate_key_cache()
    except Exception:
        pass


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"
    verbose_name = "Snap Platform"

    def ready(self):
        connection_created.connect(_configure_sqlite, dispatch_uid="snap-sqlite-pragmas")
        post_save.connect(
            _invalidate_api_key_cache, sender="core.ApiKey", dispatch_uid="snap-key-save"
        )
        post_delete.connect(
            _invalidate_api_key_cache, sender="core.ApiKey", dispatch_uid="snap-key-delete"
        )
