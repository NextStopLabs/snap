"""GPX 1.1 helpers: build GPX from JSON points, parse points back out."""
import time
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape


def _iso_ts(ts, index):
    if ts:
        return ts
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + index))


def build_gpx(points) -> str:
    """Convert a list of {lat, lon, timestamp?} dicts into a GPX 1.1 track."""
    lines = [
        '<?xml version="1.1" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="snap-platform" '
        'xmlns="http://www.topografix.com/GPX/1/1">',
        "  <trk><name>snap-platform-trace</name><trkseg>",
    ]
    for i, point in enumerate(points):
        lat = float(point["lat"])
        lon = float(point["lon"])
        ts = _iso_ts(point.get("timestamp"), i)
        lines.append(
            f'    <trkpt lat="{lat:.7f}" lon="{lon:.7f}">'
            f"<time>{escape(ts)}</time></trkpt>"
        )
    lines += ["    </trkseg></trk>", "</gpx>"]
    return "\n".join(lines)


def parse_gpx_points(gpx_xml: str):
    """Extract lat/lon (+optional time) from trkpt/wpt elements."""
    points = []
    try:
        root = ET.fromstring(gpx_xml)
    except ET.ParseError:
        return points
    for el in root.iter():
        tag = el.tag.rsplit("}", 1)[-1]
        if tag in ("trkpt", "wpt", "rtept"):
            try:
                lat = float(el.attrib["lat"])
                lon = float(el.attrib["lon"])
            except (KeyError, ValueError):
                continue
            ts = None
            time_el = el.find("{*}time")
            if time_el is not None and time_el.text:
                ts = time_el.text.strip()
            points.append({"lat": lat, "lon": lon, "timestamp": ts})
    return points


def decode_polyline(encoded: str, precision: int = 5):
    """Decode an encoded polyline (fallback when the engine returns one)."""
    factor = 10.0**precision
    coords = []
    index = lat = lon = 0
    while index < len(encoded):
        for target in ("lat", "lon"):
            result = 1
            shift = 0
            while True:
                if index >= len(encoded):
                    return coords
                byte = ord(encoded[index]) - 63
                index += 1
                result |= (byte & 0x1F) << shift
                shift += 5
                if byte < 0x20:
                    break
            delta = ~(result >> 1) if result & 1 else result >> 1
            if target == "lat":
                lat += delta
            else:
                lon += delta
        coords.append([round(lon / factor, 6), round(lat / factor, 6)])
    return coords
