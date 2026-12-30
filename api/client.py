"""Upstream engine client: forwards GPX traces to /match (or point lists to
/route) and normalizes GraphHopper / OpenRailRouting responses into the
unified snap schema.

Engine API notes (GraphHopper 11.x, ORR 1.x is a GraphHopper 11 fork):
  - POST /match consumes GPX/XML only; tuning parameters (gps_accuracy,
    max_visited_nodes, beta, ...) are read as query parameters. Unknown
    parameters are absorbed into the engine's hints map, so passing `beta`
    is safe on engines that don't implement it (ORR documents
    max_visited_nodes with default 3000).
  - GET /route accepts `point=lat,lon` query parameters; POST /route accepts
    only a JSON body (and is the only way to pass a dynamic `custom_model`).
"""
import requests
from django.conf import settings

from api.gpx import build_gpx, decode_polyline, parse_gpx_points


def upstream_match(
    engine,
    profile: str,
    gpx_xml: str = None,
    gps_accuracy: float = None,
    beta: float = None,
    max_visited_nodes: int = None,
    custom_model: dict = None,
    points=None,
):
    """POST the GPX trace (or a JSON body when a dynamic custom_model is set)
    to the engine's /match endpoint.

    Returns (status_code, parsed_json_or_error_text).
    """
    url = f"http://127.0.0.1:{engine.app_port}/match"
    try:
        if custom_model:
            # JSON map-matching request: engines whose /match only accepts GPX
            # will reject this (415) — dynamic custom models on /match need an
            # engine build with JSON matching support.
            if not points:
                points = parse_gpx_points(gpx_xml or "")
            payload = {
                "points": [[p["lon"], p["lat"]] for p in points],
                "profile": profile,
                "locale": "en",
                "points_encoded": False,
                "custom_model": custom_model,
            }
            if gps_accuracy is not None:
                payload["gps_accuracy"] = gps_accuracy
            if max_visited_nodes is not None:
                payload["max_visited_nodes"] = max_visited_nodes
            resp = requests.post(
                url,
                json=payload,
                headers={"Content-Type": "application/json"},
                timeout=settings.SNAP_UPSTREAM_TIMEOUT,
            )
        else:
            params = {
                "profile": profile,
                "type": "json",
                "points_encoded": "false",
                "locale": "en",
            }
            if gps_accuracy is not None:
                params["gps_accuracy"] = gps_accuracy
            if beta is not None:
                params["beta"] = beta
            if max_visited_nodes is not None:
                params["max_visited_nodes"] = max_visited_nodes
            resp = requests.post(
                url,
                params=params,
                data=(gpx_xml or "").encode("utf-8"),
                headers={"Content-Type": "application/gpx+xml"},
                timeout=settings.SNAP_UPSTREAM_TIMEOUT,
            )
    except requests.RequestException as exc:
        return 0, f"Upstream {engine.name} unreachable: {exc}"
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, resp.text[:2000]


def upstream_route(
    engine,
    profile: str,
    points,
    max_visited_nodes: int = None,
    custom_model: dict = None,
):
    """Call the engine's /route endpoint with a list of {lat, lon} dicts.

    Without a custom model the points are sent as `point=lat,lon` query
    parameters (GraphHopper 11 POST /route only accepts a JSON body, so the
    classic point-list request uses GET). With a custom model the request is
    a POST /route JSON body — the only way GraphHopper flex accepts it.
    Returns (status_code, parsed_json_or_error_text).
    """
    url = f"http://127.0.0.1:{engine.app_port}/route"
    try:
        if custom_model:
            payload = {
                "points": [[p["lon"], p["lat"]] for p in points],
                "profile": profile,
                "locale": "en",
                "points_encoded": False,
                "custom_model": custom_model,
            }
            if max_visited_nodes is not None:
                payload["max_visited_nodes"] = max_visited_nodes
            resp = requests.post(
                url,
                json=payload,
                headers={"Content-Type": "application/json"},
                timeout=settings.SNAP_UPSTREAM_TIMEOUT,
            )
        else:
            params = [("point", f'{p["lat"]},{p["lon"]}') for p in points]
            params += [
                ("profile", profile),
                ("points_encoded", "false"),
                ("locale", "en"),
            ]
            if max_visited_nodes is not None:
                params.append(("max_visited_nodes", str(max_visited_nodes)))
            resp = requests.get(url, params=params, timeout=settings.SNAP_UPSTREAM_TIMEOUT)
    except requests.RequestException as exc:
        return 0, f"Upstream {engine.name} unreachable: {exc}"
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, resp.text[:2000]


