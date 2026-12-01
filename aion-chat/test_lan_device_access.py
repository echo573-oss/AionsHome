import json
import re
import time
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocketDisconnect

from chat_quota import QuotaMonitor
from home_authorization import AccessPolicy, HomeAuthorizationMiddleware
from lan_devices import COOKIE, IDLE_SECONDS, LanDevices
from routes import chat_quota
from routes.lan_device_access import router

LAN = "https://lan.example.test"
LOCALHOST = "http://localhost:8080"
PROOF = "fixture-" + "x" * 43
RELAY = {"X-AionsHome-LAN-Proxy": PROOF}
LOCAL = {"Origin": LOCALHOST}
PAIR = {**RELAY, "Origin": LAN}


@pytest.fixture
def lan(tmp_path):
    now = [time.time()]
    store = LanDevices(tmp_path / "devices.json", clock=lambda: now[0])
    app = FastAPI()
    app.include_router(router)
    app.include_router(chat_quota.router)
    for path in ("/chat", "/api/conversations", "/api/sync/events", "/api/phone-screen/upload"):
        app.add_api_route(path, lambda: {"private": True}, methods=["GET", "POST"])
    (tmp_path / "test.png").write_bytes(b"fixture")
    for prefix in ("/screenshots", "/uploads"):
        app.mount(prefix, StaticFiles(directory=tmp_path))

    @app.websocket("/ws")
    async def ws(ws: WebSocket):
        await ws.accept()
        await ws.send_text("合成实时内容")
        await ws.receive_text()

    app.add_middleware(
        HomeAuthorizationMiddleware,
        policy=AccessPolicy(lan_host="lan.example.test", lan_proxy_token=PROOF),
        lan_devices=store,
    )

    async def listener(scope, receive, send):
        # 显式模拟可信代理的套接字；Host 字段并不能代替这个值。
        scope["server"] = ("127.0.0.1", 8080)
        await app(scope, receive, send)

    with TestClient(listener, base_url=LAN, client=("192.0.2.10", 1000)) as phone:
        with TestClient(listener, base_url=LOCALHOST, client=("127.0.0.1", 1001)) as pc:
            yield phone, pc, store, now


def _code(pc):
    response = pc.post("/device-access/admin/code", headers=LOCAL)
    assert response.status_code == 200
    return re.search(r"[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}", response.text).group()


