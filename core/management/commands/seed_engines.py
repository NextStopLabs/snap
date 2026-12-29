"""Seed RoutingEngine + ModeRouteMapping rows for the production server.

Idempotent: safe to run repeatedly; existing rows are updated.
"""
from django.core.management.base import BaseCommand

from core.models import ModeRouteMapping, RoutingEngine

ORR = {
    "name": "ORR",
    "slug": "orr",
    "jar_path": "/root/OpenRailRouting/target/railway_routing-1.1.jar",
    "config_path": "/root/OpenRailRouting/config.yml",
    "working_dir": "/root/OpenRailRouting",
    "graph_cache_dir": "/root/OpenRailRouting/graph-cache-global",
    "app_port": 8989,
    "admin_port": 8990,
    "java_heap_import": "14g",
    "java_heap_server": "6g",
    "systemd_service_name": "orr.service",
    "supported_profiles": (
        "rail,tgv_all,non_tgv,tramtrain,all_tracks,gauge_1435,"
        "preferred_direction,15kv-ac_750v-dc"
    ),
    "is_active": True,
}

GRAPHHOPPER = {
    "name": "GraphHopper",
    "slug": "graphhopper",
    "jar_path": "/root/GraphHopper/graphhopper-web-11.1.jar",
    "config_path": "/root/GraphHopper/config.yml",
    "working_dir": "/root/GraphHopper",
    "graph_cache_dir": "/root/GraphHopper/graph-cache-global",
    "app_port": 8991,
    "admin_port": 8992,
    "java_heap_import": "14g",
    "java_heap_server": "6g",
    "systemd_service_name": "graphhopper.service",
    "supported_profiles": "bus",
    "is_active": True,
}

MAPPINGS = [
    # (public mode, engine slug, upstream engine profile, note)
    ("rail", "orr", "rail", "Long-distance rail via ORR"),
    ("metro", "orr", "tramtrain", "Metro/subway via ORR tramtrain"),
    ("tram", "orr", "tramtrain", "Tram / light rail via ORR tramtrain"),
    ("road", "graphhopper", "bus", "Road mode via GraphHopper"),
    ("bus", "graphhopper", "bus", "Bus mode via GraphHopper"),
    ("coach", "graphhopper", "bus", "Coach mode via GraphHopper"),
]


class Command(BaseCommand):
    help = "Seed RoutingEngine and ModeRouteMapping records with production paths."

    def handle(self, *args, **options):
        orr, _ = RoutingEngine.objects.update_or_create(slug=ORR["slug"], defaults=ORR)
        gh, _ = RoutingEngine.objects.update_or_create(
            slug=GRAPHHOPPER["slug"], defaults=GRAPHHOPPER
        )
        self.stdout.write(self.style.SUCCESS(f"Seeded engine {orr}"))
        self.stdout.write(self.style.SUCCESS(f"Seeded engine {gh}"))

        for mode, engine_slug, profile, note in MAPPINGS:
            engine = RoutingEngine.objects.get(slug=engine_slug)
            mapping = ModeRouteMapping.objects.filter(mode=mode).first()
            if mapping is None:
                mapping = ModeRouteMapping(mode=mode)
            mapping.engine = engine
            mapping.engine_profile = profile
            mapping.is_active = True
            mapping.note = note
            mapping.save()
            # enforce a single active mapping per public mode
            ModeRouteMapping.objects.filter(mode=mode).exclude(pk=mapping.pk).update(
                is_active=False
            )
            self.stdout.write(self.style.SUCCESS(f"Seeded mapping {mapping}"))

        self.stdout.write(self.style.SUCCESS("Seed complete."))