def resolve_snap_settings(mapping, requested_accuracy: float = None) -> dict:
    """Merge the Admin-stored per-mode tuning with an optional request-level
    gps_accuracy override (honored only when mapping.allow_request_override)."""
    accuracy = mapping.default_gps_accuracy
    source = "admin"
    if requested_accuracy is not None and mapping.allow_request_override:
        accuracy = requested_accuracy
        source = "request"
    return {
        "gps_accuracy": float(accuracy) if accuracy is not None else None,
        "beta": float(mapping.transition_probability_beta)
        if mapping.transition_probability_beta is not None
        else None,
        "max_visited_nodes": mapping.max_visited_nodes,
        "endpoint_type": mapping.endpoint_type,
        "custom_model": mapping.dynamic_custom_model_json or None,
        "gps_accuracy_source": source,
    }


def perform_snap(
    mapping,
    points,
    gpx_xml: str = None,
    requested_accuracy: float = None,
    profile_override: str = None,
):
    """Resolve the Admin-stored settings and call the configured upstream
    endpoint for `mapping`.

    `points` is a list of {lat, lon[, timestamp]} dicts; `gpx_xml` (when given)
    is forwarded verbatim to /match. Returns (status_code, data, applied_settings)
    where applied_settings includes the resolved profile for the response
    metadata. Raises ValueError for invalid settings/overrides (callers map it
    to HTTP 400).
    """
    engine = mapping.engine
    profile = mapping.engine_profile
    supported = engine.supported_profile_list
    if profile_override:
        if supported and profile_override not in supported:
            raise ValueError(
                f"profile_override '{profile_override}' is not supported by {engine.name}. "
                f"Supported: {', '.join(supported)}"
            )
        profile = profile_override

    applied = resolve_snap_settings(mapping, requested_accuracy)
    applied["engine"] = engine.slug
    applied["profile"] = profile
    if applied["gps_accuracy"] is not None and applied["gps_accuracy"] <= 0:
        raise ValueError("gps_accuracy must be > 0.")

    if applied["endpoint_type"] == "route":
        if not points or len(points) < 2:
            raise ValueError("At least two points are required for /route requests.")
        status, data = upstream_route(
            engine,
            profile,
            points,
            max_visited_nodes=applied["max_visited_nodes"],
            custom_model=applied["custom_model"],
        )
    else:
        if gpx_xml is None or applied["custom_model"]:
            gpx_xml = build_gpx(points or [])
        status, data = upstream_match(
            engine,
            profile,
            gpx_xml=gpx_xml,
            gps_accuracy=applied["gps_accuracy"],
            beta=applied["beta"],
            max_visited_nodes=applied["max_visited_nodes"],
            custom_model=applied["custom_model"],
            points=points,
        )
    return status, data, applied


def _path_points(path):
    points = path.get("points")
    if isinstance(points, str):
        return decode_polyline(points)
    if isinstance(points, dict):
        return points.get("coordinates", [])
    return []


def _extract_edge_ids(data):
    """Best-effort edge ids from the engine's map_matching section."""
    ids = []
    segments = data.get("map_matching") or []
    if isinstance(segments, list):
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            route = seg.get("route") or seg.get("edges") or []
            if isinstance(route, list):
                ids.extend(e for e in route if isinstance(e, (int, str)))
    return ids


def normalize_response(
    mode: str,
    engine,
    profile: str,
    data: dict,
    gpx_xml: str = None,
    gps_accuracy: float = None,
) -> dict:
    """Convert an upstream /match response into the unified snap schema."""
    paths = data.get("paths") or []
    path = paths[0] if paths else {}

    coordinates = _path_points(path)
    matched_geometry = {"type": "LineString", "coordinates": coordinates}

    snapped_points = []
    snapped_waypoints = path.get("snapped_waypoints")
    sw_coords = None
    if isinstance(snapped_waypoints, dict):
        sw_coords = snapped_waypoints.get("coordinates")
    elif isinstance(snapped_waypoints, str):
        sw_coords = decode_polyline(snapped_waypoints)

    if sw_coords and isinstance(gpx_xml, str):
        input_points = parse_gpx_points(gpx_xml)
        edge_ids = _extract_edge_ids(data)
        for i, (pt, snapped) in enumerate(zip(input_points, sw_coords)):
            snapped_lat, snapped_lon = snapped[1], snapped[0]
            snapped_points.append(
                {
                    "lat": pt["lat"],
                    "lon": pt["lon"],
                    "snapped_lat": snapped_lat,
                    "snapped_lon": snapped_lon,
                    "edge_id": edge_ids[i] if i < len(edge_ids) else None,
                }
            )

    return {
        "mode": mode,
        "engine": engine.slug,
        "profile": profile,
        "matched_geometry": matched_geometry,
        "distance_meters": path.get("distance"),
        "time_ms": path.get("time"),
        "snapped_points": snapped_points,
        "gps_accuracy": gps_accuracy,
    }
