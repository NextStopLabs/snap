"""Tests for per-mode map-matching settings (Django Admin stored) and the
/api/snap/{mode} gateway. Upstream engine HTTP calls are mocked."""
import json
from unittest import mock

from django.core.cache import cache
from django.test import TestCase

from api.client import resolve_snap_settings
from api.mapping_cache import cache_key, get_active_mapping, invalidate_mode_cache
from core.models import ModeRouteMapping, RoutingEngine

ENGINE_GRAPH = {
    "name": "GraphHopper",
    "slug": "graphhopper-test",
    "jar_path": "/tmp/x.jar",
    "config_path": "/tmp/x.yml",
    "working_dir": "/tmp",
    "graph_cache_dir": "/tmp/cache",
    "app_port": 8991,
    "admin_port": 8992,
    "systemd_service_name": "graphhopper-test.service",
    "supported_profiles": "bus,car",
}

MATCH_RESPONSE = {
    "paths": [
        {
            "distance": 1234.5,
            "time": 90500,
            "points": {
                "type": "LineString",
                "coordinates": [[-0.1278, 51.5074], [-0.1265, 51.5081]],
            },
            "snapped_waypoints": {
                "type": "MultiPoint",
                "coordinates": [[-0.12781, 51.50741], [-0.12651, 51.50812]],
            },
        }
    ],
    "map_matching": {"distance": 1200.0},
}

POINTS = [
    {"lat": 51.5074, "lon": -0.1278, "timestamp": "2026-12-29T02:00:00Z"},
    {"lat": 51.5081, "lon": -0.1265, "timestamp": "2026-12-29T02:00:10Z"},
]


def fake_response(status=200, payload=None):
    resp = mock.MagicMock()
    resp.status_code = status
    resp.json.return_value = MATCH_RESPONSE if payload is None else payload
    resp.text = json.dumps(payload or MATCH_RESPONSE)
    return resp


def make_mapping(**overrides):
    defaults = dict(
        mode="bus",
        engine_profile="bus",
        default_gps_accuracy=5.0,
        transition_probability_beta=2.0,
        max_visited_nodes=3000,
        endpoint_type="match",
        dynamic_custom_model_json=None,
        allow_request_override=True,
        is_active=True,
    )
    defaults.update(overrides)
    return ModeRouteMapping.objects.create(
        engine=RoutingEngine.objects.create(**ENGINE_GRAPH), **defaults
    )


class ResolveSettingsTests(TestCase):
    def test_admin_defaults_without_request_value(self):
        mapping = make_mapping(default_gps_accuracy=7.5, max_visited_nodes=1500)
        applied = resolve_snap_settings(mapping)
        self.assertEqual(applied["gps_accuracy"], 7.5)
        self.assertEqual(applied["gps_accuracy_source"], "admin")
        self.assertEqual(applied["beta"], 2.0)
        self.assertEqual(applied["max_visited_nodes"], 1500)
        self.assertEqual(applied["endpoint_type"], "match")

    def test_request_override_applied_when_allowed(self):
        mapping = make_mapping(default_gps_accuracy=5.0, allow_request_override=True)
        applied = resolve_snap_settings(
            mapping, requested_accuracy=20.0
        )
        self.assertEqual(applied["gps_accuracy"], 20.0)
        self.assertEqual(applied["gps_accuracy_source"], "request")

    def test_request_override_ignored_when_disallowed(self):
        mapping = make_mapping(default_gps_accuracy=5.0, allow_request_override=False)
        applied = resolve_snap_settings(
            mapping, requested_accuracy=20.0
        )
        self.assertEqual(applied["gps_accuracy"], 5.0)
        self.assertEqual(applied["gps_accuracy_source"], "admin")


