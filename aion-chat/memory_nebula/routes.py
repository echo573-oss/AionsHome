"""记忆星云页面 + 只读 sky.json。

- 页面:      GET /memory-nebula            (构建产物在 memory_nebula/static/)
- 静态资源:  /memory-nebula-assets/*
- 数据:      GET /api/memory-nebula/sky.json   只读，读 D:\\AionsHome\\memory-sky\\data\\sky.json
没有任何写接口；sky.json 由 memory-sky/tools/lumi_sky 的每日任务更新，小家只读。
重新构建：见 memory-sky/tools/lumi_sky/README.md「装进小家」。
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from config import BASE_DIR

router = APIRouter()
STATIC = Path(__file__).with_name("static")
SKY_FILE = BASE_DIR.parent / "memory-sky" / "data" / "sky.json"
NO_CACHE = {"Cache-Control": "no-cache, no-store, must-revalidate"}


@router.get("/memory-nebula")
async def memory_nebula_page():
    index = STATIC / "sky.html"
    if not index.is_file():
        return PlainTextResponse("记忆星云还没有构建（memory_nebula/static 为空）。", status_code=503, headers=NO_CACHE)
    return FileResponse(index, headers=NO_CACHE)


@router.get("/api/memory-nebula/sky.json")
async def memory_nebula_sky():
    if not SKY_FILE.is_file():
        return JSONResponse({"error": "sky.json 还不存在，先运行 memory-sky/tools/lumi_sky/lumi_sky.py"}, status_code=404,
                            headers=NO_CACHE)
    return FileResponse(SKY_FILE, media_type="application/json", headers=NO_CACHE)


class _Assets(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if Path(path).suffix in {".js", ".css"}:
            response.headers["Cache-Control"] = "no-cache"
        return response


def install(app):
    app.include_router(router)
    app.mount("/memory-nebula-assets", _Assets(directory=str(STATIC), check_dir=False), name="memory-nebula-assets")
