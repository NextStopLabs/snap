"""Custom admin views backing the live operations dashboard."""
import json

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string

from core import monitor
from core.models import ImportJob, RoutingEngine
from core.presets import PRESETS


@staff_member_required
def monitor_status(request):
    """Returns either an HTMX HTML fragment (poll every 2s) or JSON."""
    ctx = monitor.build_live_context()
    if request.headers.get("HX-Request"):
        html = render_to_string("admin/includes/snap_live.html", ctx, request=request)
        return HttpResponse(html)
    return JsonResponse(ctx)


@staff_member_required
def log_tail(request, job_id: int):
    job = get_object_or_404(ImportJob, pk=job_id)
    lines = monitor.read_log_tail(
        job.log_file_path, lines=int(request.GET.get("lines", 50))
    )
    if request.headers.get("HX-Request"):
        html = render_to_string(
            "admin/includes/log_lines.html", {"lines": lines}, request=request
        )
        return HttpResponse(html)
    return JsonResponse({"job_id": job.id, "lines": lines})


@staff_member_required
def trigger_import(request):
    if request.method != "POST":
        return redirect("admin:index")

    engine = get_object_or_404(RoutingEngine, slug=request.POST.get("engine", ""))
    preset_key = request.POST.get("preset", "")
    url = ""
    if preset_key and preset_key in PRESETS:
        url = PRESETS[preset_key]["url"]
    else:
        url = (request.POST.get("custom_url") or "").strip()

    if not url.startswith(("http://", "https://")):
        messages.error(request, "Provide a valid preset or a custom http(s) URL.")
        return redirect("admin:index")

    # Fail fast: probe the URL so obvious 404s never reach the worker.
    import requests as _requests

    try:
        probe = _requests.head(
            url, timeout=15, allow_redirects=True,
            headers={"User-Agent": "snap-platform-importer/1.0"},
        )
        if probe.status_code == 404:
            messages.error(
                request,
                f"Source URL returned 404 (after redirects: {probe.url}). "
                f"Job NOT queued — check the URL and try again.",
            )
            return redirect("admin:index")
    except _requests.RequestException:
        pass  # network hiccup: let the worker retry/report properly

    job = ImportJob.objects.create(
        engine=engine,
        pbf_source_url=url,
        delete_pbf_after_import=request.POST.get("delete_pbf") == "on",
    )
    messages.success(
        request,
        f"Import job #{job.id} queued for {engine.name}: {url} "
        f"(worker will pick it up within a few seconds).",
    )
    return redirect("admin:index")


@staff_member_required
def cancel_import(request):
    if request.method != "POST":
        return redirect("admin:index")
    job = get_object_or_404(ImportJob, pk=request.POST.get("job_id"))
    if job.status == "PENDING":
        ImportJob.objects.filter(pk=job.pk).update(status="CANCELLED", finished_at=None)
        messages.success(request, f"Import job #{job.id} cancelled before it started.")
    elif job.is_active:
        ImportJob.objects.filter(pk=job.pk).update(cancel_requested=True)
        messages.success(
            request,
            f"Cancellation requested for import job #{job.id}. "
            f"The worker will kill the process at the next checkpoint.",
        )
    else:
        messages.info(request, f"Import job #{job.id} is not running.")
    return redirect("admin:index")