class MappingCacheTests(TestCase):
    def setUp(self):
        cache.clear()

    def test_lookup_is_cached_for_ten_seconds(self):
        mapping = make_mapping()
        with self.assertNumQueries(1):
            get_active_mapping("bus")
        with self.assertNumQueries(0):
            get_active_mapping("bus")
        cache.delete(cache_key("bus"))
        self.assertEqual(get_active_mapping("bus").pk, mapping.pk)

    def test_invalidation_on_post_save(self):
        mapping = make_mapping(default_gps_accuracy=5.0)
        get_active_mapping("bus")  # warm cache
        mapping.default_gps_accuracy = 9.0
        mapping.save()  # post_save hook invalidates
        with self.assertNumQueries(1):
            fresh = get_active_mapping("bus")
        self.assertEqual(fresh.default_gps_accuracy, 9.0)

    def test_invalidate_all_modes(self):
        make_mapping()
        get_active_mapping("bus")
        invalidate_mode_cache()
        self.assertIsNone(cache.get(cache_key("bus")))

    def test_missing_mode_raises_does_not_exist(self):
        with self.assertRaises(ModeRouteMapping.DoesNotExist):
            get_active_mapping("coach")
        # and it must not be cached as a negative result
        make_mapping(mode="coach")
        self.assertEqual(get_active_mapping("coach").mode, "coach")


