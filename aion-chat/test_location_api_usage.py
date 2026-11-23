import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import location
from routes import location as location_routes


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _FakeAsyncClient:
    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, url, params=None):
        if url.endswith("/geocode/regeo"):
            return _FakeResponse({
                "status": "1",
                "regeocode": {
                    "formatted_address": "测试地址",
                    "addressComponent": {"adcode": "110101"},
                },
            })
        if url.endswith("/weather/weatherInfo") and params["extensions"] == "base":
            return _FakeResponse({"status": "1", "lives": [{"weather": "晴"}]})
        if url.endswith("/weather/weatherInfo"):
            return _FakeResponse({
                "status": "1",
                "forecasts": [{"casts": [{"date": "2026-08-25"}]}],
            })
        if url.endswith("/place/around"):
            return _FakeResponse({"status": "1", "pois": []})
        raise AssertionError(f"unexpected URL: {url}")


class AmapUsageCounterTest(unittest.IsolatedAsyncioTestCase):
    async def test_each_outbound_amap_request_is_counted_by_service(self):
        with tempfile.TemporaryDirectory() as tmp:
            usage_path = Path(tmp) / "amap_usage.json"
            with (
                patch.object(location, "AMAP_USAGE_PATH", usage_path, create=True),
                patch.object(location.httpx, "AsyncClient", _FakeAsyncClient),
            ):
                await location.amap_regeo(116.3, 39.9, "test-key")
                await location.amap_weather("110101", "test-key")
                await location.amap_poi_search(116.3, 39.9, "050000", "test-key")

            usage = json.loads(usage_path.read_text(encoding="utf-8"))
            self.assertEqual(
                {"regeo": 1, "weather": 2, "poi": 1, "total": 4},
                usage["counts"],
            )

    async def test_usage_file_failure_does_not_block_the_amap_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing_parent_path = Path(tmp) / "missing" / "amap_usage.json"
            with (
                patch.object(location, "AMAP_USAGE_PATH", missing_parent_path),
                patch.object(location.httpx, "AsyncClient", _FakeAsyncClient),
            ):
                result = await location.amap_regeo(116.3, 39.9, "test-key")

        self.assertEqual("测试地址", result["address"])


class HeartbeatAmapPolicyTest(unittest.IsolatedAsyncioTestCase):
    async def test_moving_outside_refreshes_address_without_poi_or_fresh_weather(self):
        now = time.time()
        config = {
            **location.DEFAULT_LOCATION_CONFIG,
            "amap_key": "test-key",
            "enabled": True,
            "home_lng": 116.0,
            "home_lat": 39.9,
            "movement_threshold": 500,
            "quiet_hours_enabled": False,
        }
        status = {
            **location.DEFAULT_LOCATION_STATUS,
            "state": "outside",
            "lng": 116.3,
            "lat": 39.9,
            "last_api_lng": 116.3,
            "last_api_lat": 39.9,
            "address": "旧地址",
            "adcode": "110101",
            "weather": {"weather": "晴"},
            "forecast": [{"date": "2026-08-25"}],
            "weather_fetched_at": now - 60,
            "updated_at": now - 600,
        }

        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "location_config.json"
            status_path = Path(tmp) / "location_status.json"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            status_path.write_text(json.dumps(status), encoding="utf-8")

            async def fail_weather(*args, **kwargs):
                raise AssertionError("fresh cached weather must not be queried")

            async def fail_poi(*args, **kwargs):
                raise AssertionError("automatic heartbeats must not query POIs")

            with (
                patch.object(location, "LOCATION_CONFIG_PATH", config_path),
                patch.object(location, "LOCATION_STATUS_PATH", status_path),
                patch.object(location, "amap_regeo", new=AsyncMock(return_value={
                    "address": "新地址",
                    "adcode": "110101",
                })),
                patch.object(location, "amap_weather", new=fail_weather),
                patch.object(location, "amap_poi_search", new=fail_poi),
                patch.object(location.manager, "broadcast", new=AsyncMock()),
            ):
                result = await location.process_heartbeat(
                    116.31,
                    39.9,
                    is_gcj02=True,
                    skip_sentinel=True,
                )

            saved = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertTrue(result["full_api"])
            self.assertEqual("新地址", saved["address"])
            self.assertEqual({"weather": "晴"}, saved["weather"])
            self.assertEqual([], saved["nearby_pois"].get("餐饮美食", []))
            self.assertEqual(status["weather_fetched_at"], saved["weather_fetched_at"])

    async def test_weather_refreshes_after_one_hour_without_a_poi_search(self):
        now = time.time()
        config = {
            **location.DEFAULT_LOCATION_CONFIG,
            "amap_key": "test-key",
            "enabled": True,
            "home_lng": 116.0,
            "home_lat": 39.9,
            "quiet_hours_enabled": False,
        }
        status = {
            **location.DEFAULT_LOCATION_STATUS,
            "state": "outside",
            "lng": 116.3,
            "lat": 39.9,
            "last_api_lng": 116.3,
            "last_api_lat": 39.9,
            "address": "测试地址",
            "adcode": "110101",
            "weather": {"weather": "雨"},
            "forecast": [],
            "weather_fetched_at": now - 61 * 60,
            "updated_at": now - 600,
        }

        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "location_config.json"
            status_path = Path(tmp) / "location_status.json"
            config_path.write_text(json.dumps(config), encoding="utf-8")
            status_path.write_text(json.dumps(status), encoding="utf-8")

            async def fail_poi(*args, **kwargs):
                raise AssertionError("weather refresh must not query POIs")

            with (
                patch.object(location, "LOCATION_CONFIG_PATH", config_path),
                patch.object(location, "LOCATION_STATUS_PATH", status_path),
                patch.object(location, "amap_weather", new=AsyncMock(return_value={
                    "live": {"weather": "晴"},
                    "forecast": [],
                })),
                patch.object(location, "amap_poi_search", new=fail_poi),
                patch.object(location.manager, "broadcast", new=AsyncMock()),
            ):
                await location.process_heartbeat(
                    116.3,
                    39.9,
                    is_gcj02=True,
                    skip_sentinel=True,
                )

            saved = json.loads(status_path.read_text(encoding="utf-8"))
            self.assertEqual({"weather": "晴"}, saved["weather"])
            self.assertGreater(saved["weather_fetched_at"], status["weather_fetched_at"])


