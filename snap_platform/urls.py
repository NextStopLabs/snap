from core.admin_site import admin_site  # noqa: F401 (imported for side effects)
from api.api import api  # noqa: F401

from django.urls import path

urlpatterns = [
    path("admin/", admin_site.urls),
    path("api/", api.urls),
]
