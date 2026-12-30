"""Unified snap-to-network API gateway (Django Ninja).

  POST /api/snap/{mode}   mode: rail | metro | tram | road | bus | coach
  GET  /api/modes
  GET  /api/health
  Docs: GET /api/docs
"""
import json
from typing import Optional

from ninja import NinjaAPI
from ninja.errors import HttpError

from api.auth import authorize_request
from api.client import normalize_response, perform_snap
from api.gpx import build_gpx, parse_gpx_points
from api.mapping_cache import get_active_mapping
from api.schemas import SnapRequest
from core.health import check_engine_health
from core.models import ModeRouteMapping
from core.system_info import disk_summary, memory_summary
from core.systemd import service_state

api = NinjaAPI(
    title="Snap Platform API",
    version="1.0.0",
    description="Unified snap-to-network map matching gateway for "
    "OpenRailRouting (rail/metro/tram) and GraphHopper (road/bus/coach).",
    docs_url="/docs",
)


def _resolve_mode(mode: str) -> ModeRouteMapping:
    """Resolve the active mapping for `mode` via the 10s local-memory cache
    (invalidated immediately by core.apps on every Admin save)."""
    try:
        mapping = get_active_mapping(mode)
    except ModeRouteMapping.DoesNotExist:
        raise HttpError(404, f"Unknown or inactive mode: '{mode}'. See GET /api/modes.")
    if not mapping.engine.is_active:
        raise HttpError(503, f"Engine '{mapping.engine.slug}' is currently disabled.")
    return mapping


def _validate_profile(engine, override: Optional[str]) -> Optional[str]:
    if not override:
        return None
    supported = engine.supported_profile_list
    if supported and override not in supported:
        raise HttpError(
            400,
            f"profile_override '{override}' is not supported by {engine.name}. "
            f"Supported: {', '.join(supported)}",
        )
    return override


@api.get("/", tags=["meta"])
def api_root(request):
    """API index: available endpoints, modes, and upstream health."""
    modes = []
    for mapping in (
        ModeRouteMapping.objects.filter(is_active=True)
        .select_related("engine")
        .order_by("mode")
    ):
        health = check_engine_health(mapping.engine)
        modes.append(
            {
                "mode": mapping.mode,
                "endpoint": f"/api/snap/{mapping.mode}",
                "engine": mapping.engine.slug,
                "profile": mapping.engine_profile,
                "upstream_healthy": health["healthy"],
            }
        )
    return {
        "name": "Snap Platform API",
        "version": api.version,
        "description": "Unified snap-to-network map matching gateway "
        "(OpenRailRouting + GraphHopper).",
        "docs": "/api/docs",
        "openapi_json": "/api/openapi.json",
        "endpoints": {
            "api_root": "GET /api/",
            "snap": "POST /api/snap/{mode}",
            "modes": "GET /api/modes",
            "health": "GET /api/health",
        },
        "modes": modes,
    }