class LocationConfigPrivacyTest(unittest.TestCase):
    def test_config_endpoint_never_returns_the_raw_amap_key(self):
        app = FastAPI()
        app.include_router(location_routes.router)
        with (
            patch.object(location_routes, "load_location_config", return_value={
                **location.DEFAULT_LOCATION_CONFIG,
                "amap_key": "1234567890abcdef",
            }),
            patch.object(location_routes, "load_amap_usage", return_value={
                "date": "2026-08-25",
                "counts": {"regeo": 1, "weather": 2, "poi": 3, "total": 6},
            }, create=True),
        ):
            payload = TestClient(app).get("/api/location/config").json()

        self.assertEqual("", payload["amap_key"])
        self.assertEqual("1234********cdef", payload["amap_key_masked"])
        self.assertTrue(payload["amap_key_configured"])
        self.assertEqual(6, payload["amap_usage_today"]["counts"]["total"])
        self.assertNotIn("1234567890abcdef", json.dumps(payload))


class LocationPromptFreshnessTest(unittest.IsolatedAsyncioTestCase):
    def _cfg(self):
        return {
            **location.DEFAULT_LOCATION_CONFIG,
            "enabled": True,
            "amap_key": "test-key",
            "home_lng": 120.0,
            "home_lat": 30.0,
        }

    def test_same_day_fresh_status_keeps_compact_format(self):
        now = time.mktime((2026, 11, 23, 13, 0, 0, 0, 0, -1))
        updated_at = now - 15 * 60
        status = {
            **location.DEFAULT_LOCATION_STATUS,
            "state": "at_home",
            "address": "测试家园",
            "distance_from_home": 120,
            "weather": {"weather": "晴", "temperature": "18", "humidity": "40", "winddirection": "东", "windpower": "2"},
            "weather_fetched_at": now - 20 * 60,
            "steps": 3456,
            "step_logical_date": "2026-11-23",
            "updated_at": updated_at,
        }
        with (
            patch.object(location, "load_location_config", return_value=self._cfg()),
            patch.object(location, "load_location_status", return_value=status),
            patch.object(location.time, "time", return_value=now),
        ):
            text = location.format_location_for_prompt()

        self.assertIn("天气：晴 18°C 湿度40% 东风2级", text)
        self.assertIn("今日运动步数：3456 步", text)
        self.assertIn("位置更新时间：12:45:00", text)
        self.assertNotIn("仅供参考", text)
        self.assertNotIn("历史缓存", text)

    def test_same_day_stale_status_marks_age_and_weather_cache_tier(self):
        now = time.mktime((2026, 11, 23, 15, 0, 0, 0, 0, -1))
        status_4h = {
            **location.DEFAULT_LOCATION_STATUS,
            "state": "at_home",
            "address": "测试家园",
            "weather": {"weather": "多云", "temperature": "16"},
            "weather_fetched_at": now - 4 * 3600,
            "steps": 1200,
            "step_logical_date": "2026-11-23",
            "updated_at": now - 4 * 3600,
        }
        with (
            patch.object(location, "load_location_config", return_value=self._cfg()),
            patch.object(location, "load_location_status", return_value=status_4h),
            patch.object(location.time, "time", return_value=now),
        ):
            text_4h = location.format_location_for_prompt()

        self.assertIn("天气（历史缓存）：多云 16°C", text_4h)
        self.assertIn("位置更新时间：11:00:00（距今约4小时，手机可能未及时上报，仅供参考）", text_4h)
        self.assertIn("今日运动步数：1200 步", text_4h)

        status_7h = {
            **status_4h,
            "weather_fetched_at": now - 7 * 3600,
            "updated_at": now - 7 * 3600,
        }
        with (
            patch.object(location, "load_location_config", return_value=self._cfg()),
            patch.object(location, "load_location_status", return_value=status_7h),
            patch.object(location.time, "time", return_value=now),
        ):
            text_7h = location.format_location_for_prompt()

        self.assertNotIn("天气", text_7h)
        self.assertIn("位置更新时间：08:00:00（距今约7小时，手机可能未及时上报，仅供参考）", text_7h)

    def test_cross_day_stale_status_shows_full_date_and_drops_yesterday_weather_and_steps(self):
        now = time.mktime((2026, 11, 23, 13, 0, 0, 0, 0, -1))
        yesterday_ts = time.mktime((2026, 11, 22, 20, 1, 26, 0, 0, -1))
        status = {
            **location.DEFAULT_LOCATION_STATUS,
            "state": "at_home",
            "address": "测试家园",
            "weather": {"weather": "晴", "temperature": "12"},
            "weather_fetched_at": yesterday_ts,
            "steps": 9254,
            "step_logical_date": "2026-11-22",
            "updated_at": yesterday_ts,
        }
        with (
            patch.object(location, "load_location_config", return_value=self._cfg()),
            patch.object(location, "load_location_status", return_value=status),
            patch.object(location.time, "time", return_value=now),
        ):
            text = location.format_location_for_prompt()

        self.assertIn("位置更新时间：2026-11-22 20:01:26（非今日，距今约16小时，手机未及时上报，仅供参考）", text)
        self.assertNotIn("天气", text)
        self.assertNotIn("今日运动步数", text)

    def test_step_logical_day_boundary_at_five_am(self):
        yesterday_ts = time.mktime((2026, 11, 22, 23, 30, 0, 0, 0, -1))
        status = {
            **location.DEFAULT_LOCATION_STATUS,
            "state": "at_home",
            "steps": 9254,
            "step_logical_date": "2026-11-22",
            "updated_at": yesterday_ts,
        }
        at_3am = time.mktime((2026, 11, 23, 3, 0, 0, 0, 0, -1))
        at_6am = time.mktime((2026, 11, 23, 6, 0, 0, 0, 0, -1))

        with (
            patch.object(location, "load_location_config", return_value=self._cfg()),
            patch.object(location, "load_location_status", return_value=status),
            patch.object(location.time, "time", return_value=at_3am),
        ):
            self.assertIn("今日运动步数：9254 步", location.format_location_for_prompt())

        with (
            patch.object(location, "load_location_config", return_value=self._cfg()),
            patch.object(location, "load_location_status", return_value=status),
            patch.object(location.time, "time", return_value=at_6am),
        ):
            self.assertNotIn("今日运动步数", location.format_location_for_prompt())

    async def test_process_heartbeat_persists_logical_date_and_drops_stale_steps_across_day(self):
        yesterday_ts = time.mktime((2026, 11, 22, 20, 1, 26, 0, 0, -1))
        today_noon = time.mktime((2026, 11, 23, 12, 0, 0, 0, 0, -1))
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "location_config.json"
            status_path = Path(tmp) / "location_status.json"
            config_path.write_text(json.dumps(self._cfg()), encoding="utf-8")
            status_path.write_text(
                json.dumps({
                    **location.DEFAULT_LOCATION_STATUS,
                    "state": "at_home",
                    "lng": 120.0,
                    "lat": 30.0,
                    "last_api_lng": 120.0,
                    "last_api_lat": 30.0,
                    "adcode": "330106",
                    "weather": {"weather": "晴"},
                    "weather_fetched_at": yesterday_ts,
                    "updated_at": yesterday_ts,
                    "steps": 9254,
                    "step_logical_date": "2026-11-22",
                }),
                encoding="utf-8",
            )
            with (
                patch.object(location, "LOCATION_CONFIG_PATH", config_path),
                patch.object(location, "LOCATION_STATUS_PATH", status_path),
                patch.object(location, "amap_weather", new=AsyncMock(return_value={"live": {"weather": "阴"}, "forecast": []})),
                patch.object(location.manager, "broadcast", new=AsyncMock()),
                patch.object(location.time, "time", return_value=today_noon),
            ):
                await location.process_heartbeat(120.0, 30.0, is_gcj02=True, skip_sentinel=True, steps=None)
                saved_dropped = json.loads(status_path.read_text(encoding="utf-8"))
                self.assertNotIn("steps", saved_dropped)
                self.assertNotIn("step_logical_date", saved_dropped)

                await location.process_heartbeat(
                    120.0,
                    30.0,
                    is_gcj02=True,
                    skip_sentinel=True,
                    steps=512,
                    step_logical_date="2026-11-23",
                )
                saved_with_steps = json.loads(status_path.read_text(encoding="utf-8"))
                self.assertEqual(512, saved_with_steps["steps"])
                self.assertEqual("2026-11-23", saved_with_steps["step_logical_date"])


if __name__ == "__main__":
    unittest.main()
