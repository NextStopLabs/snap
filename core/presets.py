"""Preset PBF sources for the quick-launch import form."""

PRESETS = {
    "england": {
        "label": "England (Geofabrik)",
        "url": "https://download.geofabrik.de/europe/united-kingdom/england-latest.osm.pbf",
        "approx_size_gb": 2,
    },
    "great_britain": {
        "label": "Great Britain (Geofabrik)",
        "url": "https://download.geofabrik.de/europe/great-britain-latest.osm.pbf",
        "approx_size_gb": 4,
    },
    "europe": {
        "label": "Europe (Geofabrik)",
        "url": "https://download.geofabrik.de/europe-latest.osm.pbf",
        "approx_size_gb": 30,
    },
    "planet": {
        "label": "Global Planet (planet.openstreetmap.org)",
        "url": "https://planet.openstreetmap.org/pbf/planet-latest.osm.pbf",
        "approx_size_gb": 85,
    },
}


def presets_sorted():
    return sorted(PRESETS.items())
