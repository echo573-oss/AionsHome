"""聊天与记忆星云共用的 Vertex 模型和认证，不初始化小家数据目录。"""

import os
import re
import time
from functools import lru_cache
from pathlib import Path
from threading import Lock

VERTEX_MODELS = (("Vertex · 4 Argon", "gemini-4-argon"),)
VERTEX_CREDENTIALS_PATH = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "AionsHome" / "credentials" / "vertex.json"
VERTEX_US_HOST = "aiplatform.us.rep.googleapis.com"
VERTEX_US_AUTH_DIR = VERTEX_CREDENTIALS_PATH.parent / "vertex-us"
VERTEX_US_PROJECT_PATH = VERTEX_US_AUTH_DIR / "project"
VERTEX_US_ADC_PATH = VERTEX_US_AUTH_DIR / "application_default_credentials.json"
_refresh_lock = Lock()
_VERTEX_REFRESH_RETRY_DELAY = 0.6


def _refresh_credentials_with_retry(credentials) -> None:
    """整点 token 轮换撞车或瞬时网络抖动时，短退避后重试一次。"""
    from google.auth.exceptions import RefreshError, TransportError
    from google.auth.transport.requests import Request

    if credentials.valid:
        return
    try:
        credentials.refresh(Request())
    except (TransportError, RefreshError, OSError):
        time.sleep(_VERTEX_REFRESH_RETRY_DELAY)
        credentials.refresh(Request())


def vertex_us_project(model):
    """仅为 Argon 读取本机的 US 开关；移除项目文件即可恢复旧线路。"""
    if model != "gemini-4-argon":
        return None
    try:
        return VERTEX_US_PROJECT_PATH.read_text(encoding="ascii").strip() or None
    except FileNotFoundError:
        return None


@lru_cache(maxsize=1)
def load_vertex_us_credentials(path, project):
    from google.auth import load_credentials_from_file

    credentials, _ = load_credentials_from_file(
        str(path), scopes=["https://www.googleapis.com/auth/cloud-platform"],
        quota_project_id=project,
    )
    return credentials


@lru_cache(maxsize=1)
def load_vertex_credentials(path):
    from google.oauth2.service_account import Credentials

    return Credentials.from_service_account_file(str(path), scopes=["https://www.googleapis.com/auth/cloud-platform"])


def vertex_endpoint(model, api_key, load_credentials, *, stream=False, us_project=None):
    base = "https://aiplatform.googleapis.com/v1"
    method = "streamGenerateContent?alt=sse" if stream else "generateContent"
    if model != "gemini-4-argon":
        us_project = None
    if us_project:
        if not re.fullmatch(r"(?:[a-z][a-z0-9-]{4,28}[a-z0-9]|[0-9]+)", us_project):
            raise ValueError("Invalid Vertex project")

        with _refresh_lock:
            credentials = load_vertex_us_credentials(VERTEX_US_ADC_PATH, us_project)
            _refresh_credentials_with_retry(credentials)
            headers = {"Authorization": f"Bearer {credentials.token}", "x-goog-user-project": us_project}
        prefix = f"https://{VERTEX_US_HOST}/v1/projects/{us_project}/locations/us"
    elif api_key:
        prefix = base
        headers = {"x-goog-api-key": api_key}
    else:
        with _refresh_lock:
            credentials = load_credentials()
            _refresh_credentials_with_retry(credentials)
            headers = {"Authorization": f"Bearer {credentials.token}"}
        prefix = f"{base}/projects/{credentials.project_id}/locations/global"
    return f"{prefix}/publishers/google/models/{model}:{method}", headers
