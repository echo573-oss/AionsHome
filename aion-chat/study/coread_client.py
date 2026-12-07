"""Minimal server-side client for the NAS coread (owner session + AI MCP).

* Owner calls (``/v1/...``) use the password login -> session cookie + CSRF.
  They act as 知 (author_role ``human``).
* AI replies go through ``/mcp`` with an OAuth bearer so coread records them
  as ``ai``. The OAuth client is registered once; its refresh token is kept in
  ``data/study_coread_oauth.json`` (untracked).

No cookie, token or password is ever logged or returned to callers.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import config as study_config

TIMEOUT = 15.0
CALLBACK = "http://127.0.0.1:45821/callback"
CLIENT_NAME = "AionsHome 书房"
SCOPES = "reading:read reading:write"


class CoreadError(RuntimeError):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D401 - keep 302 visible
        return None


_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _request(url: str, method: str = "GET", *, body: Any = None, form: dict | None = None,
             headers: dict | None = None, timeout: float = TIMEOUT) -> tuple[int, dict, bytes]:
    h = {"Accept": "application/json", "User-Agent": "AionsHome/study"}
    h.update(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        h["Content-Type"] = "application/json"
    elif form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        h["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with _opener.open(req, timeout=timeout) as resp:
            return int(resp.status), {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), {k.lower(): v for k, v in (exc.headers or {}).items()}, exc.read() or b""
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise CoreadError(f"共读室连不上：{type(exc).__name__}") from None


def _json(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8") or "null")
    except (ValueError, UnicodeDecodeError):
        return None


def _base() -> tuple[str, str]:
    """Return (base_url_without_slash, public_url_without_slash)."""
    from coread_door.probe import load_urls, resolve_door

    lan, public = load_urls()
    door = resolve_door()
    base = (door.get("url") or public or lan or "").rstrip("/")
    if not base:
        raise CoreadError("还没配置共读室地址")
    return base, (public or base).rstrip("/")


class CoreadClient:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._base = ""
        self._cookie = ""
        self._csrf = ""
        self._access: dict[str, tuple[str, float]] = {}

    # ── owner session ───────────────────────────────────────────────
    def _login(self) -> None:
        password = study_config.read_password()
        if not password:
            raise CoreadError("书房还没配置共读室凭证（data/study.json 的 password_file）")
        base, _ = _base()
        status, headers, _ = _request(base + "/auth/login", "POST", body={"password": password},
                                      headers={"Origin": base})
        password = ""
        if status != 200:
            raise CoreadError("共读室登录失败", status)
        cookie = (headers.get("set-cookie") or "").split(";")[0]
        status, _, raw = _request(base + "/auth/session", headers={"Cookie": cookie})
        info = _json(raw) or {}
        if status != 200 or not info.get("authenticated") or not info.get("csrf"):
            raise CoreadError("共读室会话无效", status)
        self._base, self._cookie, self._csrf = base, cookie, info["csrf"]

    def owner(self, path: str, method: str = "GET", body: Any = None, *, asset: bool = False) -> Any:
        with self._lock:
            for attempt in range(2):
                if not self._cookie:
                    self._login()
                headers = {"Cookie": self._cookie}
                if method not in ("GET", "HEAD"):
                    headers.update({"Origin": self._base, "X-CSRF-Token": self._csrf})
                status, response_headers, raw = _request(self._base + path, method, body=body, headers=headers)
                if status in (401, 403) and attempt == 0:
                    self._cookie = ""
                    continue
                if asset and status == 200:
                    return response_headers.get("content-type", ""), raw
                data = _json(raw)
                if status >= 400:
                    msg = (data or {}).get("error") if isinstance(data, dict) else ""
                    raise CoreadError(f"共读室返回 {status}{'：' + msg if msg else ''}", status)
                return data
        raise CoreadError("共读室会话无效")

    def logout(self) -> None:
        with self._lock:
            if self._cookie:
                try:
                    _request(self._base + "/auth/logout", "POST", body={},
                             headers={"Cookie": self._cookie, "Origin": self._base, "X-CSRF-Token": self._csrf})
                except CoreadError:
                    pass
            self._cookie = self._csrf = ""

    def base_url(self) -> str:
        return _base()[0]

    # ── AI identity via OAuth + MCP ─────────────────────────────────
    def _oauth_path(self, reader: str):
        return study_config.data_dir() / f"study_coread_oauth.{reader}.json"

    def _oauth_load(self, reader: str) -> dict:
        try:
            return json.loads(self._oauth_path(reader).read_text(encoding="utf-8")) or {}
        except (OSError, ValueError):
            return {}

    def _oauth_save(self, reader: str, state: dict) -> None:
        path = self._oauth_path(reader)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(path)

    def _token_response(self, reader: str, status: int, raw: bytes, state: dict) -> bool:
        data = _json(raw) or {}
        if status != 200 or not data.get("access_token"):
            return False
        self._access[reader] = data["access_token"], time.time() + float(data.get("expires_in") or 3600) - 60
        if data.get("refresh_token"):
            state["refresh_token"] = data["refresh_token"]
        self._oauth_save(reader, state)
        return True

    def _authorize(self, reader: str, state: dict) -> None:
        """Owner-approved authorization-code flow with PKCE, no browser needed."""
        base, public = _base()
        resource = public + "/mcp"
        if not state.get("client_id"):
            status, _, raw = _request(base + "/register", "POST", headers={"Origin": base}, body={
                "client_name": f"{CLIENT_NAME} · {study_config.names()[reader]}", "redirect_uris": [CALLBACK],
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]})
            reg = _json(raw) or {}
            if status != 201 or not reg.get("client_id"):
                raise CoreadError("书房的 AI 身份注册失败", status)
            state = {"client_id": reg["client_id"]}
            self._oauth_save(reader, state)
        if not self._cookie:
            self._login()
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        nonce = secrets.token_urlsafe(12)
        query = urllib.parse.urlencode({
            "client_id": state["client_id"], "redirect_uri": CALLBACK, "response_type": "code",
            "scope": SCOPES, "resource": resource, "state": nonce,
            "code_challenge": challenge, "code_challenge_method": "S256"})
        status, headers, _ = _request(self._base + "/authorize?" + query, headers={"Cookie": self._cookie})
        consent = headers.get("location") or ""
        if status != 302 or "request=" not in consent:
            raise CoreadError("书房的 AI 身份授权失败", status)
        request_id = urllib.parse.parse_qs(urllib.parse.urlsplit(consent).query).get("request", [""])[0]
        status, headers, _ = _request(self._base + "/auth/approve", "POST", form={
            "request": request_id, "csrf": self._csrf, "decision": "allow", "reader": reader},
            headers={"Cookie": self._cookie, "Origin": self._base})
        callback = urllib.parse.urlsplit(headers.get("location") or "")
        params = urllib.parse.parse_qs(callback.query)
        if status != 302 or params.get("state", [""])[0] != nonce or not params.get("code"):
            raise CoreadError("书房的 AI 身份授权未通过", status)
        status, _, raw = _request(base + "/token", "POST", form={
            "grant_type": "authorization_code", "client_id": state["client_id"], "code": params["code"][0],
            "code_verifier": verifier, "redirect_uri": CALLBACK, "resource": resource})
        if not self._token_response(reader, status, raw, state):
            raise CoreadError("书房的 AI 身份换取令牌失败", status)

    def _bearer(self, reader: str) -> str:
        cached = self._access.get(reader)
        if cached and time.time() < cached[1]:
            return cached[0]
        state = self._oauth_load(reader)
        if state.get("client_id") and state.get("refresh_token"):
            base, public = _base()
            status, _, raw = _request(base + "/token", "POST", form={
                "grant_type": "refresh_token", "client_id": state["client_id"],
                "refresh_token": state["refresh_token"], "resource": public + "/mcp"})
            if self._token_response(reader, status, raw, state):
                return self._access[reader][0]
            state.pop("refresh_token", None)
        self._authorize(reader, state)
        return self._access[reader][0]

    def ai_tool(self, name: str, arguments: dict, *, reader: str) -> Any:
        """用受邀人物自己的会话访问 COREAD，不回退到知或过去的通用 AI 会话。"""
        if reader not in study_config.AI_SPEAKERS:
            raise CoreadError("书房缺少有效的阅读身份", 403)
        with self._lock:
            for attempt in range(2):
                token = self._bearer(reader)
                base, _ = _base()
                payload = {"jsonrpc": "2.0", "id": int(time.time() * 1000) % 10_000_000,
                           "method": "tools/call", "params": {"name": name, "arguments": arguments}}
                status, _, raw = _request(base + "/mcp", "POST", body=payload, headers={
                    "Authorization": "Bearer " + token,
                    "Accept": "application/json, text/event-stream"}, timeout=30)
                if status == 401 and attempt == 0:
                    self._access.pop(reader, None)
                    continue
                data = _json(raw)
                if data is None and b"data:" in raw:
                    for line in raw.decode("utf-8", "replace").splitlines():
                        if line.startswith("data:"):
                            data = _json(line[5:].strip().encode())
                if status >= 400 or not isinstance(data, dict):
                    raise CoreadError(f"共读室 MCP 返回 {status}", status)
                if data.get("error"):
                    raise CoreadError("共读室 MCP 调用失败")
                result = data.get("result") or {}
                text = ((result.get("content") or [{}])[0] or {}).get("text") or ""
                if result.get("isError"):
                    raise CoreadError("共读室拒绝了 AI 批注：" + text[:120])
                return _json(text.encode("utf-8")) if text else None
        raise CoreadError("共读室 MCP 授权失败")


_client: CoreadClient | None = None


def client() -> CoreadClient:
    global _client
    if _client is None:
        _client = CoreadClient()
    return _client
