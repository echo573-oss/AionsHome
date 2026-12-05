"""聊天与记忆星云共用的 Vertex 模型和认证，不初始化小家数据目录。"""

import os
from functools import lru_cache
from pathlib import Path
from threading import Lock

VERTEX_MODELS = (("Vertex · 4 Argon", "gemini-4-argon"),)
VERTEX_CREDENTIALS_PATH = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "AionsHome" / "credentials" / "vertex.json"
_refresh_lock = Lock()


@lru_cache(maxsize=1)
def load_vertex_credentials(path):
    from google.oauth2.service_account import Credentials

    return Credentials.from_service_account_file(str(path), scopes=["https://www.googleapis.com/auth/cloud-platform"])


def vertex_endpoint(model, api_key, load_credentials, *, stream=False):
    base = "https://aiplatform.googleapis.com/v1"
    method = "streamGenerateContent?alt=sse" if stream else "generateContent"
    if api_key:
        prefix = base
        headers = {"x-goog-api-key": api_key}
    else:
        from google.auth.transport.requests import Request

        with _refresh_lock:
            credentials = load_credentials()
            if not credentials.valid:
                credentials.refresh(Request())
            headers = {"Authorization": f"Bearer {credentials.token}"}
        prefix = f"{base}/projects/{credentials.project_id}/locations/global"
    return f"{prefix}/publishers/google/models/{model}:{method}", headers
