"""Upstream engine client: forwards GPX traces to /match and normalizes
GraphHopper / OpenRailRouting responses into the unified snap schema."""
import requests
from django.conf import settings

from api.gpx import decode_polyline, parse_gpx_points


def upstream_match(engine, profile: str, gpx_xml: str, gps_accuracy: float):
    """POST the GPX trace to the engine's /match endpoint.

    Returns (status_code, parsed_json_or_error_text).
    """
    params = {
        "profile": profile,
        "type": "json",
        "gps_accuracy": gps_accuracy,
        "points_encoded": "false",
        "locale": "en",
    }
    url = f"http://127.0.0.1:{engine.app_port}/match"
    try:
        resp = requests.post(
            url,
            params=params,
            data=gpx_xml.encode("utf-8"),
            headers={"Content-Type": "application/gpx+xml"},
            timeout=settings.SNAP_UPSTREAM_TIMEOUT,
        )
    except requests.RequestException as exc:
        return 0, f"Upstream {engine.name} unreachable: {exc}"
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, resp.text[:2000]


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
