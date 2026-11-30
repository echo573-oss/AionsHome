"""ACP 服务的通用 JSON-RPC 行式传输，不包含供应商权限与会话策略。"""

import json


class AcpProtocolError(RuntimeError):
    pass


class StdioRpc:
    def __init__(self, process):
        self.process = process
        self.request_id = 0

    async def send(self, **message):
        wire = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False)
        self.process.stdin.write((wire + "\n").encode("utf-8"))
        await self.process.stdin.drain()

    async def request(self, method, params):
        self.request_id += 1
        await self.send(id=self.request_id, method=method, params=params)
        return self.request_id

    async def read(self):
        raw = await self.process.stdout.readline()
        if not raw:
            raise AcpProtocolError("ACP 连接已关闭，请检查登录和网络")
        message = json.loads(raw)
        if not isinstance(message, dict):
            raise AcpProtocolError("ACP 响应格式不兼容")
        return message
