"""事件循环感知的 httpx.AsyncClient 连接池。

高频外发 HTTP 请求（LLM 流式接口、哨兵调用、TTS 语音合成、高德地图、聊天室桥接）
通过 ``acquire_http_client(httpx, ...)`` 复用长连接池，减少重复 TCP/TLS 握手耗时；
同时在测试对模块级 ``httpx.AsyncClient`` 打补丁时自动直通退回原调用路径，保持完全兼容。
"""

import asyncio
import contextlib
import contextvars
import os
import weakref

import httpx

_REAL_ASYNC_CLIENT = httpx.AsyncClient
_UNSET = object()
_DEFAULT_POOL_LIMITS = httpx.Limits(
    max_connections=100,
    max_keepalive_connections=30,
    keepalive_expiry=60.0,
)
_PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
)
_POOLS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple, httpx.AsyncClient]] = (
    weakref.WeakKeyDictionary()
)
_CLOSED_LOOPS: weakref.WeakSet[asyncio.AbstractEventLoop] = weakref.WeakSet()
_REVOKED_TASKS: weakref.WeakSet[asyncio.Task] = weakref.WeakSet()
_LOOP_GENERATION: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, int] = weakref.WeakKeyDictionary()
_REVOKED_GENERATIONS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, set[int]] = (
    weakref.WeakKeyDictionary()
)
_LIFESPAN_TOKEN: contextvars.ContextVar[tuple[asyncio.AbstractEventLoop, int] | None] = (
    contextvars.ContextVar("http_pool_lifespan_token", default=None)
)


def revoke_http_pool_task(task: asyncio.Task | None) -> None:
    """将停机超时的残余任务永久拉黑，即使同事件循环开启新一轮生命周期也不得再借用连接池。"""
    if isinstance(task, asyncio.Task):
        _REVOKED_TASKS.add(task)


def reopen_http_pool() -> int:
    """在服务启动或新生命周期开始时解除当前事件循环的连接池停机封锁，并签发新的生命周期代际令牌。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return 0
    _CLOSED_LOOPS.discard(loop)
    next_gen = _LOOP_GENERATION.get(loop, 0) + 1
    _LOOP_GENERATION[loop] = next_gen
    _LIFESPAN_TOKEN.set((loop, next_gen))
    return next_gen


class _TimeoutBoundClient:
    """为共享连接池客户端绑定单次请求默认 timeout 的轻量代理包装。"""

    def __init__(self, client: httpx.AsyncClient, timeout) -> None:
        self._wrapped_client = client
        self._timeout = timeout

    def request(self, *args, **kwargs):
        kwargs.setdefault("timeout", self._timeout)
        return self._wrapped_client.request(*args, **kwargs)

    def stream(self, *args, **kwargs):
        # stream() 同步返回异步上下文管理器，不可设为 async def。
        kwargs.setdefault("timeout", self._timeout)
        return self._wrapped_client.stream(*args, **kwargs)

    def get(self, *args, **kwargs):
        kwargs.setdefault("timeout", self._timeout)
        return self._wrapped_client.get(*args, **kwargs)

    def post(self, *args, **kwargs):
        kwargs.setdefault("timeout", self._timeout)
        return self._wrapped_client.post(*args, **kwargs)

    def put(self, *args, **kwargs):
        kwargs.setdefault("timeout", self._timeout)
        return self._wrapped_client.put(*args, **kwargs)

    def patch(self, *args, **kwargs):
        kwargs.setdefault("timeout", self._timeout)
        return self._wrapped_client.patch(*args, **kwargs)

    def delete(self, *args, **kwargs):
        kwargs.setdefault("timeout", self._timeout)
        return self._wrapped_client.delete(*args, **kwargs)

    def head(self, *args, **kwargs):
        kwargs.setdefault("timeout", self._timeout)
        return self._wrapped_client.head(*args, **kwargs)

    def options(self, *args, **kwargs):
        kwargs.setdefault("timeout", self._timeout)
        return self._wrapped_client.options(*args, **kwargs)

    def __getattr__(self, name: str):
        return getattr(self._wrapped_client, name)


@contextlib.asynccontextmanager
async def acquire_http_client(
    module_httpx=httpx,
    *,
    timeout=_UNSET,
    proxy=_UNSET,
    trust_env=_UNSET,
    follow_redirects=_UNSET,
):
    """获取当前事件循环复用的 AsyncClient；若测试替身替换了 AsyncClient 则直接透传。"""
    if getattr(module_httpx, "AsyncClient", None) is not _REAL_ASYNC_CLIENT:
        init_kwargs = {}
        if timeout is not _UNSET:
            init_kwargs["timeout"] = timeout
        if proxy is not _UNSET:
            init_kwargs["proxy"] = proxy
        if trust_env is not _UNSET:
            init_kwargs["trust_env"] = trust_env
        if follow_redirects is not _UNSET:
            init_kwargs["follow_redirects"] = follow_redirects
        async with module_httpx.AsyncClient(**init_kwargs) as client:
            yield client
        return

    pool_proxy = None if proxy is _UNSET else proxy
    pool_trust_env = True if trust_env is _UNSET else bool(trust_env)
    pool_follow_redirects = False if follow_redirects is _UNSET else bool(follow_redirects)
    env_sig = (
        tuple(os.environ.get(k, "") for k in _PROXY_ENV_KEYS)
        if (pool_trust_env and pool_proxy is None)
        else ()
    )
    pool_key = (pool_proxy, pool_trust_env, pool_follow_redirects, env_sig)

    loop = asyncio.get_running_loop()
    if loop in _CLOSED_LOOPS:
        raise RuntimeError("HTTP connection pool is closed during shutdown")
    cur_task = asyncio.current_task(loop)
    if cur_task is not None and cur_task in _REVOKED_TASKS:
        raise RuntimeError("HTTP connection pool access denied for lingering shutdown task")
    token = _LIFESPAN_TOKEN.get()
    if token is not None:
        tok_loop, tok_gen = token
        if tok_loop is loop and tok_gen in _REVOKED_GENERATIONS.get(loop, ()):
            raise RuntimeError("HTTP connection pool access denied for revoked lifespan generation")
    loop_pool = _POOLS.setdefault(loop, {})
    client = loop_pool.get(pool_key)
    if client is None or client.is_closed:
        client_kwargs = {
            "limits": _DEFAULT_POOL_LIMITS,
            "trust_env": pool_trust_env,
            "follow_redirects": pool_follow_redirects,
        }
        if pool_proxy is not None:
            client_kwargs["proxy"] = pool_proxy
        client = _REAL_ASYNC_CLIENT(**client_kwargs)
        loop_pool[pool_key] = client

    yield client if timeout is _UNSET else _TimeoutBoundClient(client, timeout)


async def close_all_http_clients(*, for_shutdown: bool = False) -> None:
    """关闭当前事件循环内已缓存的所有连接池客户端；停机阶段可封锁后续残余任务重建连接池。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if for_shutdown:
        _CLOSED_LOOPS.add(loop)
        cur_gen = _LOOP_GENERATION.get(loop, 0)
        if cur_gen > 0:
            _REVOKED_GENERATIONS.setdefault(loop, set()).add(cur_gen)
    loop_pool = _POOLS.pop(loop, None)
    if not loop_pool:
        return
    for client in loop_pool.values():
        if not client.is_closed:
            with contextlib.suppress(Exception):
                await client.aclose()
