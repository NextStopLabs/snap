"""ASGI config for snap-platform."""
import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "snap_platform.settings")

application = get_asgi_application()
