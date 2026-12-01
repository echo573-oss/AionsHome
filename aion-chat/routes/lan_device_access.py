"""局域网设备配对与本机撤销页面。"""
from datetime import datetime
from html import escape
from pathlib import Path
from string import Template

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from lan_devices import session_cookie
from local_http import require_local_request

router = APIRouter(prefix="/device-access")
_TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    # no-referrer 会让浏览器原生表单的 POST 发送 Origin: null，触发我们的跨站防护。
    # same-origin 保留正确的同源 Origin，仍然不向其它站点发送 Referer。
    "Referrer-Policy": "same-origin",
}


def _store(request, entry):
    store = getattr(request.state, "lan_devices", None)
    if store is None or getattr(request.state, "home_access_entry", None) != entry:
        raise HTTPException(403, "请从正确的小家入口访问设备配对")
    return store


def _page(title, body, status=200):
    template = Template((_TEMPLATES / "lan-devices.html").read_text(encoding="utf-8"))
    return HTMLResponse(template.substitute(title=escape(title), body=body), status, headers=_HEADERS)


@router.get("/style.css")
async def style():
    return FileResponse(_TEMPLATES / "lan-devices.css", media_type="text/css",
                        headers={"Cache-Control": "no-store"})


def _pair_page(error=""):
    note = f'<p role="alert">{escape(error)}</p>' if error else ""
    return _page("配对这台设备", f"""{note}
      <p>在运行小家的电脑上打开设备管理，生成配对码，再填到这里。</p>
      <form action="/device-access/pair" method="post">
        <label>配对码 <input name="code" required maxlength="20" autocomplete="off" autocapitalize="none"></label>
        <label>设备名称（选填） <input name="label" maxlength="40" placeholder="例如：我的手机"></label>
        <button>配对并进入小家</button>
      </form>""", 400 if error else 200)


@router.get("")
async def pair_page(request: Request):
    _store(request, "lan")
    return _pair_page()


@router.post("/pair")
async def pair(request: Request, code: str = Form(max_length=20), label: str = Form("", max_length=40)):
    store = _store(request, "lan")
    host = request.headers.get("host", "").lower().removesuffix(":443")
    if request.headers.getlist("origin") != [f"https://{host}"]:
        raise HTTPException(403, "请从配对页面提交")
    try:
        token = store.pair(code, label)
    except OSError:
        raise HTTPException(503, "暂时不能保存设备，请稍后重试") from None
    if not token:
        return _pair_page("配对码无效、已过期或设备数量已满，请在电脑上检查后重试。")
    response = RedirectResponse("/chat", status_code=303, headers=_HEADERS)
    response.headers.append("Set-Cookie", session_cookie(token))
    return response


def _admin_page(store=None, code=""):
    instructions = (
        f"<p>配对码：<strong class='code'>{escape(code)}</strong>。五分钟内用一次。</p>"
        if code else "<p>配对码只用一次，设备配对后不用每次重新输入。</p>"
    )
    records = []
    for device in store.list_devices():
        seen = datetime.fromtimestamp(device["last_used"]).astimezone().strftime("%Y-%m-%d %H:%M")
        records.append(f"""<li><span>{escape(device["label"])}<br><small>最近使用：{seen}</small></span>
          <form action="/device-access/admin/revoke" method="post">
            <input name="device_id" type="hidden" value="{escape(device['id'])}">
            <button class="secondary">撤销</button>
          </form></li>""")
    return _page("局域网设备", f"""{instructions}
      <form action="/device-access/admin/code" method="post"><button>生成配对码</button></form>
      <h2>已配对的设备</h2><ul>{''.join(records) or '<li>还没有已配对的设备。</li>'}</ul>""")


@router.get("/admin", dependencies=[Depends(require_local_request)])
async def admin(request: Request):
    return _admin_page(_store(request, "local"))


@router.post("/admin/code", dependencies=[Depends(require_local_request)])
async def issue(request: Request):
    store = _store(request, "local")
    return _admin_page(store, store.issue())


@router.post("/admin/revoke", dependencies=[Depends(require_local_request)])
async def revoke(request: Request, device_id: str = Form(min_length=32, max_length=32)):
    store = _store(request, "local")
    try:
        if not store.revoke(device_id):
            raise HTTPException(404, "找不到这台设备")
    except OSError:
        raise HTTPException(503, "暂时不能保存撤销结果，请重试") from None
    return RedirectResponse("/device-access/admin", status_code=303, headers=_HEADERS)
