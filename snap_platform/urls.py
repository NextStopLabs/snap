from django.urls import path
from django.views.generic import RedirectView

from core.admin_site import admin_site  # noqa: F401 (imported for side effects)
from api.api import api  # noqa: F401

urlpatterns = [
    path("", RedirectView.as_view(url="/admin/", permanent=False)),
    path("admin/", admin_site.urls),
    path("api/", api.urls),
]
