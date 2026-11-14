import unittest
from unittest.mock import patch

from web_search import (
    TavilyError,
    WEB_EXTRACT_CMD_PATTERN,
    WEB_SEARCH_CMD_PATTERN,
    WebCommandStreamFilter,
    clean_web_command_text,
    extract_followup_web_commands,
    format_tavily_context,
    format_web_system_message,
    parse_web_extract_command,
    parse_web_search_command,
    run_web_commands,
    web_command_keys,
)


class WebSearchCommandTests(unittest.TestCase):
    def test_clean_web_commands_removes_search_and_extract_tags(self):
        text = "我去查一下[WEB_SEARCH: Tavily API pricing][WEB_EXTRACT:https://example.com/a]等我。"

        self.assertEqual(clean_web_command_text(text), "我去查一下等我。")

    def test_command_patterns_accept_full_width_colons(self):
        self.assertEqual(WEB_SEARCH_CMD_PATTERN.findall("[WEB_SEARCH：OpenAI news]"), ["OpenAI news"])
        self.assertEqual(WEB_EXTRACT_CMD_PATTERN.findall("[WEB_EXTRACT：https://example.com]"), ["https://example.com"])


class WebSearchOptionParsingTests(unittest.TestCase):
    def test_plain_query_has_no_options(self):
        self.assertEqual(parse_web_search_command("OpenAI news"), ("OpenAI news", {}))

    def test_topic_and_time_range_are_parsed(self):
        query, options = parse_web_search_command("AI新闻|topic=news|time_range=day")

        self.assertEqual(query, "AI新闻")
        self.assertEqual(options, {"topic": "news", "time_range": "day"})

    def test_fresh_shorthand_forces_live_fetch(self):
        query, options = parse_web_search_command("今天北京天气|fresh")

        self.assertEqual(query, "今天北京天气")
        self.assertEqual(options, {"max_age_hours": 0})

    def test_explicit_max_age_hours_is_kept(self):
        _, options = parse_web_search_command("iPhone 价格|max_age_hours=6")

        self.assertEqual(options, {"max_age_hours": 6})

    def test_explicit_depth_overrides_auto_selection(self):
        _, options = parse_web_search_command("小众资料|depth=advanced")

        self.assertEqual(options, {"search_depth": "advanced"})

    def test_invalid_option_values_are_dropped_without_breaking_query(self):
        query, options = parse_web_search_command("某查询|topic=不存在|time_range=世纪|max_age_hours=abc")

        self.assertEqual(query, "某查询")
        self.assertEqual(options, {})

    def test_full_width_separator_is_accepted(self):
        query, options = parse_web_search_command("AI新闻｜topic=news")

        self.assertEqual(query, "AI新闻")
        self.assertEqual(options, {"topic": "news"})

    def test_system_message_hides_option_syntax_from_users(self):
        message = format_web_system_message(
            "小岚",
            ["AI新闻|topic=news"],
            ["https://example.com/weather|depth=advanced"],
        )

        self.assertIn("搜索「AI新闻」", message)
        self.assertIn("读取网页「https://example.com/weather」", message)
        self.assertNotIn("topic=news", message)
        self.assertNotIn("depth=advanced", message)

    def test_extract_option_parsing_supports_advanced_and_query(self):
        self.assertEqual(
            parse_web_extract_command("https://example.com/a"),
            ("https://example.com/a", {}),
        )
        self.assertEqual(
            parse_web_extract_command("https://example.com/a|depth=advanced|query=实时温度"),
            ("https://example.com/a", {"extract_depth": "advanced", "query": "实时温度"}),
        )
        self.assertEqual(
            parse_web_extract_command("https://example.com/a｜advanced|depth=invalid"),
            ("https://example.com/a", {"extract_depth": "advanced"}),
        )


class TavilySearchRequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_search_request_enables_auto_parameters_and_answer(self):
        captured = {}

        async def fake_post(url, key, payload, *, timeout):
            captured.update(payload)
            return {"query": payload["query"], "results": []}

        with patch("web_search.tavily_api_key", return_value="tvly-test"), \
             patch("web_search._post_tavily", new=fake_post):
            await run_web_commands(["AI新闻"], [])

        self.assertTrue(captured["auto_parameters"])
        self.assertEqual(captured["search_depth"], "advanced")
        self.assertTrue(captured["include_answer"])
        self.assertFalse(captured["include_raw_content"])
        self.assertTrue(captured["include_usage"])

    async def test_options_are_forwarded_to_the_request(self):
        captured = {}

        async def fake_post(url, key, payload, *, timeout):
            captured.update(payload)
            return {"query": payload["query"], "results": []}

        with patch("web_search.tavily_api_key", return_value="tvly-test"), \
             patch("web_search._post_tavily", new=fake_post):
            await run_web_commands(["AI新闻|topic=news|time_range=day"], [])

        self.assertEqual(captured["topic"], "news")
        self.assertEqual(captured["time_range"], "day")

    async def test_capacity_rejection_retries_without_max_age_hours(self):
        calls = []

        async def fake_post(url, key, payload, *, timeout):
            calls.append(dict(payload))
            if "max_age_hours" in payload:
                raise TavilyError("Tavily 请求失败 [434]: 容量已满")
            return {"query": payload["query"], "results": []}

        with patch("web_search.tavily_api_key", return_value="tvly-test"), \
             patch("web_search._post_tavily", new=fake_post):
            await run_web_commands(["今天天气|fresh"], [])

        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["max_age_hours"], 0)
        self.assertNotIn("max_age_hours", calls[1])

    async def test_other_errors_are_not_retried(self):
        calls = []

        async def fake_post(url, key, payload, *, timeout):
            calls.append(dict(payload))
            raise TavilyError("Tavily 请求失败 [401]: 无效 key")

        with patch("web_search.tavily_api_key", return_value="tvly-test"), \
             patch("web_search._post_tavily", new=fake_post):
            with self.assertRaises(Exception):
                await run_web_commands(["今天天气|fresh"], [])

        self.assertEqual(len(calls), 1)

    async def test_options_survive_the_route_extraction_step(self):
        captured = []

        async def fake_post(url, key, payload, *, timeout):
            captured.append(dict(payload))
            return {"query": payload["query"], "results": []}

        text = "我查一下。[WEB_SEARCH:今天北京天气|fresh] 顺便 [WEB_SEARCH:AI新闻|topic=news|time_range=day]"
        matches = WEB_SEARCH_CMD_PATTERN.findall(text)

        with patch("web_search.tavily_api_key", return_value="tvly-test"), \
             patch("web_search._post_tavily", new=fake_post):
            await run_web_commands(matches, [])

        self.assertEqual(len(captured), 2)
        self.assertEqual(captured[0]["query"], "今天北京天气")
        self.assertEqual(captured[0]["max_age_hours"], 0)
        self.assertEqual(captured[1]["query"], "AI新闻")
        self.assertEqual(captured[1]["topic"], "news")
        self.assertEqual(captured[1]["time_range"], "day")

    async def test_option_syntax_never_leaks_into_visible_text(self):
        stream_filter = WebCommandStreamFilter()

        visible = stream_filter.feed("我去查一下[WEB_SEARCH:今天北京天气|fresh]等我。")
        visible += stream_filter.flush()

        self.assertEqual(visible, "我去查一下等我。")
        self.assertEqual(
            clean_web_command_text("我去查一下[WEB_SEARCH:今天北京天气|fresh]等我。"),
            "我去查一下等我。",
        )

    async def test_extract_defaults_to_advanced_and_forwards_options(self):
        calls = []

        async def fake_post(url, key, payload, *, timeout):
            calls.append((url, dict(payload)))
            return {"results": [{"url": payload["urls"][0], "raw_content": "ok"}]}

        with patch("web_search.tavily_api_key", return_value="tvly-test"), \
             patch("web_search._post_tavily", new=fake_post):
            await run_web_commands(
                [],
                [
                    "https://example.com/default",
                    "https://example.com/basic|depth=basic|query=实时温度",
                ],
            )

        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][1]["extract_depth"], "advanced")
        self.assertNotIn("query", calls[0][1])
        self.assertEqual(calls[1][1]["extract_depth"], "basic")
        self.assertEqual(calls[1][1]["query"], "实时温度")
        self.assertEqual(calls[1][1]["chunks_per_source"], 3)

    async def test_extract_advanced_capacity_rejection_retries_basic(self):
        calls = []

        async def fake_post(url, key, payload, *, timeout):
            calls.append(dict(payload))
            if payload.get("extract_depth") == "advanced":
                raise TavilyError("Tavily 请求失败 [434]: 容量已满")
            return {"results": [{"url": payload["urls"][0], "raw_content": "fallback"}]}

        with patch("web_search.tavily_api_key", return_value="tvly-test"), \
             patch("web_search._post_tavily", new=fake_post):
            await run_web_commands([], ["https://example.com/spa|advanced"])

        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["extract_depth"], "advanced")
        self.assertEqual(calls[1]["extract_depth"], "basic")


