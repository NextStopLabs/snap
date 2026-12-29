from django.contrib import admin
from django.urls import path

from core import monitor_views
from core.models import RoutingEngine
from core.presets import presets_sorted


class SnapAdminSite(admin.AdminSite):
    site_header = "Snap Platform"
    site_title = "Snap Platform Admin"
    index_title = "Routing Operations Dashboard"
    index_template = "admin/snap_index.html"

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                "monitor/status/",
                self.admin_view(monitor_views.monitor_status),
                name="snap_monitor_status",
            ),
            path(
                "monitor/log/<int:job_id>/",
                self.admin_view(monitor_views.log_tail),
                name="snap_monitor_log",
            ),
            path(
                "monitor/import/",
                self.admin_view(monitor_views.trigger_import),
                name="snap_monitor_import",
            ),
            path(
                "monitor/cancel/",
                self.admin_view(monitor_views.cancel_import),
                name="snap_monitor_cancel",
            ),
        ]
        return custom + urls

    def index(self, request, extra_context=None):
        extra_context = dict(extra_context or {})
        extra_context["snap_presets"] = presets_sorted()
        extra_context["snap_engines"] = RoutingEngine.objects.all()
        return super().index(request, extra_context=extra_context)


admin_site = SnapAdminSite(name="admin")