@api.post("/snap/{mode}", tags=["snap"])
def snap(request, mode: str, debug: bool = False, gps_accuracy: Optional[float] = None):
    """Snap a GPS trace to the network for the given mode.

    Accepts either:
      - application/json: {"points": [{"lat":..,"lon":..,"timestamp":..}],
                           "gps_accuracy": null, "profile_override": null}
      - application/gpx+xml: a raw GPX 1.1 document
    Omitted gps_accuracy falls back to the per-mode default_gps_accuracy
    stored in Django Admin; an explicit value is honored only when the mode
    allows request overrides (allow_request_override). The mapping's
    endpoint_type decides whether the upstream engine is called via /match
    (HMM map matching) or /route (point-to-point routing).
    Add ?debug=true to include the raw upstream engine response.
    """
    authorize_request(request)
    mapping = _resolve_mode(mode)
    engine = mapping.engine

    body = request.body or b""
    ctype = (request.content_type or "").lower()
    points = None
    gpx_xml = None
    requested_accuracy = gps_accuracy
    profile_override = None

    if "json" in ctype:
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise HttpError(400, "Invalid JSON body.")
        try:
            parsed = SnapRequest(**payload)
        except Exception as exc:
            raise HttpError(400, f"Invalid request payload: {exc}")
        if not parsed.points:
            raise HttpError(400, "At least one point is required.")
        for point in parsed.points:
            if not (-90 <= point.lat <= 90) or not (-180 <= point.lon <= 180):
                raise HttpError(400, f"Point out of range: lat={point.lat}, lon={point.lon}")
        profile_override = _validate_profile(engine, parsed.profile_override) or (
            _validate_profile(engine, request.GET.get("profile_override"))
        )
        requested_accuracy = (
            gps_accuracy if gps_accuracy is not None else parsed.gps_accuracy
        )
        points = [p.model_dump() for p in parsed.points]
        gpx_xml = build_gpx(points)
    elif "gpx" in ctype or "xml" in ctype or body[:5].lstrip().startswith(b"<"):
        gpx_xml = body.decode("utf-8", errors="replace")
        if not gpx_xml.strip():
            raise HttpError(400, "Empty GPX body.")
        points = parse_gpx_points(gpx_xml)
        profile_override = _validate_profile(engine, request.GET.get("profile_override"))
    else:
        raise HttpError(
            415,
            "Send either application/json or application/gpx+xml.",
        )

    if requested_accuracy is not None and requested_accuracy <= 0:
        raise HttpError(400, "gps_accuracy must be > 0.")

    try:
        status, data, applied = perform_snap(
            mapping,
            points,
            gpx_xml=gpx_xml,
            requested_accuracy=requested_accuracy,
            profile_override=profile_override,
        )
    except ValueError as exc:
        raise HttpError(400, str(exc))

    if status == 0:
        raise HttpError(502, str(data))
    if status != 200:
        detail = json.dumps(data)[:500] if isinstance(data, dict) else str(data)[:500]
        upstream = "/route" if applied["endpoint_type"] == "route" else "/match"
        raise HttpError(502, f"Upstream {engine.name} {upstream} returned {status}: {detail}")

    result = normalize_response(
        mode, engine, applied["profile"], data, gpx_xml=gpx_xml,
        gps_accuracy=applied["gps_accuracy"],
    )
    result["applied_settings"] = applied
    if debug:
        result["raw_engine_response"] = data
    return result


@api.get("/modes", tags=["meta"])
def modes(request):
    """List all configured public modes with their engine mapping and live
    upstream health status."""
    authorize_request(request)
    out = []
    for mapping in (
        ModeRouteMapping.objects.filter(is_active=True)
        .select_related("engine")
        .order_by("mode")
    ):
        engine = mapping.engine
        health = check_engine_health(engine)
        out.append(
            {
                "mode": mapping.mode,
                "engine": engine.slug,
                "engine_name": engine.name,
                "profile": mapping.engine_profile,
                "upstream_healthy": health["healthy"],
                "service_state": service_state(engine.systemd_service_name),
            }
        )
    return {"modes": out}


@api.get("/health", tags=["meta"])
def health(request):
    """Gateway health: engine health + host disk/memory (no auth required)."""
    engines = []
    all_healthy = True
    seen = set()
    for mapping in ModeRouteMapping.objects.filter(is_active=True).select_related("engine"):
        engine = mapping.engine
        if engine.pk in seen:
            continue
        seen.add(engine.pk)
        h = check_engine_health(engine)
        engines.append(
            {
                "engine": engine.slug,
                "healthy": h["healthy"],
                "service_state": service_state(engine.systemd_service_name),
                "app_port": engine.app_port,
            }
        )
        if not h["healthy"]:
            all_healthy = False
    return {
        "status": "ok" if all_healthy and engines else "degraded",
        "engines": engines,
        "disk": disk_summary(),
        "memory": memory_summary(),
    }