class TavilyContextFormattingTests(unittest.TestCase):
    def test_format_search_context_keeps_clean_short_sources(self):
        payload = {
            "query": "OpenAI web search",
            "answer": "A short answer from Tavily should be included when present.",
            "results": [
                {
                    "title": "OpenAI Web Search",
                    "url": "https://developers.openai.com/api/docs/guides/tools-web-search",
                    "content": "Useful summary " * 80,
                    "raw_content": "raw page content should not be included",
                    "published_date": "2026-07-01",
                    "score": 0.92,
                }
            ],
        }

        text = format_tavily_context(payload, kind="search", max_chars_per_item=180)

        self.assertIn("【联网搜索结果】", text)
        self.assertIn("查询：OpenAI web search", text)
        self.assertIn("1. OpenAI Web Search", text)
        self.assertIn("https://developers.openai.com/api/docs/guides/tools-web-search", text)
        self.assertIn("发布时间：2026-07-01", text)
        self.assertNotIn("raw page content", text)
        self.assertLess(len(text), 900)

    def test_format_extract_context_lists_failed_urls_and_truncation_note(self):
        payload = {
            "results": [
                {
                    "title": "Long Article",
                    "url": "https://example.com/article",
                    "raw_content": "Body paragraph " * 400,
                }
            ],
            "failed_results": [
                {"url": "https://example.com/blocked", "error": "HTTP 403 Forbidden"}
            ],
        }

        text = format_tavily_context(payload, kind="extract", max_chars_per_item=1500)

        self.assertIn("【网页读取结果】", text)
        self.assertIn("网页正文共", text)
        self.assertIn("已截取前 1500 字符", text)
        self.assertIn("https://example.com/blocked（HTTP 403 Forbidden）", text)


class TavilyExtractBudgetAndFollowupTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_extract_preserves_content_beyond_1200_chars(self):
        long_body = "A" * 5000 + "TAIL_MARKER"

        async def fake_post(url, key, payload, *, timeout):
            return {"results": [{"url": payload["urls"][0], "raw_content": long_body}]}

        with patch("web_search.tavily_api_key", return_value="tvly-test"), \
             patch("web_search._post_tavily", new=fake_post):
            contexts = await run_web_commands([], ["https://example.com/report"])

        self.assertEqual(len(contexts), 1)
        self.assertIn("TAIL_MARKER", contexts[0])
        self.assertNotIn("已截取前", contexts[0])

    async def test_multiple_extracts_dedupe_scale_budget_and_keep_partial_successes(self):
        called_urls = []

        async def fake_post(url, key, payload, *, timeout):
            target = payload["urls"][0]
            called_urls.append(target)
            if target.endswith("/fail"):
                raise TavilyError("Tavily 请求失败 [504]: timeout")
            return {"results": [{"url": target, "raw_content": target + ":" + ("X" * 7000)}]}

        with patch("web_search.tavily_api_key", return_value="tvly-test"), \
             patch("web_search._post_tavily", new=fake_post):
            contexts = await run_web_commands(
                [],
                [
                    "https://example.com/one",
                    "https://example.com/one",
                    "https://example.com/fail",
                    "https://example.com/three",
                ],
            )

        self.assertEqual(
            called_urls,
            ["https://example.com/one", "https://example.com/fail", "https://example.com/three"],
        )
        self.assertEqual(len(contexts), 3)
        self.assertIn("已截取前 6000 字符", contexts[0])
        self.assertIn("读取失败", contexts[1])
        self.assertIn("https://example.com/fail", contexts[1])
        self.assertIn("已截取前 6000 字符", contexts[2])

    def test_extract_followup_web_commands_filters_already_executed_items(self):
        seen = web_command_keys(["OpenAI incident"], ["https://example.com/one"])
        reply = (
            "我补看另外两篇。"
            "[WEB_SEARCH:OpenAI incident]"
            "[WEB_SEARCH:OpenAI Hugging Face incident]"
            "[WEB_EXTRACT:<https://example.com/one>]"
            "[WEB_EXTRACT:https://example.com/two]"
            "[WEB_EXTRACT:https://example.com/three]"
        )

        searches, extracts = extract_followup_web_commands(reply, executed_keys=seen)

        self.assertEqual(searches, ["OpenAI Hugging Face incident"])
        self.assertEqual(
            extracts,
            ["https://example.com/two", "https://example.com/three"],
        )

    async def test_capability_prompt_mentions_multiple_web_extract_commands(self):
        import capabilities

        with patch.object(capabilities, "is_capability_enabled", side_effect=lambda k: k == "web_search"), \
             patch.object(capabilities, "_is_web_search_available", return_value=True), \
             patch.object(capabilities, "proactive_ability_text", return_value=""), \
             patch.object(capabilities, "autonomy_prompt_text", return_value=""):
            items = await capabilities.build_capability_prompt_items("知")

        joined = "\n".join(items)
        self.assertIn("[WEB_EXTRACT:完整URL]", joined)
        self.assertIn("一轮最多 3 条", joined)


if __name__ == "__main__":
    unittest.main()
