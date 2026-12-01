"""用合成请求、测试证书和临时文件验证入口授权，不连接真实服务。"""

import asyncio
import json
import time
from unittest.mock import AsyncMock, patch

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocketDisconnect
from starlette.datastructures import Headers

import home_authorization
from chat_quota import QuotaMonitor
from home_authorization import AccessPolicy, CloudflareIdentity, HomeAuthorizationMiddleware, TailnetIdentity
from routes import chat_quota

HOST = "home.example.test"
ISSUER = "https://test-team.cloudflareaccess.com"
AUD = "a" * 64
EMAIL = "owner@example.test"
POLICY = AccessPolicy(HOST, "test-team", AUD, EMAIL, "100.64.0.1", frozenset({"phone-node"}))
SENSITIVE = (
    "/chat", "/api/conversations", "/api/chatroom/rooms",
    "/api/sync/events", "/api/phone-camera/status", "/api/phone-screen/upload",
    "/uploads/photo.png", "/cr-uploads/photo.png", "/screenshots/photo.png",
)


@pytest.fixture
def signing():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid="test-key", alg="RS256")
    loader = AsyncMock(return_value={"keys": [jwk]})
    identity = CloudflareIdentity(POLICY, download_keys=loader)

    def sign(**overrides):
        now = int(time.time())
        claims = dict(iss=ISSUER, aud=[AUD], sub="fixture-user", email=EMAIL,
                      iat=now - 5, exp=now + 300)
        claims.update(overrides)
        return jwt.encode(claims, key, algorithm="RS256", headers={"kid": "test-key"})

    return identity, sign, loader


def build_app(tmp_path, identity, tailnet=None):
    app = FastAPI()
    for route in SENSITIVE:
        if not route.endswith(".png"):
            app.add_api_route(route, lambda: {"private": True}, methods=["GET", "POST"])
    (tmp_path / "photo.png").write_bytes(b"synthetic image")
    for prefix in ("/uploads", "/cr-uploads", "/screenshots"):
        app.mount(prefix, StaticFiles(directory=tmp_path))

    connections = []

    @app.websocket("/ws")
    async def ws(ws: WebSocket):
        connections.append(True)
        await ws.accept()
        await ws.send_text("private broadcast")
        await ws.receive_text()

    app.add_middleware(HomeAuthorizationMiddleware, policy=POLICY,
                       cloudflare=identity, tailnet=tailnet)
    return app, connections


def test_unauthorized_requests_stop_before_private_routes_and_ws(tmp_path, signing):
    identity, sign, loader = signing
    app, connections = build_app(tmp_path, identity)
    client = TestClient(app, client=("192.0.2.10", 1000))
    for path in SENSITIVE:
        response = client.get(path, headers={
            "Cookie": "aion_security_device=untrusted-fixture",
            "CF-Connecting-IP": "127.0.0.1", "X-Forwarded-For": "127.0.0.1",
        })
        assert response.status_code == 403
        assert response.headers["cache-control"] == "no-store"
        assert "private" not in response.text
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws"):
            pytest.fail("不能在授权前接入广播")
    assert not connections
    loader.assert_not_awaited()


def test_cloudflare_checks_issuer_audience_owner_and_session(tmp_path, signing):
    identity, sign, _ = signing
    app, connections = build_app(tmp_path, identity)
    client = TestClient(app, base_url=f"https://{HOST}")
    for token in (
        "", sign(iss="https://different.cloudflareaccess.com"), sign(aud=["b" * 64]),
        sign(email="another@example.test"), sign(exp=int(time.time()) - 1),
        jwt.encode({"email": EMAIL}, "synthetic-key-not-trusted-by-rs256",
                   algorithm="HS256", headers={"kid": "test-key"}),
    ):
        assert client.get("/chat", headers={"Cf-Access-Jwt-Assertion": token}).status_code == 403

    headers = {"Cf-Access-Jwt-Assertion": sign()}
    for path in SENSITIVE:
        assert client.get(path, headers=headers).status_code == 200
    assert client.post("/api/conversations", headers={**headers, "Origin": "https://other.example.test"}).status_code == 403
    assert client.post("/api/phone-screen/upload", headers=headers).status_code == 200
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(f"wss://{HOST}/ws", headers={**headers, "Origin": "https://other.example.test"}):
            pytest.fail("跨源窗口不能订阅实时聊天")
    assert not connections
    with client.websocket_connect(f"wss://{HOST}/ws", headers={**headers, "Origin": f"https://{HOST}"}) as ws:
        assert ws.receive_text() == "private broadcast"
        ws.send_text("退出测试")


def test_tailnet_accepts_only_configured_node_and_canonical_host(tmp_path, signing):
    async def whois(address):
        node_id = "phone-node" if address == "100.64.0.3" else "different"
        return {"Node": {"StableID": node_id, "Addresses": [address + "/32"]}}

    tailnet = TailnetIdentity(POLICY.tailscale_nodes, whois=whois)
    app, _ = build_app(tmp_path, signing[0], tailnet)
    phone = TestClient(app, base_url="http://100.64.0.1:8080", client=("100.64.0.3", 12000))
    assert phone.get("/api/conversations").status_code == 200
    assert phone.get("/api/conversations", headers={"Host": "different.example.test"}).status_code == 403
    assert phone.get("/api/conversations", headers={"X-Forwarded-For": "100.64.0.3"}).status_code == 403
    other = TestClient(app, base_url="http://100.64.0.1:8080", client=("100.64.0.4", 12000))
    assert other.get("/api/conversations").status_code == 403


