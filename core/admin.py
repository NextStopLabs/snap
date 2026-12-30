import json
import re
from urllib.parse import unquote

from django import forms
from django.contrib import admin, messages
from django.http import Http404
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path

from api.client import normalize_response, perform_snap
from api.gpx import build_gpx
from core.admin_site import admin_site
from core.models import ApiKey, ImportJob, ModeRouteMapping, PublicOrigin, RoutingEngine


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


class PrettyJSONTextarea(forms.Textarea):
    """Textarea that pretty-prints JSONField values for easier editing."""

    def format_value(self, value):
        if value in (None, ""):
            return ""
        try:
            if isinstance(value, str):
                value = json.loads(value)
            return json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            return value if isinstance(value, str) else str(value)


class ModeRouteMappingForm(forms.ModelForm):
    """Adds a pretty-printed JSON widget and structural validation for the
    optional dynamic GraphHopper custom_model override."""

    CUSTOM_MODEL_KEYS = {"speed", "priority", "distance_influence", "areas"}

    class Meta:
        model = ModeRouteMapping
        fields = "__all__"
        widgets = {
            "dynamic_custom_model_json": PrettyJSONTextarea(
                attrs={
                    "rows": 12,
                    "class": "vLargeTextField",
                    "style": "font-family: monospace;",
                    "placeholder": '{\n  "priority": [\n    '
                    '{"op": "multiply", "value": 0.5, "edges": {"highway": "motorway"}}\n  ]\n}',
                }
            ),
        }

    def clean_dynamic_custom_model_json(self):
        value = self.cleaned_data.get("dynamic_custom_model_json")
        if value in (None, ""):
            return None
        if isinstance(value, str):
            # Django's JSONField usually parses already; be tolerant anyway.
            try:
                value = json.loads(value)
            except ValueError:
                raise forms.ValidationError("Enter valid JSON.")
        if not isinstance(value, dict):
            raise forms.ValidationError("custom_model must be a JSON object ({...}).")
        unknown = set(value) - self.CUSTOM_MODEL_KEYS
        if unknown:
            raise forms.ValidationError(
                "Unknown custom_model key(s): {}. Allowed keys: speed, priority, "
                "distance_influence, areas.".format(", ".join(sorted(unknown)))
            )
        for key in ("speed", "priority"):
            statements = value.get(key)
            if statements is None:
                continue
            if not isinstance(statements, list):
                raise forms.ValidationError(f"custom_model.{key} must be a JSON array.")
            for i, statement in enumerate(statements):
                if not isinstance(statement, dict) or "op" not in statement:
                    raise forms.ValidationError(
                        f"custom_model.{key}[{i}] must be an object with an 'op' key "
                        "(e.g. {{\"op\": \"multiply\", \"value\": 0.5}})."
                    )
        if value.get("distance_influence") is not None and not isinstance(
            value["distance_influence"], (int, float)
        ):
            raise forms.ValidationError("custom_model.distance_influence must be a number.")
        if value.get("areas") is not None and not isinstance(value["areas"], dict):
            raise forms.ValidationError("custom_model.areas must be a JSON object.")
        return value


def parse_test_coordinates(text: str, min_points: int = 2, max_points: int = 5):
    """Parse a textarea with one 'lat,lon' pair per line (2-5 points)."""
    points = []
    for raw in (text or "").strip().splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = re.split(r"[,;\s]+", line)
        if len(parts) < 2:
            raise ValueError(f"Invalid line '{line}': expected 'lat,lon'.")
        try:
            lat, lon = float(parts[0]), float(parts[1])
        except ValueError:
            raise ValueError(f"Invalid numbers in line '{line}'.")
        if not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
            raise ValueError(f"Coordinate out of range: {lat}, {lon}")
        points.append({"lat": lat, "lon": lon})
        if len(points) > max_points:
            raise ValueError(f"At most {max_points} coordinates allowed.")
    if len(points) < min_points:
        raise ValueError(f"Enter at least {min_points} 'lat,lon' lines, one per point.")
    return points


