"""在独立 localhost 来源加载正式私聊页面；不转发业务 API，不访问聊天数据库。"""
import argparse
import io
import os
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATIC = ROOT / "aion-chat/static"
PACKAGE = "com.aion.chat"
PORT = 18764


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        import mimetypes
        path = self.path.split("?", 1)[0]
        status, kind = 200, "text/html; charset=utf-8"
        if path == "/visual-chat":
            data = (STATIC / "chat.html").read_bytes().replace(
                b"/static/letter.css", b"/fixture/letter.css").replace(b"</body>", b'<script src="/scene.js"></script></body>')
        elif path == "/scene.js":
            data = Path(__file__).with_name("scene.js").read_bytes()
            kind = "text/javascript"
        elif path.startswith(("/static/", "/fixture/")):
            file = (STATIC / path.split("/", 2)[2]).resolve()
            if not file.is_relative_to(STATIC) or not file.is_file():
                return self.send_error(404)
            data, kind = file.read_bytes(), mimetypes.guess_type(file)[0] or "application/octet-stream"
        elif path == "/api/conversations":
            data, kind = b'[{"id":"visual-fixture","title":"Visual","model":"test"}]', "application/json"
        elif path == "/api/conversations/visual-fixture/messages":
            data, kind = Path(__file__).with_name("scene.json").read_bytes(), "application/json"
        elif path.startswith("/api/"):
            data, kind = b"[]", "application/json"
        else:
            return self.send_error(404)
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def main():
    import time
    p = argparse.ArgumentParser()
    p.add_argument("output", type=Path)
    p.add_argument("--against", type=Path)
    p.add_argument("--tap", nargs=2, type=int, metavar=("X","Y"), help="在测试场景点按后截图")
    p.add_argument("--serial")
    p.add_argument("--display-id", help="折叠屏当前使用的物理屏 ID")
    args = p.parse_args()
    adb = str(Path(os.environ["ANDROID_HOME"]) / "platform-tools/adb.exe")
    cmd = [adb] + (["-s", args.serial] if args.serial else [])

    def run(*parts):
        return subprocess.check_output(cmd + list(parts), timeout=60)

    def foreground():
        if re.search(rb"\bshowing=true", run("shell", "dumpsys", "window", "policy")):
            raise SystemExit("请先手动解锁手机；不采集锁屏。")

    foreground()
    if args.output.exists():
        raise SystemExit("请指定新截图路径，避免覆盖基准。")
    with ThreadingHTTPServer(("127.0.0.1", PORT), Fixture) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = f"tcp:{PORT}"
        run("reverse", "--no-rebind", port, port)
        try:
            run("shell", "am", "start", "-S", "-W", "-n", PACKAGE+"/.WebViewActivity",
                "--es", "url", f"http://127.0.0.1:{PORT}/visual-chat?conv=visual-fixture")
            time.sleep(5)
            foreground()
            focus = run("shell", "dumpsys", "window")
            if not re.search(rb"mCurrentFocus=[^\n]*com\.aion\.chat", focus):
                raise SystemExit("小家不在前台，未保存截图。")
            displays = run("shell", "dumpsys", "SurfaceFlinger", "--display-id")
            main_display = re.search(rb"Display (\d+) \(HWC display 0\)", displays)
            display = args.display_id or (main_display[1].decode() if main_display else None)
            target = ["-d", display] if display else []
            if args.tap:
                run("shell","input","tap",*map(str,args.tap))
                time.sleep(0.6)
            data = run("exec-out", "screencap", "-p", *target)
            if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("截图不是 PNG")
            from PIL import Image
            with Image.open(io.BytesIO(data)) as frame:
                if frame.convert("L").getextrema()[1] < 30:
                    raise SystemExit("当前物理屏全黑，请指定亮屏的 --display-id。")
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_bytes(data)
            print(args.output.resolve())
            if args.against:
                from PIL import Image, ImageChops
                with Image.open(args.output) as now, Image.open(args.against) as old:
                    if now.size != old.size:
                        raise SystemExit("屏幕尺寸不一致，不能直接比图。")
                    diff = ImageChops.difference(now.convert("RGB"), old.convert("RGB"))
                    diff.save(args.output.with_suffix(".diff.png"))
                    # 排除动态系统栏；亮度差超过 18 的像素占比达千分之三时需复核。
                    area = diff.crop((0, round(now.height*.05), now.width, round(now.height*.98))).convert("L")
                    ratio = sum(area.histogram()[19:]) / (area.width*area.height)
                    print(f"画面变化占比 {ratio:.3%}，仍须查看原始截图")
                    if ratio > .003:
                        raise SystemExit("视觉回归待复核，不自动更新基准。")
        finally:
            run("shell", "am", "force-stop", PACKAGE)
            run("reverse", "--remove", port)
            server.shutdown()


if __name__ == "__main__":
    main()
