"""主服务的入口授权。访问告警、转发/IP 标记和 device cookie 都不是凭据。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import hmac
import importlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import time

import httpx
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse, RedirectResponse

from lan_devices import LanDevices, session_cookie, session_token

_LOCAL_HOSTS = frozenset(
    host + port for host in ("localhost", "127.0.0.1", "[::1]") for port in ("", ":8080")
)
_PROXY_HEADERS = frozenset({
    "forwarded", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "x-real-ip",
    "cf-connecting-ip", "cf-connecting-ipv6", "cf-ray", "cf-ipcountry", "cf-access-jwt-assertion",
    "x-aionshome-lan-proxy",
})
_TAILNETS = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_DNS_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
_CLOUDFLARE_WS_LEASE_SECONDS = 900


def _tail_ip(raw):
    try:
        address = ipaddress.ip_address(raw)
    except ValueError:
        return None
    return address if any(address in network for network in _TAILNETS) else None


@dataclass(frozen=True)
class AccessPolicy:
    cloudflare_host: str = ""
    team: str = ""
    audience: str = ""
    email: str = ""
    tailscale_ip: str = ""
    tailscale_nodes: frozenset[str] = frozenset()
    lan_host: str = ""
    lan_proxy_token: str = field(default="", repr=False)
    lan_devices_path: Path | None = None

    @classmethod
    def load(cls):
        filename = os.environ.get("AIONSHOME_ACCESS_POLICY", "").strip()
        if not filename:
            return None
        try:
            data = json.loads(Path(filename).read_text(encoding="utf-8"))
            if not isinstance(data, dict) or not data or set(data) - {"cloudflare", "tailscale", "lan"}:
                raise ValueError()
            cloud = data.get("cloudflare", {})
            tail = data.get("tailscale", {})
            lan = data.get("lan", {})
            if not all(isinstance(section, dict) for section in (cloud, tail, lan)):
                raise ValueError()
            if "cloudflare" in data and set(cloud) != {"host", "team", "aud", "email"}:
                raise ValueError()
            if "tailscale" in data and set(tail) != {"local_ip", "nodes"}:
                raise ValueError()
            if "lan" in data and set(lan) != {"host", "proxy_token"}:
                raise ValueError()
            host, team, aud, email = (
                cloud.get(key, "").strip().lower() for key in ("host", "team", "aud", "email")
            )
            if cloud and not (
                re.fullmatch(rf"(?:{_DNS_LABEL}\.)+{_DNS_LABEL}", host)
                and len(host) <= 253
                and not host.rsplit(".", 1)[-1].isdigit()
                and re.fullmatch(_DNS_LABEL, team)
                and re.fullmatch(r"[0-9a-f]{64}", aud)
                and re.fullmatch(r"[^\s@*]+@[^\s@*]+", email)
            ):
                raise ValueError()
            local_ip = _tail_ip(tail.get("local_ip", ""))
            nodes = tail.get("nodes", [])
            if tail and not (
                local_ip is not None
                and isinstance(nodes, list) and 1 <= len(nodes) <= 32
                and all(isinstance(n, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", n) for n in nodes)
            ):
                raise ValueError()
            lan_host = lan.get("host", "").strip().lower()
            lan_proof = lan.get("proxy_token", "")
            if lan and not (
                re.fullmatch(rf"(?:{_DNS_LABEL}\.)+{_DNS_LABEL}", lan_host)
                and len(lan_host) <= 253 and not lan_host.rsplit(".", 1)[-1].isdigit()
                and lan_host != host
                and re.fullmatch(r"[A-Za-z0-9_-]{43,128}", lan_proof)
            ):
                raise ValueError()
            lan_path = Path(filename).resolve().with_name("lan-devices.json") if lan else None
            return cls(host, team, aud, email, str(local_ip) if local_ip else "", frozenset(nodes),
                       lan_host, lan_proof, lan_path)
        except (AttributeError, OSError, TypeError, ValueError):
            # 配置写错不是关闭授权的理由；也不把邮箱、AUD 等写进异常日志。
            raise RuntimeError("小家授权配置缺失或无效，已拒绝启动") from None


class CloudflareIdentity:
    def __init__(self, policy, download_keys=None):
        try:
            self.jwt = importlib.import_module("jwt")
        except ImportError:
            raise RuntimeError("启用 Cloudflare 授权需要安装锁定版本的 PyJWT") from None
        self.policy = policy
        self.issuer = f"https://{policy.team}.cloudflareaccess.com"
        self.keys = {}
        self.checked_at = None
        self.lock = asyncio.Lock()
        self.download_keys = download_keys or self._download_keys

    async def _download_keys(self):
        async with httpx.AsyncClient(timeout=4, follow_redirects=False, trust_env=False) as client:
            response = await client.get(self.issuer + "/cdn-cgi/access/certs")
            response.raise_for_status()
            return response.json()

    async def _key_for(self, kid):
        async with self.lock:
            now = time.monotonic()
            age = now - self.checked_at if self.checked_at is not None else float("inf")
            # 没见过的 kid 可以触发轮换，但不能让任意请求不断刷新公钥。
            if age >= 600 or (kid not in self.keys and age >= 15):
                self.checked_at = now
                try:
                    self.keys = {
                        key.key_id: key.key
                        for key in self.jwt.PyJWKSet.from_dict(await self.download_keys()).keys
                        if key.key_type == "RSA" and key.algorithm_name == "RS256" and key.key_id
                    }
                except (httpx.HTTPError, self.jwt.PyJWTError, AttributeError, TypeError, ValueError, KeyError):
                    self.keys = {}
            return self.keys.get(kid)

    async def verify(self, assertion):
        if not assertion or len(assertion) > 16384:
            return None
        try:
            header = self.jwt.get_unverified_header(assertion)
            kid = header.get("kid")
            if header.get("alg") != "RS256" or not isinstance(kid, str) or len(kid) > 128:
                return None
            key = await self._key_for(kid)
            if key is None:
                return None
            claims = self.jwt.decode(
                assertion, key, algorithms=["RS256"], audience=self.policy.audience,
                issuer=self.issuer, options={"require": ["exp", "iat", "iss", "aud", "sub", "email"]},
            )
            if not isinstance(claims["email"], str) or claims["email"].casefold() != self.policy.email:
                return None
            return int(claims["exp"])
        except (self.jwt.PyJWTError, TypeError, ValueError, OverflowError):
            return None


class TailnetIdentity:
    def __init__(self, allowed_nodes, whois=None):
        self.allowed_nodes = allowed_nodes
        self.executable = shutil.which("tailscale")
        self.cache = {}
        self.lock = asyncio.Lock()
        self.whois = whois or self._whois

    async def _whois(self, address):
        if not self.executable:
            return {}
        proc = await asyncio.create_subprocess_exec(
            self.executable, "whois", "--json", address,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        try:
            raw, _ = await asyncio.wait_for(proc.communicate(), timeout=2)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            if proc.returncode is None:
                proc.kill()
                await proc.communicate()
            raise
        return json.loads(raw) if proc.returncode == 0 else {}

    async def permits(self, address):
        async with self.lock:
            now = time.monotonic()
            cached = self.cache.get(address)
            if cached and cached[0] > now:
                return cached[1]
            try:
                node = (await self.whois(address)).get("Node", {})
                owned = any(ipaddress.ip_interface(raw).ip == ipaddress.ip_address(address)
                            for raw in node.get("Addresses", []))
                allowed = owned and node.get("StableID") in self.allowed_nodes
            except (AttributeError, OSError, TimeoutError, TypeError, ValueError):
                allowed = False
            if len(self.cache) >= 128:
                self.cache.clear()
            self.cache[address] = (now + (10 if allowed else 2), allowed)
            return allowed


class HomeAuthorizationMiddleware:
    """同一层覆盖 HTTP 页面、API、静态挂载和 WebSocket 握手。"""

    def __init__(self, app, policy, *, cloudflare=None, tailnet=None, lan_devices=None):
        self.app = app
        self.policy = policy
        self.cloudflare = cloudflare or (CloudflareIdentity(policy) if policy.cloudflare_host else None)
        self.tailnet = tailnet or TailnetIdentity(policy.tailscale_nodes)
        self.lan = lan_devices or (LanDevices(policy.lan_devices_path) if policy.lan_devices_path else None)

    async def _authorize(self, scope, headers):
        host_list = headers.getlist("host")
        if len(host_list) != 1:
            return None, None
        host = host_list[0].lower()
        address = (scope.get("client") or ("", 0))[0]
        public = self.policy.cloudflare_host
        if public and host in {public, f"{public}:443"}:
            tokens = headers.getlist("cf-access-jwt-assertion")
            expiry = await self.cloudflare.verify(tokens[0]) if len(tokens) == 1 and self.cloudflare else None
            return ("https", expiry) if expiry else (None, None)
        # Uvicorn 可能从代理标记改写 client；私网与本机分支都不得用这种地址授权。
        if any(key in headers for key in _PROXY_HEADERS):
            return None, None
        # 不只看 Host 和来路地址：实际接受请求的本地套接字也必须位于指定入口。
        local_socket = scope.get("server") or ("", 0)
        bound_ip, bound_port = local_socket[:2]
        scheme = "https" if scope.get("scheme") in {"https", "wss"} else "http"
        if (address in {"127.0.0.1", "::1"} and bound_ip in {"127.0.0.1", "::1"}
                and bound_port == 8080 and host in _LOCAL_HOSTS):
            return scheme, None
        peer = _tail_ip(address)
        if peer is not None and self.policy.tailscale_ip:
            local = self.policy.tailscale_ip
            literal = f"[{local}]" if ":" in local else local
            if (bound_ip == local and bound_port == 8080
                    and host in {literal, f"{literal}:8080"} and await self.tailnet.permits(str(peer))):
                return scheme, None
        return None, None

    @staticmethod
    def _expected_origin(headers, scheme):
        host = headers.get("host", "").lower()
        standard_port = ":443" if scheme == "https" else ":80"
        if host.endswith(standard_port):
            host = host[:-len(standard_port)]
        return f"{scheme}://{host}"

    @classmethod
    def _cross_origin(cls, scope, headers, scheme):
        if scope["type"] != "websocket" and scope.get("method") in _SAFE_METHODS:
            return False
        origins = headers.getlist("origin")
        return (headers.get("sec-fetch-site") in {"cross-site", "same-site"}
                or bool(origins and origins != [cls._expected_origin(headers, scheme)]))

    @staticmethod
    async def _deny(kind, scope, receive, send):
        if kind == "websocket":
            await send({"type": "websocket.close", "code": 1008})
        else:
            await JSONResponse(
                {"detail": "请从已授权的小家入口访问"}, status_code=403,
                headers={"Cache-Control": "no-store"},
            )(scope, receive, send)

    async def _lan_socket(self, scope, receive, send, token):
        closed = False

        async def checked_receive():
            message = await receive()
            if not self.lan.authorize(token):
                return {"type": "websocket.disconnect", "code": 1008}
            return message

        async def checked_send(message):
            nonlocal closed
            if closed:
                return
            if message["type"] in {"websocket.accept", "websocket.send"} and not self.lan.authorize(token):
                closed = True
                await send({"type": "websocket.close", "code": 1008})
                return
            closed = message["type"] == "websocket.close"
            await send(message)

        async def watch():
            while not closed and self.lan.authorize(token):
                await asyncio.sleep(1)

        app_task = asyncio.create_task(self.app(scope, checked_receive, checked_send))
        watch_task = asyncio.create_task(watch())
        try:
            done, _ = await asyncio.wait({app_task, watch_task}, return_when=asyncio.FIRST_COMPLETED)
            if app_task in done:
                await app_task
            elif not closed:
                closed = True
                await send({"type": "websocket.close", "code": 1008})
        finally:
            app_task.cancel()
            watch_task.cancel()
            await asyncio.gather(app_task, watch_task, return_exceptions=True)

    async def _lan_request(self, scope, headers, receive, send):
        kind = scope["type"]
        relay = headers.getlist("x-aionshome-lan-proxy")
        valid = (self.lan is not None
                 and len(headers.getlist("host")) == 1
                 and tuple(scope.get("server") or ("", 0)) in {("127.0.0.1", 8080), ("::1", 8080)}
                 and scope.get("scheme") in {"https", "wss"}
                 and len(relay) == 1
                 and hmac.compare_digest(relay[0].encode("latin1"), self.policy.lan_proxy_token.encode("ascii"))
                 and not self._cross_origin(scope, headers, "https"))
        if not valid:
            await self._deny(kind, scope, receive, send)
            return
        path, method = scope.get("path", ""), scope.get("method", "")
        state = scope.setdefault("state", {})
        state.update(home_access_entry="lan", lan_devices=self.lan)
        if kind == "http" and (
            (method == "GET" and path in {"/device-access", "/device-access/style.css"})
            or (method == "POST" and path == "/device-access/pair")
        ):
            await self.app(scope, receive, send)
            return
        token = session_token(headers)
        access = self.lan.authorize(token, refresh=kind == "http")
        if access is None:
            if kind == "http" and method == "GET" and (
                path in {"/", "/chat", "/chatroom"} or headers.get("sec-fetch-dest") == "document"
            ):
                await RedirectResponse("/device-access", status_code=303,
                                       headers={"Cache-Control": "no-store"})(scope, receive, send)
            else:
                await self._deny(kind, scope, receive, send)
            return
        if kind == "websocket":
            await self._lan_socket(scope, receive, send, token)
            return
        # 只有完成设备验证后才允许业务接口使用入口身份，配对页不带此标记。
        state["home_verified_origin"] = self._expected_origin(headers, "https")

        async def renew_cookie(message):
            if message["type"] == "http.response.start" and access.renewed:
                MutableHeaders(scope=message).append("Set-Cookie", session_cookie(token))
            await send(message)

        await self.app(scope, receive, renew_cookie)

    async def __call__(self, scope, receive, send):
        kind = scope["type"]
        if kind not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        if kind == "http" and scope.get("method") == "POST" and scope.get("path") == "/api/voice/elevenlabs-llm/chat/completions":
            from elevenlabs_agent import verify_custom_llm_headers
            if verify_custom_llm_headers(headers):
                await self.app(scope, receive, send)
            else:
                await self._deny(kind, scope, receive, send)
            return
        lan_host = self.policy.lan_host
        if lan_host and headers.get("host", "").lower() in {lan_host, f"{lan_host}:443"}:
            await self._lan_request(scope, headers, receive, send)
            return
        scheme, expiry = await self._authorize(scope, headers)
        if not scheme or self._cross_origin(scope, headers, scheme):
            await self._deny(kind, scope, receive, send)
            return
        if self.lan and headers.get("host", "").lower() in _LOCAL_HOSTS:
            scope.setdefault("state", {}).update(home_access_entry="local", lan_devices=self.lan)
        if kind == "http":
            scope.setdefault("state", {})["home_verified_origin"] = self._expected_origin(headers, scheme)
        if kind != "websocket" or expiry is None:
            await self.app(scope, receive, send)
            return
        # 长连接不能无限期绕过 Access 重新握手；即使凭据设为多天也会周期性重鉴权。
        expiry = min(expiry, time.time() + _CLOUDFLARE_WS_LEASE_SECONDS)
        closed = False

        async def guarded_send(message):
            nonlocal closed
            if message["type"] == "websocket.close":
                closed = True
            if message["type"] in {"websocket.accept", "websocket.send"} and time.time() >= expiry:
                return
            await send(message)

        deadline = asyncio.timeout(max(0, expiry - time.time()))
        try:
            async with deadline:
                await self.app(scope, receive, guarded_send)
        except TimeoutError:
            if not deadline.expired():
                raise
            if not closed:
                await send({"type": "websocket.close", "code": 1008})
