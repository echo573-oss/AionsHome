import unittest
from unittest.mock import AsyncMock, patch

import capabilities
import location
from context_builder import strip_tool_commands
from tts import _STRIP_PATTERNS
from web_search import WebCommandStreamFilter


class WeatherCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        location._CITY_ADCODE_CACHE.clear()

    def test_pattern_and_stream_filter_hide_weather_command(self):
        self.assertEqual(location.WEATHER_CMD_PATTERN.findall("我查一下[WEATHER:杭州]"), ["杭州"])
        self.assertEqual(location.WEATHER_CMD_PATTERN.findall("[WEATHER：北京]"), ["北京"])

        stream_filter = WebCommandStreamFilter()
        visible = stream_filter.feed("我查一下[WEATHER:杭州]稍等。")
        visible += stream_filter.flush()
        self.assertEqual(visible, "我查一下稍等。")

        self.assertEqual(strip_tool_commands("杭州现在[WEATHER:杭州]很凉快"), "杭州现在很凉快")
        tts_cleaned = "我看看[WEATHER:杭州]外面"
        for pat in _STRIP_PATTERNS:
            tts_cleaned = pat.sub("", tts_cleaned)
        self.assertEqual(tts_cleaned, "我看看外面")

    async def test_query_hangzhou_weather_resolves_adcode_and_caches(self):
        adcode_mock = AsyncMock(return_value={"adcode": "330100", "name": "杭州市"})
        weather_mock = AsyncMock(
            return_value={
                "live": {
                    "province": "浙江",
                    "city": "杭州市",
                    "weather": "多云",
                    "temperature": "19",
                    "humidity": "62",
                    "winddirection": "东北",
                    "windpower": "≤3",
                    "reporttime": "2026-11-13 09:00:00",
                },
                "forecast": [
                    {
                        "date": "2026-11-13",
                        "dayweather": "多云",
                        "nightweather": "晴",
                        "daytemp": "22",
                        "nighttemp": "12",
                    }
                ],
            }
        )

        with patch.object(location, "load_location_config", return_value={"amap_key": "amap-test"}), \
             patch.object(location, "amap_city_adcode", new=adcode_mock), \
             patch.object(location, "amap_weather", new=weather_mock):
            result = await location.query_amap_weather_for_cities(["杭州", "杭州"])

        adcode_mock.assert_awaited_once_with("杭州", "amap-test")
        weather_mock.assert_awaited_once_with("330100", "amap-test")
        self.assertIn("杭州市", result)
        self.assertIn("实时温度：19°C", result)
        self.assertIn("天气：多云", result)
        self.assertIn("2026-11-13：多云转晴，12~22°C", result)

    async def test_query_current_weather_uses_location_status_adcode(self):
        weather_mock = AsyncMock(
            return_value={
                "live": {"city": "西湖区", "weather": "晴", "temperature": "21"},
                "forecast": [],
            }
        )
        with patch.object(location, "load_location_config", return_value={"amap_key": "amap-test"}), \
             patch.object(location, "load_location_status", return_value={"adcode": "330106", "address": "杭州市西湖区"}), \
             patch.object(location, "amap_weather", new=weather_mock):
            result = await location.query_amap_weather_for_cities(["当前"])

        weather_mock.assert_awaited_once_with("330106", "amap-test")
        self.assertIn("杭州市西湖区", result)
        self.assertIn("实时温度：21°C", result)

    async def test_unknown_or_overseas_city_guides_fallback_to_web_search(self):
        with patch.object(location, "load_location_config", return_value={"amap_key": "amap-test"}), \
             patch.object(location, "amap_city_adcode", new=AsyncMock(return_value=None)):
            result = await location.query_amap_weather_for_cities(["东京"])

        self.assertIn("未在高德行政区划中找到", result)
        self.assertIn("[WEB_SEARCH:", result)

    async def test_capabilities_injects_weather_instruction_when_amap_key_present(self):
        with patch.object(capabilities, "is_capability_enabled", side_effect=lambda k: k == "weather_search"), \
             patch.object(capabilities, "_is_weather_search_available", return_value=True):
            items = await capabilities.build_capability_prompt_items("用户")

        joined = "\n".join(items)
        self.assertIn("[WEATHER:城市名]", joined)
        self.assertIn("[WEATHER:杭州]", joined)


if __name__ == "__main__":
    unittest.main()
