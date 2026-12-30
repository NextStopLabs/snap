from django.urls import path

from core.views import home

from core.admin_site import admin_site  # noqa: F401 (imported for side effects)
from api.api import api  # noqa: F401

urlpatterns = [
    path("", home, name="home"),
    path("admin/", admin_site.urls),
    path("api/", api.urls),
]
