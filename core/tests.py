"""Tests for the ModeRouteMapping Django Admin (list_editable tuning, JSON
validation, Quick Test Snap view) and the seed_engines presets."""
import json
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from api.mapping_cache import get_active_mapping
from core.management.commands.seed_engines import MAPPINGS
from core.models import ModeRouteMapping, RoutingEngine

MATCH_RESPONSE = {
    "paths": [
        {
            "distance": 1234.5,
            "time": 90500,
            "points": {"type": "LineString", "coordinates": [[-0.1278, 51.5074]]},
            "snapped_waypoints": {
                "type": "MultiPoint",
                "coordinates": [[-0.12781, 51.50741]],
            },
        }
    ]
}


def fake_response(status=200, payload=MATCH_RESPONSE):
    resp = mock.MagicMock()
    resp.status_code = status
    resp.json.return_value = payload
    resp.text = json.dumps(payload)
    return resp


def make_mapping(**overrides):
    engine, _ = RoutingEngine.objects.get_or_create(
        slug="graphhopper-test",
        defaults=dict(
            name="GraphHopper",
            jar_path="/tmp/x.jar",
            config_path="/tmp/x.yml",
            working_dir="/tmp",
            graph_cache_dir="/tmp/cache",
            app_port=8991,
            admin_port=8992,
            systemd_service_name="graphhopper-test.service",
            supported_profiles="bus",
        ),
    )
    defaults = dict(mode="bus", engine=engine, engine_profile="bus",
                    default_gps_accuracy=5.0, transition_probability_beta=2.0,
                    max_visited_nodes=3000, endpoint_type="match")
    defaults.update(overrides)
    return ModeRouteMapping.objects.create(**defaults)


class ModeRouteMappingAdminTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.superuser = User.objects.create_superuser(
            "ops", "ops@example.com", "test1234"
        )
        cls.mapping = make_mapping()

    def setUp(self):
        cache.clear()
        self.client.login(username="ops", password="test1234")

    def test_changelist_shows_editable_tuning_columns(self):
        response = self.client.get(reverse("admin:core_moderoutemapping_changelist"))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        # list_editable inputs render per row
        self.assertIn('name="form-0-default_gps_accuracy"', content)
        self.assertIn('name="form-0-transition_probability_beta"', content)
        self.assertIn('name="form-0-endpoint_type"', content)
        self.assertIn('name="form-0-is_active"', content)
        self.assertIn("5.0", content)

    def test_change_form_groups_and_json_widget(self):
        response = self.client.get(
            reverse("admin:core_moderoutemapping_change", args=[self.mapping.pk])
        )
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("Routing Target", content)
        self.assertIn("Map-Matching Precision Tuning", content)
        self.assertIn("Advanced Dynamic Custom Model", content)
        self.assertIn("Quick Test Snap", content)  # object-tools button

    def test_custom_model_validation_rejects_bad_json_shape(self):
        url = reverse("admin:core_moderoutemapping_change", args=[self.mapping.pk])
        data = {
            "mode": "bus",
            "engine": self.mapping.engine.pk,
            "engine_profile": "bus",
            "default_gps_accuracy": 5.0,
            "transition_probability_beta": 2.0,
            "max_visited_nodes": 3000,
            "endpoint_type": "match",
            "allow_request_override": "on",
            "is_active": "on",
            "note": "",
            "dynamic_custom_model_json": '{"priority": [{"value": 0.5}]}',  # missing op
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "must be an object with an &#x27;op&#x27; key")

        data["dynamic_custom_model_json"] = '{"speed": [], "bogus": 1}'
        response = self.client.post(url, data)
        self.assertContains(response, "Unknown custom_model key(s): bogus")

        data["dynamic_custom_model_json"] = (
            '{"speed": [{"op": "multiply", "value": 1.2}], "distance_influence": 0.5}'
        )
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)  # saved
        self.mapping.refresh_from_db()
        self.assertEqual(
            self.mapping.dynamic_custom_model_json,
            {"speed": [{"op": "multiply", "value": 1.2}], "distance_influence": 0.5},
        )

    def test_list_editable_save_invalidates_cache(self):
        self.client.get(reverse("admin:core_moderoutemapping_changelist"))
        get_active_mapping("bus")  # warm the cache with accuracy 5.0
        url = reverse("admin:core_moderoutemapping_changelist")
        data = {
            "form-TOTAL_FORMS": "1",
            "form-INITIAL_FORMS": "1",
            "form-MIN_NUM_FORMS": "0",
            "form-MAX_NUM_FORMS": "1000",
            "form-0-mode": "bus",
            "form-0-id": str(self.mapping.pk),
            "form-0-default_gps_accuracy": "20.0",
            "form-0-transition_probability_beta": "3.5",
            "form-0-endpoint_type": "match",
            "form-0-is_active": "on",
            "_save": "Save",
        }
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.mapping.refresh_from_db()
        self.assertEqual(self.mapping.default_gps_accuracy, 20.0)
        # cached copy must reflect the new value immediately
        fresh = get_active_mapping("bus")
        self.assertEqual(fresh.default_gps_accuracy, 20.0)

    def test_quick_test_snap_get(self):
        url = reverse("admin:core_moderoutemapping_test_snap", args=[self.mapping.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("Quick Test Snap", content)
        self.assertIn("5.0", content)  # saved default_gps_accuracy shown
        self.assertIn("Map Matching (/match)", content)

    def test_quick_test_snap_post_success(self):
        url = reverse("admin:core_moderoutemapping_test_snap", args=[self.mapping.pk])
        with mock.patch("api.client.requests.post", return_value=fake_response()) as post:
            response = self.client.post(
                url, {"coordinates": "51.5074,-0.1278\n51.5081,-0.1265", "gps_accuracy": ""}
            )
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("1234.5", content)  # distance
        self.assertIn("LineString", content)  # GeoJSON
        self.assertIn("51.50741", content)  # snapped point
        params = post.call_args.kwargs["params"]
        # saved default_gps_accuracy (5.0) was used
        self.assertEqual(params["gps_accuracy"], 5.0)
        self.assertEqual(params["beta"], 2.0)
        self.assertEqual(params["max_visited_nodes"], 3000)

    def test_quick_test_snap_post_with_accuracy_override(self):
        url = reverse("admin:core_moderoutemapping_test_snap", args=[self.mapping.pk])
        with mock.patch("api.client.requests.post", return_value=fake_response()) as post:
            response = self.client.post(
                url, {"coordinates": "51.5074,-0.1278\n51.5081,-0.1265", "gps_accuracy": "18"}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(post.call_args.kwargs["params"]["gps_accuracy"], 18.0)

    def test_quick_test_snap_post_bad_coordinates(self):
        url = reverse("admin:core_moderoutemapping_test_snap", args=[self.mapping.pk])
        response = self.client.post(url, {"coordinates": "51.5074", "gps_accuracy": ""})
        content = response.content.decode()
        self.assertIn("expected &#x27;lat,lon&#x27;", content)

    def test_quick_test_snap_post_too_many_points(self):
        url = reverse("admin:core_moderoutemapping_test_snap", args=[self.mapping.pk])
        coords = "\n".join(f"51.50{i},-0.127{i}" for i in range(6))
        response = self.client.post(url, {"coordinates": coords, "gps_accuracy": ""})
        self.assertContains(response, "At most 5 coordinates allowed")

    def test_quick_test_snap_route_endpoint(self):
        self.mapping.endpoint_type = "route"
        self.mapping.save()
        url = reverse("admin:core_moderoutemapping_test_snap", args=[self.mapping.pk])
        with mock.patch("api.client.requests.get", return_value=fake_response()) as get:
            response = self.client.post(
                url, {"coordinates": "51.5074,-0.1278\n51.5081,-0.1265", "gps_accuracy": ""}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(get.call_args.kwargs["params"][0], ("point", "51.5074,-0.1278"))

    def test_quick_test_snap_upstream_error_displayed(self):
        url = reverse("admin:core_moderoutemapping_test_snap", args=[self.mapping.pk])
        with mock.patch(
            "api.client.requests.post", return_value=fake_response(status=400, payload={})
        ):
            response = self.client.post(
                url, {"coordinates": "51.5074,-0.1278\n51.5081,-0.1265", "gps_accuracy": ""}
            )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "returned 400")

    def test_quick_test_snap_requires_staff(self):
        self.client.logout()
        url = reverse("admin:core_moderoutemapping_test_snap", args=[self.mapping.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)  # redirect to admin login


class SeedEnginesTests(TestCase):
    def test_seed_applies_default_presets(self):
        from django.core.management import call_command

        call_command("seed_engines", verbosity=0)
        presets = {m[0]: m for m in MAPPINGS}
        for mode in ("bus", "road", "rail", "metro"):
            mapping = ModeRouteMapping.objects.get(mode=mode)
            preset = presets[mode]
            self.assertEqual(mapping.engine.slug, preset[1])
            self.assertEqual(mapping.engine_profile, preset[2])
            self.assertEqual(mapping.endpoint_type, preset[3])
            self.assertEqual(mapping.default_gps_accuracy, preset[4])
            self.assertEqual(mapping.transition_probability_beta, preset[5])
            self.assertEqual(mapping.max_visited_nodes, preset[6])
            self.assertTrue(mapping.is_active)
        # the task's headline presets
        self.assertEqual(
            ModeRouteMapping.objects.get(mode="bus").default_gps_accuracy, 5.0
        )
        self.assertEqual(
            ModeRouteMapping.objects.get(mode="road").default_gps_accuracy, 15.0
        )

    def test_seed_keep_tuning_preserves_admin_edits(self):
        from django.core.management import call_command

        call_command("seed_engines", verbosity=0)
        bus = ModeRouteMapping.objects.get(mode="bus")
        bus.default_gps_accuracy = 12.5
        bus.transition_probability_beta = 3.0
        bus.endpoint_type = "route"
        bus.save()
        call_command("seed_engines", "--keep-tuning", verbosity=0)
        bus.refresh_from_db()
        self.assertEqual(bus.default_gps_accuracy, 12.5)
        self.assertEqual(bus.transition_probability_beta, 3.0)
        self.assertEqual(bus.endpoint_type, "route")
        # without --keep-tuning the presets are enforced again
        call_command("seed_engines", verbosity=0)
        bus.refresh_from_db()
        self.assertEqual(bus.default_gps_accuracy, 5.0)
        self.assertEqual(bus.transition_probability_beta, 2.0)
        self.assertEqual(bus.endpoint_type, "match")

    def test_seed_enforces_single_active_mapping(self):
        from django.core.management import call_command

        call_command("seed_engines", verbosity=0)
        extra = make_mapping(mode="bus", is_active=False)
        extra.is_active = False
        extra.save()
        call_command("seed_engines", verbosity=0)
        active = ModeRouteMapping.objects.filter(mode="bus", is_active=True)
        self.assertEqual(active.count(), 1)
        self.assertNotEqual(active.first().pk, extra.pk)
