"""Codex 子进程环境的代理兜底测试。

背景：代理软件换了端口后，系统环境变量常常还指着旧端口。
死代理比没代理更糟——请求会被送到没人监听的端口直接 refused，
Codex 侧表现为 `failed to connect to Responses WebSocket` 并无限重试。
"""
import socket
import unittest

import ai_providers


class CodexProxyEnvTests(unittest.TestCase):
    def _live_port(self) -> int:
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        sock.listen(1)
        self.addCleanup(sock.close)
        return sock.getsockname()[1]

    def _closed_port(self) -> int:
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    def test_dead_local_proxy_is_dropped(self):
        dead = self._closed_port()
        env = ai_providers._drop_dead_proxy_vars({
            'HTTP_PROXY': f'http://127.0.0.1:{dead}',
            'HTTPS_PROXY': f'http://127.0.0.1:{dead}',
            'ALL_PROXY': f'http://127.0.0.1:{dead}',
        })
        self.assertNotIn('HTTP_PROXY', env)
        self.assertNotIn('HTTPS_PROXY', env)
        self.assertNotIn('ALL_PROXY', env)

    def test_live_local_proxy_is_kept(self):
        live = self._live_port()
        proxy = f'http://127.0.0.1:{live}'
        env = ai_providers._drop_dead_proxy_vars({'HTTPS_PROXY': proxy})
        self.assertEqual(env['HTTPS_PROXY'], proxy)

    def test_remote_proxy_is_kept(self):
        env = ai_providers._drop_dead_proxy_vars({'HTTPS_PROXY': 'https://proxy.example.com:8443'})
        self.assertEqual(env['HTTPS_PROXY'], 'https://proxy.example.com:8443')

    def test_only_the_dead_variable_is_dropped(self):
        live = self._live_port()
        dead = self._closed_port()
        env = ai_providers._drop_dead_proxy_vars({
            'HTTP_PROXY': f'http://127.0.0.1:{dead}',
            'HTTPS_PROXY': f'http://127.0.0.1:{live}',
        })
        self.assertNotIn('HTTP_PROXY', env)
        self.assertIn('HTTPS_PROXY', env)

    def test_environment_without_proxy_is_untouched(self):
        env = ai_providers._drop_dead_proxy_vars({'NO_COLOR': '1', 'HOME': '/tmp'})
        self.assertEqual(env, {'NO_COLOR': '1', 'HOME': '/tmp'})


if __name__ == '__main__':
    unittest.main()
