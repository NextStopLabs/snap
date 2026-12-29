from django.contrib import admin

from core.admin_site import admin_site
from core.models import ApiKey, ImportJob, ModeRouteMapping, RoutingEngine


@admin.register(RoutingEngine, site=admin_site)
class RoutingEngineAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "slug",
        "app_port",
        "admin_port",
        "java_heap_import",
        "java_heap_server",
        "systemd_service_name",
        "is_active",
    )
    list_filter = ("is_active", "name")
    search_fields = ("name", "slug")
    readonly_fields = ("staging_dir", "log_dir", "new_cache_dir", "backup_cache_dir")


@admin.register(ModeRouteMapping, site=admin_site)
class ModeRouteMappingAdmin(admin.ModelAdmin):
    list_display = ("mode", "engine", "engine_profile", "is_active", "note")
    list_filter = ("is_active", "mode", "engine")


@admin.register(ImportJob, site=admin_site)
class ImportJobAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "engine",
        "status",
        "progress_percent",
        "current_stage",
        "delete_pbf_after_import",
        "created_at",
        "started_at",
        "finished_at",
    )
    list_filter = ("status", "engine")
    readonly_fields = (
        "pid",
        "log_file_path",
        "started_at",
        "finished_at",
        "created_at",
    )
    actions = ["cancel_jobs"]

    @admin.action(description="Request cancellation of selected jobs")
    def cancel_jobs(self, request, queryset):
        for job in queryset.filter(status__in=ImportJob.ACTIVE_STATUSES):
            if job.status == "PENDING":
                ImportJob.objects.filter(pk=job.pk).update(status="CANCELLED")
            else:
                ImportJob.objects.filter(pk=job.pk).update(cancel_requested=True)
        self.message_user(request, "Cancellation requested for selected active jobs.")


@admin.register(ApiKey, site=admin_site)
class ApiKeyAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "key",
        "is_active",
        "rate_limit_per_minute",
        "total_requests",
        "last_used_at",
    )
    readonly_fields = ("key", "created_at", "last_used_at", "total_requests")
