"""独立于访问告警的局域网设备凭据。"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
import math
import re
import secrets
from threading import RLock
import time

from config import atomic_write_json

COOKIE = "aion_lan_session"
IDLE_SECONDS = 30 * 86400
_CODE_SECONDS = 5 * 60
_RENEW_SECONDS = 15 * 60
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


def _digest(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def session_token(headers):
    values = []
    for line in headers.getlist("cookie"):
        for item in line.split(";"):
            name, sep, value = item.strip().partition("=")
            if sep and name == COOKIE:
                values.append(value)
    return values[0] if len(values) == 1 and _TOKEN.fullmatch(values[0]) else None


def session_cookie(token):
    return f"{COOKIE}={token}; Path=/; Max-Age={IDLE_SECONDS}; HttpOnly; Secure; SameSite=Strict"


@dataclass(frozen=True)
class DeviceAccess:
    renewed: bool = False


class LanDevices:
    def __init__(self, path, clock=time.time):
        self.path = path
        self.clock = clock
        self._lock = RLock()
        self._code = None
        self._seen = {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        if not isinstance(data, dict) or not all(
            re.fullmatch(r"[0-9a-f]{64}", key)
            and isinstance(record, dict)
            and isinstance(record.get("id"), str) and re.fullmatch(r"[0-9a-f]{32}", record["id"])
            and isinstance(record.get("label"), str) and len(record["label"]) <= 40
            and type(record.get("last_used")) in (float, int) and math.isfinite(record["last_used"])
            for key, record in data.items()
        ):
            raise ValueError("局域网设备登记无效")
        self._devices = data

    def issue(self):
        code = secrets.token_hex(6)
        with self._lock:
            self._code = (_digest(code), self.clock() + _CODE_SECONDS, 8)
        return "-".join(code[i:i + 4] for i in range(0, len(code), 4))

    def pair(self, raw_code, label):
        code = raw_code.strip().lower().replace("-", "")
        if not re.fullmatch(r"[0-9a-f]{12}", code):
            return None
        with self._lock:
            if not self._code:
                return None
            digest, expiry, attempts = self._code
            now = self.clock()
            if now >= expiry or attempts == 0:
                self._code = None
                return None
            if not hmac.compare_digest(digest, _digest(code)):
                self._code = (digest, expiry, attempts - 1)
                return None
            remaining = {key: record for key, record in self._devices.items()
                         if self._current(key, record, now)}
            if len(remaining) >= 32:
                return None
            token = secrets.token_urlsafe(32)
            remaining[_digest(token)] = {
                "id": secrets.token_hex(16),
                "label": label.strip()[:40] or "局域网设备",
                "last_used": now,
            }
            atomic_write_json(self.path, remaining)
            self._devices = remaining
            self._code = None
            self._seen = {key: seen for key, seen in self._seen.items() if key in remaining}
            return token

    def _current(self, key, record, now):
        return now - max(record["last_used"], self._seen.get(key, 0)) < IDLE_SECONDS

    def authorize(self, token, *, refresh=False):
        if not token or not _TOKEN.fullmatch(token):
            return None
        key = _digest(token)
        with self._lock:
            record = self._devices.get(key)
            now = self.clock()
            if not record or not self._current(key, record, now):
                return None
            if not refresh:
                return DeviceAccess()
            self._seen[key] = now
            if now - record["last_used"] < _RENEW_SECONDS:
                return DeviceAccess()
            updated = {**self._devices, key: {**record, "last_used": now}}
            try:
                atomic_write_json(self.path, updated)
            except OSError:
                # 写入失败不延长浏览器凭据的期限。
                return DeviceAccess()
            self._devices = updated
            return DeviceAccess(renewed=True)

    def list_devices(self):
        with self._lock:
            now = self.clock()
            return [{**record, "last_used": max(record["last_used"], self._seen.get(key, 0))}
                    for key, record in self._devices.items() if self._current(key, record, now)]

    def revoke(self, device_id):
        with self._lock:
            updated = {key: record for key, record in self._devices.items() if record["id"] != device_id}
            if len(updated) == len(self._devices):
                return False
            atomic_write_json(self.path, updated)
            self._devices = updated
            self._seen = {key: seen for key, seen in self._seen.items() if key in updated}
            return True
