import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from chat_quota import QuotaError, QuotaMonitor, parse_agy_quota, parse_codex_quota
from routes import chat_quota


class ChatQuotaTests(unittest.TestCase):
    def test_agy_uses_group_buckets_instead_of_chat_token_counts(self):
        report = {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [
            {"name": "Gemini", "buckets": [{"window": "5h", "remaining_fraction": .7654}]},
            {"name": "Claude 和 GPT", "buckets": [{"name": "共享", "remaining_fraction": 0}]},
        ]}}}
        groups = parse_agy_quota(report)
        self.assertEqual(groups[0]["buckets"][0]["remaining"], 76.54)
        self.assertEqual(groups[1]["buckets"][0]["remaining"], 0)

    def test_codex_prefers_shared_account_windows(self):
        report = {"rateLimits": {"limitId": "model", "primary": {"usedPercent": 91}},
                  "rateLimitsByLimitId": {"codex": {
                      "primary": {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": 1700000000},
                      "secondary": {"usedPercent": 25, "windowDurationMins": 10080},
                  }}}
        primary, secondary = parse_codex_quota(report)[0]["buckets"]
        self.assertEqual((primary["window"], primary["remaining"]), ("5 小时", 88))
        self.assertEqual(primary["reset_at"], "2023-11-14T22:13:20+00:00")
        self.assertEqual((secondary["window"], secondary["remaining"]), ("每周", 75))
        with self.assertRaises(QuotaError):
            parse_codex_quota({"rateLimits": report["rateLimits"]})

    def test_bad_reports_are_not_displayed_as_zero(self):
        with self.assertRaises(QuotaError):
            parse_agy_quota({"status": "SUCCESS", "response": "0%"})
        with self.assertRaises(QuotaError):
            parse_codex_quota({"rateLimits": {"primary": {"usedPercent": True}}})

    def test_only_local_origin_can_query_and_read_only_fetch_never_spawns(self):
        app = FastAPI()
        app.include_router(chat_quota.router)
        fake = AsyncMock(return_value=[{"name": "Codex", "buckets": []}])
        with patch.dict(chat_quota.monitors, {"codex": QuotaMonitor(fake)}):
            with TestClient(app, base_url="http://localhost:8080", client=("127.0.0.1", 50000)) as client:
                result = client.get("/api/chat-quota")
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.headers["cache-control"], "no-store")
                self.assertIsNone(result.json()["codex"]["updated_at"])
                self.assertEqual(client.post("/api/chat-quota/codex/refresh").status_code, 403)
                self.assertEqual(client.post(
                    "/api/chat-quota/codex/refresh", headers={"Origin": "https://example.test"},
                ).status_code, 403)
                fake.assert_not_awaited()
                headers = {"Origin": "http://localhost:8080"}
                self.assertEqual(client.post("/api/chat-quota/other/refresh", headers=headers).status_code, 422)
                result = client.post("/api/chat-quota/codex/refresh", headers=headers)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(client.get("/api/chat-quota").json()["codex"], result.json())
                fake.assert_awaited_once()
            with TestClient(app, base_url="http://localhost:8080", client=("192.0.2.10", 50000)) as remote:
                self.assertEqual(remote.get("/api/chat-quota").status_code, 403)
                self.assertEqual(remote.post("/api/chat-quota/codex/refresh", headers=headers).status_code, 403)
                fake.assert_awaited_once()


class QuotaMonitorTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_refreshes_share_one_query(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def query():
            entered.set()
            await release.wait()
            return [{"name": "Codex", "buckets": []}]

        monitor = QuotaMonitor(AsyncMock(side_effect=query))
        first = asyncio.create_task(monitor.refresh())
        await entered.wait()
        second = asyncio.create_task(monitor.refresh())
        await asyncio.sleep(0)
        release.set()
        self.assertEqual(await first, await second)
        monitor.query.assert_awaited_once()

    async def test_refresh_failure_keeps_last_results_and_timestamp(self):
        groups = [{"name": "AGY", "buckets": []}]
        monitor = QuotaMonitor(AsyncMock(side_effect=[groups, QuotaError("查询失败"), groups]))
        first = await monitor.refresh()
        failure = await monitor.refresh()
        self.assertEqual(failure, {**first, "error": "查询失败"})
        self.assertIsNone((await monitor.refresh())["error"])