def test_quota_reuses_verified_cloudflare_and_tailnet_access(tmp_path, signing):
    identity, sign, _ = signing
    tailnet = TailnetIdentity(POLICY.tailscale_nodes, whois=AsyncMock(return_value={
        "Node": {"StableID": "phone-node", "Addresses": ["100.64.0.3/32"]},
    }))
    app, _ = build_app(tmp_path, identity, tailnet)
    app.include_router(chat_quota.router)
    query = AsyncMock(return_value=[{"name": "合成额度", "buckets": []}])
    path = "/api/chat-quota"
    refresh = f"{path}/codex/refresh"
    with patch.dict(chat_quota.monitors, {"codex": QuotaMonitor(query)}):
        public = TestClient(app, base_url=f"https://{HOST}")
        assert public.get(path).status_code == 403
        authorized = {"Cf-Access-Jwt-Assertion": sign()}
        assert public.get(path, headers=authorized).status_code == 200
        assert public.post(refresh, headers=authorized).status_code == 403
        assert public.post(refresh, headers={**authorized, "Origin": "https://other.example.test"}).status_code == 403
        query.assert_not_awaited()
        assert public.post(refresh, headers={**authorized, "Origin": f"https://{HOST}"}).status_code == 200

        tail_url = "http://100.64.0.1:8080"
        phone = TestClient(app, base_url=tail_url, client=("100.64.0.3", 12000))
        assert phone.get(path).status_code == 200
        assert phone.post(refresh, headers={"Origin": tail_url}).status_code == 200
        assert query.await_count == 2


def test_direct_localhost_keeps_launch_health_but_proxy_is_not_local(tmp_path, signing):
    app, _ = build_app(tmp_path, signing[0])
    client = TestClient(app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50000))
    assert client.get("/chat").status_code == 200
    assert client.get("/chat", headers={"CF-Ray": "test"}).status_code == 403
    assert client.post("/api/conversations", headers={
        "Origin": "http://other.example.test",
    }).status_code == 403


def test_allowed_peer_and_host_do_not_replace_actual_socket_address():
    peer = AsyncMock(return_value=True)
    tailnet = TailnetIdentity(POLICY.tailscale_nodes, whois=peer)
    gateway = HomeAuthorizationMiddleware(None, POLICY, cloudflare=object(), tailnet=tailnet)
    socket = {"client": ("100.64.0.3", 12000), "server": ("192.0.2.1", 8080), "scheme": "http"}
    assert asyncio.run(gateway._authorize(socket, Headers({"host": "100.64.0.1:8080"}))) == (None, None)
    peer.assert_not_awaited()
    socket["client"] = ("127.0.0.1", 12000)
    assert asyncio.run(gateway._authorize(socket, Headers({"host": "localhost:8080"}))) == (None, None)


def test_expiring_cloudflare_websocket_disconnects(tmp_path, signing):
    identity, sign, _ = signing
    app, _ = build_app(tmp_path, identity)
    client = TestClient(app, base_url=f"https://{HOST}")
    token = sign(exp=int(time.time()) + 3)
    with client.websocket_connect(f"wss://{HOST}/ws", headers={"Cf-Access-Jwt-Assertion": token}) as ws:
        assert ws.receive_text() == "private broadcast"
        with pytest.raises(WebSocketDisconnect) as error:
            ws.receive_text()
        assert error.value.code == 1008


def test_cloudflare_websocket_requires_a_new_handshake_even_with_a_long_token(tmp_path, signing, monkeypatch):
    identity, sign, _ = signing
    monkeypatch.setattr(home_authorization, "_CLOUDFLARE_WS_LEASE_SECONDS", 1)
    app, _ = build_app(tmp_path, identity)
    client = TestClient(app, base_url=f"https://{HOST}")
    with client.websocket_connect(f"wss://{HOST}/ws", headers={"Cf-Access-Jwt-Assertion": sign()}) as ws:
        assert ws.receive_text() == "private broadcast"
        with pytest.raises(WebSocketDisconnect) as error:
            ws.receive_text()
        assert error.value.code == 1008


def test_policy_load_invalid_configuration_does_not_disable_authorization(monkeypatch, tmp_path):
    monkeypatch.delenv("AIONSHOME_ACCESS_POLICY", raising=False)
    assert AccessPolicy.load() is None
    path = tmp_path / "policy.json"
    monkeypatch.setenv("AIONSHOME_ACCESS_POLICY", str(path))
    with pytest.raises(RuntimeError):
        AccessPolicy.load()
    for invalid in ({}, {"cloudflare": {}}, {"tailscale": {"local_ip": "192.0.2.1", "nodes": ["*"]}}):
        path.write_text(json.dumps(invalid), encoding="utf-8")
        with pytest.raises(RuntimeError):
            AccessPolicy.load()
    path.write_text(json.dumps({"cloudflare": {"host": HOST, "team": "test-team", "aud": AUD,
                                               "email": EMAIL}}), encoding="utf-8")
    assert AccessPolicy.load().cloudflare_host == HOST


def test_unavailable_keys_and_wrong_whois_address_fail_closed(signing):
    _, sign, _ = signing
    cloudflare = CloudflareIdentity(POLICY, download_keys=AsyncMock(return_value=[]))
    assert asyncio.run(cloudflare.verify(sign())) is None
    tailnet = TailnetIdentity(POLICY.tailscale_nodes, whois=AsyncMock(return_value={
        "Node": {"StableID": "phone-node", "Addresses": ["100.64.0.4/32"]},
    }))
    assert not asyncio.run(tailnet.permits("100.64.0.3"))