class SnapEndpointTests(TestCase):
    def setUp(self):
        cache.clear()
        self.mapping = make_mapping()
        from core.models import ApiKey

        self.api_key = ApiKey.objects.create(name="tests", rate_limit_per_minute=0)

    def _post_json(self, mode="bus", payload=None, query=""):
        payload = payload or {"points": POINTS}
        return self.client.post(
            f"/api/snap/{mode}{query}",
            data=json.dumps(payload),
            content_type="application/json",
            HTTP_X_API_KEY=self.api_key.key,
        )

    def _post_gpx(self, gpx):
        return self.client.post(
            "/api/snap/bus",
            data=gpx,
            content_type="application/gpx+xml",
            HTTP_X_API_KEY=self.api_key.key,
        )

    def test_missing_api_key_401(self):
        response = self.client.post(
            "/api/snap/bus",
            data=json.dumps({"points": POINTS}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 401)

    def test_unknown_mode_404(self):
        response = self._post_json(mode="railway")
        self.assertEqual(response.status_code, 404)

    def test_match_forwards_admin_settings_and_reports_applied(self):
        with mock.patch("api.client.requests.post", return_value=fake_response()) as post:
            response = self._post_json()
        self.assertEqual(response.status_code, 200)
        body = response.json()
        # admin preset values (gps_accuracy=5.0 default for bus) reach the engine
        params = post.call_args.kwargs["params"]
        self.assertEqual(params["gps_accuracy"], 5.0)
        self.assertEqual(params["beta"], 2.0)
        self.assertEqual(params["max_visited_nodes"], 3000)
        self.assertEqual(params["profile"], "bus")
        self.assertIn("application/gpx+xml", post.call_args.kwargs["headers"]["Content-Type"])
        self.assertEqual(
            body["applied_settings"],
            {
                "gps_accuracy": 5.0,
                "beta": 2.0,
                "max_visited_nodes": 3000,
                "endpoint_type": "match",
                "custom_model": None,
                "gps_accuracy_source": "admin",
                "engine": self.mapping.engine.slug,
                "profile": "bus",
            },
        )
        self.assertEqual(body["gps_accuracy"], 5.0)
        self.assertEqual(body["matched_geometry"]["type"], "LineString")
        self.assertEqual(body["snapped_points"][0]["snapped_lat"], 51.50741)

    def test_json_gps_accuracy_override_allowed(self):
        with mock.patch("api.client.requests.post", return_value=fake_response()) as post:
            response = self._post_json(payload={"points": POINTS, "gps_accuracy": 25})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(post.call_args.kwargs["params"]["gps_accuracy"], 25.0)
        self.assertEqual(response.json()["applied_settings"]["gps_accuracy_source"], "request")

    def test_json_gps_accuracy_override_blocked(self):
        self.mapping.allow_request_override = False
        self.mapping.save()
        with mock.patch("api.client.requests.post", return_value=fake_response()) as post:
            response = self._post_json(payload={"points": POINTS, "gps_accuracy": 25})
        self.assertEqual(response.status_code, 200)
        # admin default wins
        self.assertEqual(post.call_args.kwargs["params"]["gps_accuracy"], 5.0)
        self.assertEqual(response.json()["applied_settings"]["gps_accuracy_source"], "admin")

    def test_query_param_override_allowed(self):
        with mock.patch("api.client.requests.post", return_value=fake_response()) as post:
            response = self._post_json(query="?gps_accuracy=12.5")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(post.call_args.kwargs["params"]["gps_accuracy"], 12.5)

    def test_invalid_accuracy_rejected(self):
        response = self._post_json(payload={"points": POINTS, "gps_accuracy": 0})
        self.assertEqual(response.status_code, 400)

    def test_unsupported_profile_override(self):
        response = self._post_json(payload={"points": POINTS, "profile_override": "truck"})
        self.assertEqual(response.status_code, 400)

    def test_route_endpoint_uses_point_params(self):
        self.mapping.endpoint_type = "route"
        self.mapping.save()
        with mock.patch("api.client.requests.get", return_value=fake_response()) as get, mock.patch(
            "api.client.requests.post"
        ) as post:
            response = self._post_json()
        self.assertEqual(response.status_code, 200)
        post.assert_not_called()
        params = get.call_args.kwargs["params"]
        self.assertEqual(
            params, [("point", "51.5074,-0.1278"), ("point", "51.5081,-0.1265"),
                     ("profile", "bus"), ("points_encoded", "false"),
                     ("locale", "en"), ("max_visited_nodes", "3000")]
        )
        self.assertEqual(response.json()["applied_settings"]["endpoint_type"], "route")

    def test_route_endpoint_requires_two_points(self):
        self.mapping.endpoint_type = "route"
        self.mapping.save()
        response = self._post_json(payload={"points": POINTS[:1]})
        self.assertEqual(response.status_code, 400)

    def test_route_with_custom_model_posts_json(self):
        self.mapping.endpoint_type = "route"
        self.mapping.dynamic_custom_model_json = {
            "priority": [{"op": "multiply", "value": 0.5}]
        }
        self.mapping.save()
        with mock.patch("api.client.requests.post", return_value=fake_response()) as post:
            response = self._post_json()
        self.assertEqual(response.status_code, 200)
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["points"], [[-0.1278, 51.5074], [-0.1265, 51.5081]])
        self.assertEqual(payload["profile"], "bus")
        self.assertFalse(payload["points_encoded"])
        self.assertEqual(
            payload["custom_model"], {"priority": [{"op": "multiply", "value": 0.5}]}
        )
        self.assertEqual(response.json()["applied_settings"]["custom_model"],
                         {"priority": [{"op": "multiply", "value": 0.5}]})

    def test_match_with_custom_model_posts_json(self):
        self.mapping.dynamic_custom_model_json = {
            "priority": [{"op": "multiply", "value": 0.1}]
        }
        self.mapping.save()
        with mock.patch("api.client.requests.post", return_value=fake_response()) as post:
            response = self._post_json()
        self.assertEqual(response.status_code, 200)
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["points"], [[-0.1278, 51.5074], [-0.1265, 51.5081]])
        self.assertEqual(payload["gps_accuracy"], 5.0)
        self.assertEqual(payload["custom_model"], {"priority": [{"op": "multiply", "value": 0.1}]})

    def test_gpx_input_uses_admin_default_accuracy(self):
        gpx = (
            '<?xml version="1.1" encoding="UTF-8"?>'
            '<gpx version="1.1" creator="t" xmlns="http://www.topografix.com/GPX/1/1">'
            "<trk><trkseg>"
            '<trkpt lat="51.5074" lon="-0.1278"><time>2026-12-29T02:00:00Z</time></trkpt>'
            '<trkpt lat="51.5081" lon="-0.1265"><time>2026-12-29T02:00:10Z</time></trkpt>'
            "</trkseg></trk></gpx>"
        )
        with mock.patch("api.client.requests.post", return_value=fake_response()) as post:
            response = self._post_gpx(gpx)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(post.call_args.kwargs["params"]["gps_accuracy"], 5.0)
        self.assertEqual(response.json()["applied_settings"]["gps_accuracy"], 5.0)

    def test_upstream_failure_502(self):
        with mock.patch(
            "api.client.requests.post", return_value=fake_response(status=400, payload={})
        ):
            response = self._post_json()
        self.assertEqual(response.status_code, 502)

    def test_engine_down_502(self):
        import requests as _requests

        with mock.patch(
            "api.client.requests.post",
            side_effect=_requests.ConnectionError("refused"),
        ):
            response = self._post_json()
        self.assertEqual(response.status_code, 502)
