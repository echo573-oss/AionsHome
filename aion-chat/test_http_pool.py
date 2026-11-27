"""http_pool 连接池与测试 mock 透传回归测试。"""

import asyncio
import os
import types
import unittest
from unittest.mock import MagicMock

import httpx

import http_pool


class HttpPoolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        await http_pool.close_all_http_clients()

    async def test_reuses_client_across_timeouts_and_separates_configs(self):
        observed_timeouts = []

        async def handler(request: httpx.Request) -> httpx.Response:
            observed_timeouts.append(request.extensions.get("timeout"))
            return httpx.Response(200, json={"url": str(request.url)})

        async with http_pool.acquire_http_client(httpx, timeout=30) as c1:
            async with http_pool.acquire_http_client(httpx, timeout=120) as c2:
                async with http_pool.acquire_http_client(httpx, timeout=15, trust_env=False) as c3:
                    # 同 proxy/trust_env/follow_redirects 共享同一个底层 AsyncClient，不同 timeout 通过请求级参数传递
                    self.assertIs(c1._wrapped_client, c2._wrapped_client)
                    self.assertIsNot(c1._wrapped_client, c3._wrapped_client)
                    self.assertEqual(c1._wrapped_client._transport._pool._keepalive_expiry, 60.0)

                    # 验证 _TimeoutBoundClient 在真实 client 上能挂上自定义 transport 并传递 timeout
                    c1._wrapped_client._transport = httpx.MockTransport(handler)
                    resp1 = await c1.get("https://example.test/one")
                    resp2 = await c2.post("https://example.test/two", json={"a": 1})
                    async with c1.stream("GET", "https://example.test/three") as resp3:
                        await resp3.aread()
                        self.assertEqual(resp3.status_code, 200)

        self.assertEqual(resp1.status_code, 200)
        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(
            observed_timeouts,
            [
                httpx.Timeout(30).as_dict(),
                httpx.Timeout(120).as_dict(),
                httpx.Timeout(30).as_dict(),
            ],
        )

    async def test_proxy_env_change_creates_separate_client_when_trust_env_enabled(self):
        orig = os.environ.get("HTTPS_PROXY")
        try:
            os.environ["HTTPS_PROXY"] = "http://127.0.0.1:17897"
            async with http_pool.acquire_http_client(httpx, timeout=10) as c1:
                raw1 = c1._wrapped_client
            os.environ["HTTPS_PROXY"] = "http://127.0.0.1:27897"
            async with http_pool.acquire_http_client(httpx, timeout=10) as c2:
                raw2 = c2._wrapped_client
            self.assertIsNot(raw1, raw2)
        finally:
            if orig is None:
                os.environ.pop("HTTPS_PROXY", None)
            else:
                os.environ["HTTPS_PROXY"] = orig

    async def test_close_all_http_clients_closes_and_rebuilds_next_acquire(self):
        async with http_pool.acquire_http_client(httpx, timeout=20) as c1:
            raw1 = c1._wrapped_client
            self.assertFalse(raw1.is_closed)

        await http_pool.close_all_http_clients()
        self.assertTrue(raw1.is_closed)

        async with http_pool.acquire_http_client(httpx, timeout=20) as c2:
            raw2 = c2._wrapped_client
            self.assertIsNot(raw1, raw2)
            self.assertFalse(raw2.is_closed)

    async def test_revoked_lifespan_generation_blocks_unregistered_child_after_same_loop_reopen(self):
        # 模拟第 1 轮 lifespan 启动上下文中派生出的未登记子任务：
        # 在第 1 轮 shutdown 后、即使同事件循环开启第 2 轮 lifespan，旧代际子任务仍不得借用新连接池
        http_pool.reopen_http_pool()
        gate = asyncio.Event()
        child_results = []

        async def gen1_child():
            await gate.wait()
            try:
                async with http_pool.acquire_http_client(httpx, timeout=10):
                    child_results.append("admitted")
            except RuntimeError:
                child_results.append("rejected")

        child_task = asyncio.create_task(gen1_child())
        await asyncio.sleep(0)

        await http_pool.close_all_http_clients(for_shutdown=True)
        http_pool.reopen_http_pool()
        try:
            async with http_pool.acquire_http_client(httpx, timeout=10) as new_client:
                self.assertFalse(new_client.is_closed)

            gate.set()
            await asyncio.wait_for(child_task, timeout=1.0)
            self.assertEqual(child_results, ["rejected"])
        finally:
            await http_pool.close_all_http_clients()
            http_pool.reopen_http_pool()

    async def test_monkeypatched_module_httpx_bypasses_pool_and_keeps_exact_kwargs(self):
        seen_init_kwargs = []
        seen_calls = []

        class _FakeClient:
            def __init__(self, **kwargs):
                seen_init_kwargs.append(kwargs)

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def post(self, *args, **kwargs):
                seen_calls.append(("post", args, kwargs))
                return MagicMock(status_code=200)

            def stream(self, *args, **kwargs):
                seen_calls.append(("stream", args, kwargs))
                return MagicMock()

        fake_mod = types.SimpleNamespace(AsyncClient=_FakeClient)
        async with http_pool.acquire_http_client(fake_mod, timeout=45, trust_env=False) as client:
            self.assertIsInstance(client, _FakeClient)
            await client.post("https://example.test/tts", json={"k": "v"})
            client.stream("POST", "https://example.test/stream")

        self.assertEqual(seen_init_kwargs, [{"timeout": 45, "trust_env": False}])
        self.assertEqual(seen_calls[0][2], {"json": {"k": "v"}})
        self.assertEqual(seen_calls[1][2], {})


class HttpPoolCrossLoopTests(unittest.TestCase):
    def test_separate_event_loops_never_share_closed_loop_clients(self):
        async def _grab_and_keep():
            async with http_pool.acquire_http_client(httpx, timeout=10) as client:
                return client._wrapped_client

        async def _grab_and_use():
            async with http_pool.acquire_http_client(httpx, timeout=10) as client:
                raw = client._wrapped_client
                raw._transport = httpx.MockTransport(lambda req: httpx.Response(200, text="ok"))
                resp = await client.get("https://example.test/ping")
                await http_pool.close_all_http_clients()
                return raw, resp.status_code

        raw1 = asyncio.run(_grab_and_keep())
        raw2, status = asyncio.run(_grab_and_use())
        self.assertEqual(status, 200)
        self.assertIsNot(raw1, raw2)
        if not raw1.is_closed:
            asyncio.run(raw1.aclose())


if __name__ == "__main__":
    unittest.main()
