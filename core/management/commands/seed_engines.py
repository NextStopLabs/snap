"""Seed RoutingEngine + ModeRouteMapping rows pointing at the internal
engines/ layout (everything lives inside the project directory).

Idempotent: safe to run repeatedly; existing rows are updated.
Run `manage.py install_engines` first to provision the binaries/configs.
"""
import os

from django.conf import settings
from django.core.management.base import BaseCommand

from core.models import ModeRouteMapping, RoutingEngine

ENGINES_ROOT = os.path.join(str(settings.BASE_DIR), "engines")

ORR = {
    "name": "ORR",
    "slug": "orr",
    "jar_path": os.path.join(ENGINES_ROOT, "orr", "railway_routing-1.1.jar"),
    "config_path": os.path.join(ENGINES_ROOT, "orr", "config.yml"),
    "working_dir": os.path.join(ENGINES_ROOT, "orr"),
    "graph_cache_dir": os.path.join(ENGINES_ROOT, "orr", "graph-cache-global"),
    "app_port": 8989,
    "admin_port": 8990,
    "java_heap_import": "14g",
    "java_heap_server": "6g",
    "systemd_service_name": "orr.service",
    "supported_profiles": "rail,tgv_all,non_tgv,tramtrain,all_tracks,gauge_1435",
    "is_active": True,
}

GRAPHHOPPER = {
    "name": "GraphHopper",
    "slug": "graphhopper",
    "jar_path": os.path.join(ENGINES_ROOT, "graphhopper", "graphhopper-web-11.1.jar"),
    "config_path": os.path.join(ENGINES_ROOT, "graphhopper", "config.yml"),
    "working_dir": os.path.join(ENGINES_ROOT, "graphhopper"),
    "graph_cache_dir": os.path.join(ENGINES_ROOT, "graphhopper", "graph-cache-global"),
    "app_port": 8991,
    "admin_port": 8992,
    "java_heap_import": "14g",
    "java_heap_server": "6g",
    "systemd_service_name": "graphhopper.service",
    "supported_profiles": "bus",
    "is_active": True,
}

MAPPINGS = [
    # (mode, engine slug, profile, endpoint_type, gps_accuracy, beta,
    #  max_visited_nodes, note)
    #
    # Presets are tuned to prevent typical map-matching failures:
    #  - bus: tight 5 m accuracy so parallel bays / lanes at bus stations and
    #    airports don't jump to the adjacent carriageway.
    #  - road/coach: noisier live GPS traces -> more forgiving 15 m.
    #  - rail: 15 m for live train GPS; metro/tram stop-and-go networks 10 m.
    ("rail", "orr", "rail", "match", 15.0, 2.0, 3000, "Long-distance rail via ORR"),
    ("metro", "orr", "tramtrain", "match", 10.0, 2.0, 3000, "Metro/subway via ORR tramtrain"),
    ("tram", "orr", "tramtrain", "match", 10.0, 2.0, 3000, "Tram / light rail via ORR tramtrain"),
    ("road", "graphhopper", "bus", "match", 15.0, 2.0, 3000, "Road mode via GraphHopper"),
    (
        "bus",
        "graphhopper",
        "bus",
        "match",
        5.0,
        2.0,
        3000,
        "Bus mode via GraphHopper (5 m accuracy prevents parallel bay jumps "
        "at bus stations/airports)",
    ),
    ("coach", "graphhopper", "bus", "match", 15.0, 2.0, 3000, "Coach mode via GraphHopper"),
]


class Command(BaseCommand):
    help = (
        "Seed RoutingEngine and ModeRouteMapping records with production paths "
        "and default precision presets. Existing mappings get their tuning "
        "(endpoint_type/gps_accuracy/beta/max_visited_nodes) reset to the "
        "presets unless --keep-tuning is given."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--keep-tuning",
            action="store_true",
            help="Do not overwrite admin-tuned precision values on existing "
            "mappings; presets are only applied to newly created mappings.",
        )

    def handle(self, *args, **options):
        keep_tuning = options["keep_tuning"]
        orr, _ = RoutingEngine.objects.update_or_create(slug=ORR["slug"], defaults=ORR)
        gh, _ = RoutingEngine.objects.update_or_create(
            slug=GRAPHHOPPER["slug"], defaults=GRAPHHOPPER
        )
        self.stdout.write(self.style.SUCCESS(f"Seeded engine {orr}"))
        self.stdout.write(self.style.SUCCESS(f"Seeded engine {gh}"))

        for mode, engine_slug, profile, endpoint_type, accuracy, beta, max_nodes, note in MAPPINGS:
            engine = RoutingEngine.objects.get(slug=engine_slug)
            mapping = ModeRouteMapping.objects.filter(mode=mode).first()
            created = mapping is None
            if created:
                mapping = ModeRouteMapping(mode=mode)
            mapping.engine = engine
            mapping.engine_profile = profile
            mapping.is_active = True
            mapping.note = note
            if not keep_tuning or created:
                mapping.endpoint_type = endpoint_type
                mapping.default_gps_accuracy = accuracy
                mapping.transition_probability_beta = beta
                mapping.max_visited_nodes = max_nodes
            mapping.save()
            # enforce a single active mapping per public mode
            ModeRouteMapping.objects.filter(mode=mode).exclude(pk=mapping.pk).update(
                is_active=False
            )
            tuning = (
                "preset"
                if (not keep_tuning or created)
                else "kept existing tuning (--keep-tuning)"
            )
            self.stdout.write(
                self.style.SUCCESS(
                    f"Seeded mapping {mapping} "
                    f"[endpoint={mapping.endpoint_type}, gps_accuracy="
                    f"{mapping.default_gps_accuracy}, beta="
                    f"{mapping.transition_probability_beta}, "
                    f"max_visited_nodes={mapping.max_visited_nodes}] ({tuning})"
                )
            )

        self.stdout.write(self.style.SUCCESS("Seed complete."))