def _pair(phone, pc, label="测试手机"):
    response = phone.post("/device-access/pair", headers=PAIR, data={"code": _code(pc), "label": label},
                          follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/chat"
    assert all(part in response.headers["set-cookie"] for part in ("Secure", "HttpOnly", "SameSite=Strict"))
    return phone.cookies[COOKIE]


def test_browser_pairing_is_https_only_and_protects_all_data_paths(lan):
    phone, pc, store, _ = lan
    assert phone.get("/chat").status_code == 403
    assert phone.get("http://lan.example.test/chat", headers=RELAY).status_code == 403
    assert phone.get("/chat", headers=RELAY, follow_redirects=False).headers["location"] == "/device-access"
    assert phone.get("/device-access", headers=RELAY).status_code == 200
    paths = ("/api/conversations", "/api/sync/events", "/api/phone-screen/upload",
             "/screenshots/test.png", "/uploads/test.png")
    for path in paths:
        assert phone.get(path, headers=RELAY).status_code == 403
    token = _pair(phone, pc, "<img>")
    assert token not in store.path.read_text(encoding="utf-8")
    assert "&lt;img&gt;" in pc.get("/device-access/admin").text
    for path in paths:
        assert phone.get(path, headers=RELAY).status_code == 200
    assert phone.get("/device-access/admin", headers=RELAY).status_code == 403
    assert phone.post("/device-access/admin/code", headers=PAIR).status_code == 403


def test_single_use_code_can_expire_and_cannot_be_submitted_cross_origin(lan):
    phone, pc, store, now = lan
    assert pc.get("/device-access/admin").headers["referrer-policy"] == "same-origin"
    assert phone.get("/device-access", headers=RELAY).headers["referrer-policy"] == "same-origin"
    assert pc.post("/device-access/admin/code", headers={"Origin": "null"}).status_code == 403
    code = _code(pc)
    body = {"code": code}
    assert phone.post("/device-access/pair", headers={**RELAY, "Origin": "null"}, data=body).status_code == 403
    assert phone.post("/device-access/pair", headers=RELAY, data=body).status_code == 403
    assert phone.post("/device-access/pair", headers={**RELAY, "Origin": "https://different.example.test"},
                      data=body).status_code == 403
    assert pc.post("/device-access/admin/code").status_code == 403
    now[0] += 301
    assert phone.post("/device-access/pair", headers=PAIR, data=body).status_code == 400
    body = {"code": _code(pc)}
    assert phone.post("/device-access/pair", headers=PAIR, data=body, follow_redirects=False).status_code == 303
    assert phone.post("/device-access/pair", headers=PAIR, data=body).status_code == 400
    assert len(store.list_devices()) == 1


def test_paired_phone_can_show_and_refresh_quota_without_another_login(lan):
    phone, pc, store, _ = lan
    path = "/api/chat-quota"
    refresh = f"{path}/kiro/refresh"
    query = AsyncMock(return_value=[{"name": "合成额度", "buckets": []}])
    with patch.dict(chat_quota.monitors, {"kiro": QuotaMonitor(query)}):
        assert phone.get(path, headers=RELAY).status_code == 403
        assert phone.post(refresh, headers=PAIR).status_code == 403
        _pair(phone, pc)
        assert phone.get(path, headers=RELAY).status_code == 200
        assert phone.post(refresh, headers=RELAY).status_code == 403
        query.assert_not_awaited()
        updated = phone.post(refresh, headers=PAIR)
        assert updated.status_code == 200
        assert phone.get(path, headers=RELAY).json()["kiro"] == updated.json()
        assert pc.post("/device-access/admin/revoke", headers=LOCAL,
                       data={"device_id": store.list_devices()[0]["id"]}, follow_redirects=False).status_code == 303
        assert phone.get(path, headers=RELAY).status_code == 403
        assert phone.post(refresh, headers=PAIR).status_code == 403
        query.assert_awaited_once()


def test_active_device_slides_and_survives_restart_then_expires(lan):
    phone, pc, store, now = lan
    token = _pair(phone, pc)
    now[0] += 28 * 86400
    renewed = phone.get("/api/conversations", headers=RELAY)
    assert renewed.status_code == 200
    assert f"Max-Age={IDLE_SECONDS}" in renewed.headers["set-cookie"]
    restarted = LanDevices(store.path, clock=store.clock)
    now[0] += 28 * 86400
    assert restarted.authorize(token)
    now[0] += 3 * 86400
    assert restarted.authorize(token) is None


def test_revoke_closes_existing_socket_and_blocks_later_requests(lan):
    phone, pc, store, _ = lan
    with pytest.raises(WebSocketDisconnect):
        with phone.websocket_connect("wss://lan.example.test/ws", headers=RELAY):
            pytest.fail("未配对的客户端不能订阅")
    token = _pair(phone, pc)
    with phone.websocket_connect("wss://lan.example.test/ws",
                                 headers={**PAIR, "Cookie": f"{COOKIE}={token}"}) as ws:
        assert ws.receive_text() == "合成实时内容"
        assert pc.post("/device-access/admin/revoke", headers=LOCAL,
                       data={"device_id": store.list_devices()[0]["id"]},
                       follow_redirects=False).status_code == 303
        with pytest.raises(WebSocketDisconnect) as failure:
            ws.receive_text()
        assert failure.value.code == 1008
    assert phone.get("/api/conversations", headers=RELAY).status_code == 403


def test_duplicate_cookie_and_wrong_socket_fail_closed(lan):
    phone, pc, store, _ = lan
    token = _pair(phone, pc)
    assert phone.get("/api/conversations", headers={
        **RELAY, "Cookie": f"{COOKIE}={token}; {COOKIE}={token}",
    }).status_code == 403
    assert phone.get("/api/conversations", headers={**RELAY, "X-AionsHome-LAN-Proxy": "bad"}).status_code == 403

    async def should_not_reach(*args):
        pytest.fail("非回环套接字不能使用 LAN 代理凭据")

    gateway = HomeAuthorizationMiddleware(
        should_not_reach, AccessPolicy(lan_host="lan.example.test", lan_proxy_token=PROOF),
        lan_devices=store,
    )
    direct = TestClient(gateway, base_url=LAN)
    assert direct.get("/api/conversations", headers={
        **RELAY, "Cookie": f"{COOKIE}={token}",
    }).status_code == 403


def test_lan_policy_requires_distinct_host_and_proxy_proof(monkeypatch, tmp_path):
    file = tmp_path / "access.json"
    monkeypatch.setenv("AIONSHOME_ACCESS_POLICY", str(file))
    file.write_text(json.dumps({"lan": {"host": "lan.example.test", "proxy_token": "short"}}))
    with pytest.raises(RuntimeError):
        AccessPolicy.load()
    file.write_text(json.dumps({"lan": {"host": "lan.example.test", "proxy_token": PROOF}}))
    policy = AccessPolicy.load()
    assert policy.lan_devices_path == tmp_path / "lan-devices.json"
    assert PROOF not in repr(policy)
