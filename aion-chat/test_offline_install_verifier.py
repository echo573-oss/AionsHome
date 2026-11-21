"""离线安装验证器与依赖清单的行为。

两个坑在这里锁住：
- pip 用系统 locale 编码读 requirements 文件，中文注释会让
  "pip install -r requirements-dev.txt" 在中文 Windows 上直接崩；
- vendor/ 里按 Python 版本分化（numpy、pandas），requirements 不能钉死版本，
  否则 cp310 装不上。
"""
import importlib.util
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "verify-offline-install.py"
REQS = REPO_ROOT / "aion-chat" / "requirements.txt"
DEV_REQS = REPO_ROOT / "aion-chat" / "requirements-dev.txt"
LOCK = REPO_ROOT / "aion-chat" / "requirements.lock.txt"


def load_script():
    spec = importlib.util.spec_from_file_location("verify_offline_install", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


script = load_script()


class RequirementsEncodingTests(unittest.TestCase):
    """requirements 文件必须纯 ASCII：pip 按 locale 编码读它们。"""

    def test_requirements_files_are_ascii(self):
        for path in (REQS, DEV_REQS):
            raw = path.read_bytes()
            try:
                raw.decode("ascii")
            except UnicodeDecodeError as exc:
                self.fail(
                    f"{path.name} 含非 ASCII 字符（位置 {exc.start}）："
                    "pip 在 GBK locale 的 Windows 上会直接崩溃，注释请用英文。"
                )

    def test_lock_file_is_ascii(self):
        raw = LOCK.read_bytes()
        try:
            raw.decode("ascii")
        except UnicodeDecodeError as exc:
            self.fail(f"requirements.lock.txt 含非 ASCII 字符（位置 {exc.start}）")


class ParseRequirementsTests(unittest.TestCase):
    def test_parses_name_and_constraint(self):
        items = script.parse_requirements(REQS)
        names = dict(items)
        self.assertEqual(names.get("fastapi"), "==0.136.1")
        self.assertEqual(names.get("edge-tts"), "==7.3.1")

    def test_skips_comments_and_blank_lines(self):
        items = script.parse_requirements(REQS)
        for name, _ in items:
            self.assertNotIn("#", name)
            self.assertTrue(name.strip())

    def test_handles_extras_and_ranges(self):
        items = script.parse_requirements(REQS)
        names = dict(items)
        self.assertIn("google-auth", names)
        self.assertTrue(names["numpy"].startswith(">="))


class VersionPinningTests(unittest.TestCase):
    def test_packages_with_per_python_builds_are_not_pinned_exactly(self):
        """vendor/ 里按 Python 版本分化的包不能钉死版本，否则老版本装不上。"""
        items = dict(script.parse_requirements(REQS))
        for name in ("numpy",):
            self.assertFalse(
                items[name].startswith("=="),
                f"{name} 在 vendor/ 里按 Python 版本分化，不能钉死版本号",
            )

    def test_lock_file_pins_every_package(self):
        lines = [
            line.strip()
            for line in LOCK.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        ]
        self.assertGreater(len(lines), 50)
        for line in lines:
            self.assertIn("==", line, f"锁文件里的 {line} 没有钉版本")

    def test_lock_file_covers_direct_requirements(self):
        locked = {
            line.split("==")[0].strip().lower().replace("_", "-")
            for line in LOCK.read_text(encoding="utf-8").splitlines()
            if "==" in line
        }
        for name, _ in script.parse_requirements(REQS):
            self.assertIn(
                name.lower().replace("_", "-"), locked,
                f"{name} 没出现在锁文件里",
            )


class ImportNameMapTests(unittest.TestCase):
    def test_all_mapped_modules_are_importable(self):
        for dist, module in script.IMPORT_NAME.items():
            __import__(module)  # 映射错了这里就会炸

    def test_mapped_distributions_exist(self):
        from importlib.metadata import PackageNotFoundError, version
        for dist in script.IMPORT_NAME:
            try:
                version(dist)
            except PackageNotFoundError:
                self.fail(f"{dist} 不在已安装的发行版里，映射可能过期")

    def test_every_requirement_resolves_to_an_importable_module(self):
        """带连字符的包名不能直接当模块名 import，必须在映射表里登记。"""
        for name, _ in script.parse_requirements(REQS):
            module = script.IMPORT_NAME.get(name, name)
            if "-" in module:
                self.fail(f"{name} 的 import 名 '{module}' 含连字符，无法 import")
            try:
                __import__(module)
            except Exception as exc:  # noqa: BLE001
                self.fail(f"{name} -> {module} 导入失败：{type(exc).__name__}: {exc}")


if __name__ == "__main__":
    unittest.main()
