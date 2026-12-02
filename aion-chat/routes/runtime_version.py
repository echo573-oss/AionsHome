"""本机只读发布核对：启动提交、当前主库版本与当前静态清单。"""
import asyncio
import re
import sqlite3
import subprocess
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

import database
from asset_manifest import get_client_asset_manifest
from config import BASE_DIR
from db_connection import connect_db
from local_http import require_local_request

router = APIRouter(dependencies=[Depends(require_local_request)])


def capture_running_code(repo_root: Path = BASE_DIR.parent) -> tuple[str | None, bool | None]:
    """在启动时记录 HEAD；不将之后切换的 HEAD 当成运行中的代码。"""
    if not (repo_root / ".git").exists():
        return None, None

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "--no-optional-locks", *args], cwd=repo_root, check=True,
            capture_output=True, encoding="utf-8", errors="replace", timeout=5,
        ).stdout

    try:
        commit = git("rev-parse", "--verify", "HEAD^{commit}").strip()
        if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit):
            return None, None
        dirty = bool(git("status", "--porcelain", "--untracked-files=no"))
        if git("rev-parse", "--verify", "HEAD^{commit}").strip() != commit:
            return None, None
        return commit, dirty
    except (OSError, subprocess.SubprocessError):
        return None, None


@router.get("/api/runtime-version")
async def runtime_version(request: Request):
    commit, dirty = getattr(request.app.state, "running_code", (None, None))
    schema = None
    static = None
    try:
        db_uri = Path(database.DB_PATH).resolve().as_uri() + "?mode=ro"
        async with connect_db(db_uri, uri=True) as db:
            schema = await database.read_schema_version(db)
    except (sqlite3.Error, OSError, RuntimeError):
        pass  # 不把缺库或读取出错误报成版本 0。
    try:
        static = (await asyncio.to_thread(get_client_asset_manifest))["version"]
    except OSError:
        pass
    available = commit is not None and schema is not None and static is not None
    return JSONResponse(
        {
            "git_commit": commit,
            "git_tracked_changes_at_start": dirty,
            "db_schema_version": schema,
            "db_schema_expected": database.SCHEMA_VERSION,
            "static_version": static,
        },
        status_code=200 if available else 503,
        headers={"Cache-Control": "no-store"},
    )
