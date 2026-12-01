import asyncio
import json
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import chat_quota as service
from chat_quota import QuotaError, QuotaMonitor, parse_agy_quota, parse_codex_quota, parse_kiro_quota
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
        with self.assertRaises(QuotaError):
            parse_kiro_quota({"success": True, "data": {"usageBreakdowns": [
                {"resourceType": "CREDIT", "used": False, "limit": 50},
            ]}})

    def test_kiro_reports_billing_and_bonus_credits_separately(self):
        groups = parse_kiro_quota({"success": True, "data": {
            "planName": "KIRO FREE", "billingCycleReset": "2027-01-01",
            "usageBreakdowns": [{"resourceType": "CREDIT", "used": 3.5, "limit": 50},
                                {"resourceType": "OTHER", "used": 1, "limit": 2}],
            "bonusCredits": [{"used": 10, "total": 500}], "addOnCredits": [{"used": 110, "total": 100}],
        }})
        self.assertEqual(groups[0]["name"], "KIRO FREE")
        plan, bonus, addon = groups[0]["buckets"]
        self.assertEqual(plan, {"window": "订阅额度", "remaining": 93, "reset_at": "2027-01-01",
                                "credits_remaining": 46.5, "credits_limit": 50})
        self.assertEqual((bonus["credits_remaining"], bonus["reset_at"]), (490, None))
        self.assertEqual((addon["credits_remaining"], addon["remaining"]), (0, 0))

    def test_only_local_origin_can_query_and_read_only_fetch_never_spawns(self):
        app = FastAPI()
        app.include_router(chat_quota.router)
        fake = AsyncMock(return_value=[{"name": "Codex", "buckets": []}])
        kiro = AsyncMock(return_value=[{"name": "Kiro", "buckets": []}])
        with patch.dict(chat_quota.monitors, {"codex": QuotaMonitor(fake), "kiro": QuotaMonitor(kiro)}):
            with TestClient(app, base_url="http://localhost:8080", client=("127.0.0.1", 50000)) as client:
                result = client.get("/api/chat-quota")
                self.assertEqual(result.status_code, 200)
                self.assertEqual(result.headers["cache-control"], "no-store")
                self.assertEqual(set(result.json()), {"codex", "agy", "kiro"})
                self.assertIsNone(result.json()["codex"]["updated_at"])
                self.assertEqual(client.post("/api/chat-quota/codex/refresh").status_code, 403)
                self.assertEqual(client.post(
                    "/api/chat-quota/codex/refresh", headers={"Origin": "https://example.test"},
                ).status_code, 403)
                fake.assert_not_awaited()
                kiro.assert_not_awaited()
                headers = {"Origin": "http://localhost:8080"}
                self.assertEqual(client.post("/api/chat-quota/other/refresh", headers=headers).status_code, 422)
                result = client.post("/api/chat-quota/codex/refresh", headers=headers)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(client.get("/api/chat-quota").json()["codex"], result.json())
                fake.assert_awaited_once()
                result = client.post("/api/chat-quota/kiro/refresh", headers=headers)
                self.assertEqual(result.status_code, 200)
                self.assertEqual(client.get("/api/chat-quota").json()["kiro"], result.json())
            with TestClient(app, base_url="http://localhost:8080", client=("192.0.2.10", 50000)) as remote:
                self.assertEqual(remote.get("/api/chat-quota").status_code, 403)
                for source in chat_quota.monitors:
                    self.assertEqual(remote.post(f"/api/chat-quota/{source}/refresh", headers=headers).status_code, 403)
                fake.assert_awaited_once()
                kiro.assert_awaited_once()


class KiroQuotaQueryTests(unittest.IsolatedAsyncioTestCase):
    def fake_kiro(self, usage_reply):
        def wire(message):
            return (json.dumps({"jsonrpc": "2.0", **message}) + "\n").encode()

        process = Mock()
        process.stdin.drain = AsyncMock()
        process.stdout.readline = AsyncMock(side_effect=[
            wire({"id": 1, "result": {"protocolVersion": 1}}),
            wire({"method": "session/update", "params": {}}),
            wire(usage_reply),
        ])
        self.enterContext(patch.object(service.kiro_acp, "find_binary", return_value="fake-kiro"))
        launch = self.enterContext(patch.object(service.asyncio, "create_subprocess_exec",
                                               new_callable=AsyncMock, return_value=process))
        close = self.enterContext(patch.object(service, "terminate_process_tree", new_callable=AsyncMock))
        return process, launch, close

    async def test_only_sends_account_read_and_uses_the_chat_login_profile(self):
        process, launch, close = self.fake_kiro({"id": 2, "result": {"success": True, "data": {
            "usageBreakdowns": [{"resourceType": "CREDIT", "used": 30, "limit": 50}],
        }}})
        result = await service.query_kiro_quota()
        self.assertEqual(result[0]["buckets"][0]["credits_remaining"], 20)
        requests = [json.loads(call.args[0]) for call in process.stdin.write.call_args_list]
        self.assertEqual([msg["method"] for msg in requests], ["initialize", "_kiro/account/getUsage"])
        self.assertEqual(requests[-1]["params"], {})
        self.assertEqual(launch.call_args.args, ("fake-kiro", "acp", "--agent-engine=v3", "--auth-method=cli"))
        self.assertEqual(launch.call_args.kwargs["env"]["KIRO_HOME"], str(service.kiro_acp.profile_home()))
        self.assertFalse(Path(launch.call_args.kwargs["cwd"]).exists())
        close.assert_awaited_once_with(process)

    async def test_unsupported_kiro_cli_returns_an_actionable_error_and_closes(self):
        process, _, close = self.fake_kiro({"id": 2, "error": {"code": -32601, "message": "Not found"}})
        with self.assertRaisesRegex(QuotaError, "不支持"):
            await service.query_kiro_quota()
        close.assert_awaited_once_with(process)

    async def test_missing_kiro_cli_is_reported_without_starting_a_process(self):
        with patch.object(service.kiro_acp, "find_binary", return_value=None), \
                patch.object(service.asyncio, "create_subprocess_exec", new_callable=AsyncMock) as launch:
            with self.assertRaisesRegex(QuotaError, "没有找到 Kiro CLI"):
                await service.query_kiro_quota()
            launch.assert_not_awaited()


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