@admin.register(ModeRouteMapping, site=admin_site)
class ModeRouteMappingAdmin(admin.ModelAdmin):
    form = ModeRouteMappingForm
    list_display = (
        "mode_slug",
        "engine",
        "engine_profile",
        "endpoint_type",
        "default_gps_accuracy",
        "transition_probability_beta",
        "is_active",
    )
    list_editable = (
        "default_gps_accuracy",
        "transition_probability_beta",
        "endpoint_type",
        "is_active",
    )
    list_filter = ("is_active", "mode", "engine", "endpoint_type")
    search_fields = ("mode", "engine_profile", "note")
    actions = ["quick_test_snap"]
    fieldsets = (
        (
            "Routing Target",
            {"fields": ("mode", "engine", "engine_profile", "endpoint_type", "is_active", "note")},
        ),
        (
            "Map-Matching Precision Tuning",
            {
                "fields": (
                    "default_gps_accuracy",
                    "transition_probability_beta",
                    "max_visited_nodes",
                    "allow_request_override",
                ),
                "description": "Applied to every /api/snap/{mode} request "
                "(cached for 10s; edits apply to the very next request). "
                "beta is used by /match only.",
            },
        ),
        (
            "Advanced Dynamic Custom Model",
            {
                "fields": ("dynamic_custom_model_json",),
                "description": "Optional GraphHopper custom_model sent per request "
                "(no graph-cache rebuild needed). Fully supported on /route; "
                "on /match it requires an engine build that accepts JSON "
                "map-matching requests.",
            },
        ),
    )

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                "<path:object_id>/test-snap/",
                self.admin_site.admin_view(self.test_snap_view),
                name="core_moderoutemapping_test_snap",
            ),
        ]
        return custom + urls

    @admin.action(description="Quick Test Snap (open the test view)")
    def quick_test_snap(self, request, queryset):
        if queryset.count() != 1:
            self.message_user(
                request, "Select exactly one mapping to test.", level=messages.WARNING
            )
            return None
        return redirect(
            "admin:core_moderoutemapping_test_snap", object_id=queryset.first().pk
        )

    def test_snap_view(self, request, object_id):
        """Paste 2-5 'lat,lon' coordinates and see the snapped GeoJSON /
        polyline and distance using this mapping's saved tuning values."""
        mapping = self.get_object(request, unquote(str(object_id)))
        if mapping is None:
            raise Http404("Mode route mapping not found.")

        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "app_label": self.model._meta.app_label,
            "model_name": self.model._meta.model_name,
            "title": f"Quick Test Snap: {mapping}",
            "mapping": mapping,
            "saved_settings": {
                "engine": f"{mapping.engine.name} ({mapping.engine.slug})",
                "profile": mapping.engine_profile,
                "endpoint_type": mapping.get_endpoint_type_display(),
                "default_gps_accuracy": mapping.default_gps_accuracy,
                "transition_probability_beta": mapping.transition_probability_beta,
                "max_visited_nodes": mapping.max_visited_nodes,
                "allow_request_override": mapping.allow_request_override,
                "custom_model": bool(mapping.dynamic_custom_model_json),
            },
            "coordinates_text": request.POST.get("coordinates", "")
            if request.method == "POST"
            else "",
            "gps_accuracy_input": "",
            "result": None,
            "applied": None,
            "error": None,
            "upstream_error": None,
            "add": False,
            "change": True,
            "is_popup": False,
            "save_as": False,
            "has_permission": True,
            "inline_admin_formsets": [],
            "errors": [],
        }

        if request.method == "POST":
            coords_text = request.POST.get("coordinates", "")
            accuracy_raw = (request.POST.get("gps_accuracy") or "").strip()
            context["coordinates_text"] = coords_text
            context["gps_accuracy_input"] = accuracy_raw
            try:
                points = parse_test_coordinates(coords_text)
                requested = float(accuracy_raw) if accuracy_raw else None
                if requested is not None and requested <= 0:
                    raise ValueError("GPS accuracy must be > 0.")
            except ValueError as exc:
                context["error"] = str(exc)
            else:
                try:
                    status, data, applied = perform_snap(
                        mapping, points, requested_accuracy=requested
                    )
                except ValueError as exc:
                    context["error"] = str(exc)
                    return TemplateResponse(
                        request,
                        "admin/core/moderoutemapping/test_snap.html",
                        context,
                    )
                context["applied"] = applied
                if status == 0:
                    context["upstream_error"] = str(data)
                elif status != 200:
                    detail = (
                        json.dumps(data, indent=2)[:2000]
                        if isinstance(data, dict)
                        else str(data)[:2000]
                    )
                    context["upstream_error"] = (
                        f"Upstream {mapping.engine.name} returned {status}: {detail}"
                    )
                else:
                    result = normalize_response(
                        mapping.mode,
                        mapping.engine,
                        applied["profile"],
                        data,
                        gpx_xml=build_gpx(points),
                        gps_accuracy=applied["gps_accuracy"],
                    )
                    result["applied_settings"] = applied
                    context["result"] = result
                    context["geojson_pretty"] = json.dumps(
                        result["matched_geometry"], indent=2
                    )

        return TemplateResponse(
            request,
            "admin/core/moderoutemapping/test_snap.html",
            context,
        )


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


@admin.register(PublicOrigin, site=admin_site)
class PublicOriginAdmin(admin.ModelAdmin):
    list_display = ("domain", "include_subdomains", "is_active", "created_at")
    list_filter = ("is_active", "include_subdomains")
    search_fields = ("domain", "note")
