import io
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

import config
import themes as theme_service
from main import app


def _make_sample_public(public_dir: Path) -> None:
    public_dir.mkdir(parents=True, exist_ok=True)
    for slot in theme_service.BACKGROUND_SLOTS + theme_service.AVATAR_SLOTS + theme_service.ICON_SLOTS:
        rel = slot["source_rel"]
        target = public_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.suffix.lower() == ".svg":
            target.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" data-key="{slot["key"]}"></svg>', encoding="utf-8")
        else:
            target.write_bytes(b"\x89PNG\r\n\x1a\n" + slot["key"].encode("utf-8"))


class ThemesTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_root = Path(self._tmp.name)
        self.test_data_dir = self.tmp_root / "data"
        self.test_public_dir = self.tmp_root / "public"
        self.test_data_dir.mkdir(parents=True, exist_ok=True)
        _make_sample_public(self.test_public_dir)

        self._orig_data_dir = config.DATA_DIR
        self._orig_public_dir = config.PUBLIC_DIR
        config.DATA_DIR = self.test_data_dir
        config.PUBLIC_DIR = self.test_public_dir

        self.client = TestClient(app)

    def tearDown(self) -> None:
        config.DATA_DIR = self._orig_data_dir
        config.PUBLIC_DIR = self._orig_public_dir
        self._tmp.cleanup()

    def test_ensure_default_theme_snapshots_public_assets(self) -> None:
        res = self.client.get("/api/themes")
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["active_theme_id"], theme_service.DEFAULT_THEME_ID)
        self.assertEqual(len(data["themes"]), 1)

        default_theme = data["themes"][0]
        self.assertTrue(default_theme["builtin"])
        self.assertTrue(default_theme["is_active"])
        self.assertEqual(default_theme["counts"]["backgrounds"], len(theme_service.BACKGROUND_SLOTS))
        self.assertEqual(default_theme["counts"]["avatars"], len(theme_service.AVATAR_SLOTS))
        self.assertEqual(default_theme["counts"]["icons"], len(theme_service.ICON_SLOTS))

        active = self.client.get("/api/themes/active").json()
        self.assertEqual(active["id"], theme_service.DEFAULT_THEME_ID)
        self.assertTrue(active["backgrounds"]["home_light"].startswith("/api/themes/default-starlight/assets/"))
        self.assertTrue(active["icons"]["diary"].startswith("/api/themes/default-starlight/assets/"))
        self.assertTrue(active["avatars"]["user"].startswith("/api/themes/default-starlight/assets/"))

        # 删除 public 源文件后，封存的默认主题依然能读到自有副本
        shutil.rmtree(self.test_public_dir)
        self.test_public_dir.mkdir(parents=True, exist_ok=True)
        asset_url = active["icons"]["diary"].split("?")[0]
        asset_res = self.client.get(asset_url)
        self.assertEqual(asset_res.status_code, 200)
        self.assertIn(b"diary", asset_res.content)

    def test_create_clone_activate_update_and_delete_theme(self) -> None:
        # 1. 创建空白主题
        create_res = self.client.post("/api/themes", json={
            "name": "水彩手绘 v2",
            "description": "柔和奶油质感",
            "mode": "blank",
        })
        self.assertEqual(create_res.status_code, 200)
        created = create_res.json()["theme"]
        theme_id = created["id"]
        self.assertEqual(created["counts"]["backgrounds"], 0)
        self.assertEqual(created["counts"]["icons"], 0)

        # 未自定义时兜底回到 /public/...
        self.assertEqual(created["slots"]["icons"][0]["fallback_url"], created["slots"]["icons"][0]["url"])

        # 2. 克隆当前主题
        clone_res = self.client.post("/api/themes", json={
            "name": "星璃改版",
            "mode": "clone",
            "source_theme_id": theme_service.DEFAULT_THEME_ID,
        })
        self.assertEqual(clone_res.status_code, 200)
        cloned = clone_res.json()["theme"]
        self.assertEqual(cloned["counts"]["icons"], len(theme_service.ICON_SLOTS))

        # 3. 激活新主题并广播 skin_changed
        with patch("routes.themes.manager.broadcast", new=AsyncMock()) as mock_broadcast:
            act_res = self.client.post(f"/api/themes/{theme_id}/activate")
            self.assertEqual(act_res.status_code, 200)
            self.assertEqual(act_res.json()["active"]["id"], theme_id)
            mock_broadcast.assert_awaited()
            payload = mock_broadcast.call_args.args[0]
            self.assertEqual(payload["type"], "skin_changed")
            self.assertEqual(payload["data"]["id"], theme_id)

        # 4. 激活中的主题和内置主题都不能删除
        self.assertEqual(self.client.delete(f"/api/themes/{theme_id}").status_code, 400)
        self.assertEqual(self.client.delete(f"/api/themes/{theme_service.DEFAULT_THEME_ID}").status_code, 400)

        # 5. 更新名称与备注
        put_res = self.client.put(f"/api/themes/{theme_id}", json={"name": "新名字", "description": "已改名"})
        self.assertEqual(put_res.status_code, 200)
        self.assertEqual(put_res.json()["theme"]["name"], "新名字")

        # 6. 切回默认主题后可以删除自定义主题
        self.client.post(f"/api/themes/{theme_service.DEFAULT_THEME_ID}/activate")
        del_res = self.client.delete(f"/api/themes/{theme_id}")
        self.assertEqual(del_res.status_code, 200)
        self.assertEqual(self.client.get(f"/api/themes/{theme_id}").status_code, 404)

    def test_slot_upload_validation_and_clear(self) -> None:
        theme_id = self.client.post("/api/themes", json={"name": "自定义", "mode": "blank"}).json()["theme"]["id"]

        # 上传合法 PNG 到桌面白天背景
        up_res = self.client.post(
            f"/api/themes/{theme_id}/slots/backgrounds/home_light",
            files={"file": ("bg.png", b"\x89PNG\r\n\x1a\ncustom-bg", "image/png")},
        )
        self.assertEqual(up_res.status_code, 200)
        slot_row = next(s for s in up_res.json()["theme"]["slots"]["backgrounds"] if s["key"] == "home_light")
        self.assertTrue(slot_row["customized"])
        self.assertIn(f"/api/themes/{theme_id}/assets/", slot_row["url"])

        # 拉取静态资源
        asset_res = self.client.get(slot_row["url"].split("?")[0])
        self.assertEqual(asset_res.status_code, 200)
        self.assertEqual(asset_res.content, b"\x89PNG\r\n\x1a\ncustom-bg")

        # 拒绝含脚本的 SVG
        bad_svg = self.client.post(
            f"/api/themes/{theme_id}/slots/icons/chat",
            files={"file": ("chat.svg", b'<svg><script>alert(1)</script></svg>', "image/svg+xml")},
        )
        self.assertEqual(bad_svg.status_code, 400)

        # 拒绝不支持的扩展名
        bad_ext = self.client.post(
            f"/api/themes/{theme_id}/slots/icons/chat",
            files={"file": ("evil.exe", b"MZ", "application/octet-stream")},
        )
        self.assertEqual(bad_ext.status_code, 400)

        # 路径穿越防护
        self.assertEqual(self.client.get(f"/api/themes/{theme_id}/assets/..%5Cmanifest.json").status_code, 400)

        # 清回默认
        clr_res = self.client.delete(f"/api/themes/{theme_id}/slots/backgrounds/home_light")
        self.assertEqual(clr_res.status_code, 200)
        slot_after = next(s for s in clr_res.json()["theme"]["slots"]["backgrounds"] if s["key"] == "home_light")
        self.assertFalse(slot_after["customized"])
        self.assertEqual(slot_after["url"], "/public/BackGround.png")

    def test_batch_upload_and_filename_matching(self) -> None:
        self.assertEqual(theme_service.match_filename_to_slot("BackGroundN.png"), ("backgrounds", "home_dark"))
        self.assertEqual(theme_service.match_filename_to_slot("funIcon_0005_聊天.png"), ("icons", "chat"))
        self.assertEqual(theme_service.match_filename_to_slot("日记本.png"), ("icons", "diary"))
        self.assertEqual(theme_service.match_filename_to_slot("lounge-board.svg"), ("icons", "lounge-board"))
        self.assertEqual(theme_service.match_filename_to_slot("codexicon.png"), ("avatars", "connor"))
        self.assertIsNone(theme_service.match_filename_to_slot("totally_unknown_file.png"))

        theme_id = self.client.post("/api/themes", json={"name": "批量测试", "mode": "blank"}).json()["theme"]["id"]
        res = self.client.post(
            f"/api/themes/{theme_id}/batch-upload",
            files=[
                ("files", ("BackGround.png", b"\x89PNG\r\n\x1a\nhl", "image/png")),
                ("files", ("funIcon_0006_日记本.png", b"\x89PNG\r\n\x1a\ndiary", "image/png")),
                ("files", ("random_unrecognized.png", b"\x89PNG\r\n\x1a\nxx", "image/png")),
            ],
        )
        self.assertEqual(res.status_code, 200)
        payload = res.json()
        self.assertEqual(len(payload["matched"]), 2)
        self.assertEqual(len(payload["unmatched"]), 1)
        self.assertEqual(payload["unmatched"][0]["filename"], "random_unrecognized.png")

    def test_export_and_import_zip_roundtrip_and_raw_zip(self) -> None:
        # 从默认主题导出 ZIP 再导入，完整保留全部 6+4+35 槽位
        exp_res = self.client.get(f"/api/themes/{theme_service.DEFAULT_THEME_ID}/export")
        self.assertEqual(exp_res.status_code, 200)
        self.assertEqual(exp_res.headers["content-type"], "application/zip")

        imp_res = self.client.post(
            "/api/themes/import",
            data={"name": "导入还原主题"},
            files={"file": ("backup.zip", exp_res.content, "application/zip")},
        )
        self.assertEqual(imp_res.status_code, 200)
        imported = imp_res.json()["theme"]
        self.assertEqual(imported["name"], "导入还原主题")
        self.assertFalse(imported["builtin"])
        self.assertEqual(imported["counts"]["backgrounds"], len(theme_service.BACKGROUND_SLOTS))
        self.assertEqual(imported["counts"]["icons"], len(theme_service.ICON_SLOTS))

        # 无 manifest.json 的纯图片 ZIP（含 zip-slip 路径）也能安全自动匹配
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("art-pack/chat.svg", '<svg xmlns="http://www.w3.org/2000/svg"></svg>')
            zf.writestr("art-pack/AIIcon.png", b"\x89PNG\r\n\x1a\nai")
            zf.writestr("../../escape.png", b"\x89PNG\r\n\x1a\nevil")

        raw_res = self.client.post(
            "/api/themes/import",
            data={"name": "纯图片包"},
            files={"file": ("raw-art.zip", buf.getvalue(), "application/zip")},
        )
        self.assertEqual(raw_res.status_code, 200)
        raw_body = raw_res.json()
        self.assertEqual(raw_body["matched_count"], 2)
        self.assertEqual(raw_body["theme"]["counts"]["icons"], 1)
        self.assertEqual(raw_body["theme"]["counts"]["avatars"], 1)

    def test_themes_page_route(self) -> None:
        res = self.client.get("/themes")
        self.assertEqual(res.status_code, 200)
        self.assertIn("主题与皮肤工坊", res.text)


if __name__ == "__main__":
    unittest.main()
