"""离线安装后的完整性检查。

安装脚本以前只抽查 10 个包，装不上也照样打印"安装完成"、退出码还是 0，
调用方根本发现不了失败。这里按 requirements.txt 逐个检查直接依赖，
缺任何一个都以非 0 退出码结束。

用法：
    python scripts/verify-offline-install.py [requirements.txt]
退出码：0 = 全部就绪；1 = 有依赖缺失或版本不符。
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# 包名 -> 实际 import 名。多数同名，两个例外单独映射。
IMPORT_NAME = {
    "edge-tts": "edge_tts",
    "opencv-python": "cv2",
    "Pillow": "PIL",
    "python-docx": "docx",
    "webrtcvad-wheels": "webrtcvad",
    "python-multipart": "multipart",
    "beautifulsoup4": "bs4",
    "chinese-calendar": "chinese_calendar",
    "google-auth": "google.auth",
    "pywin32": "win32api",
}


def parse_requirements(path: Path) -> list[tuple[str, str]]:
    """返回 [(包名, 版本约束)]。只解析形如 name==1.2 / name>=1.0,<2 的行。"""
    items: list[tuple[str, str]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        name = line
        constraint = ""
        for sep in ("==", ">=", "<=", "~=", "!=", ">", "<"):
            if sep in line:
                name, constraint = line.split(sep, 1)
                constraint = sep + constraint
                break
        name = name.split("[", 1)[0].strip()
        if name:
            items.append((name, constraint.strip()))
    return items


def check() -> int:
    req_path = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO_ROOT / "aion-chat" / "requirements.txt"
    if not req_path.is_file():
        print(f"[!] 找不到依赖清单：{req_path}")
        return 1

    from importlib.metadata import PackageNotFoundError, version

    requirements = parse_requirements(req_path)
    missing: list[str] = []
    mismatched: list[str] = []
    ok_count = 0

    print(f"检查 {len(requirements)} 个直接依赖（来自 {req_path.name}）...")
    for name, constraint in requirements:
        module_name = IMPORT_NAME.get(name, name)
        try:
            importlib.import_module(module_name)
        except Exception as exc:  # noqa: BLE001
            missing.append(f"{name}（import {module_name} 失败：{type(exc).__name__}）")
            continue
        try:
            installed = version(name)
        except PackageNotFoundError:
            installed = None
        if constraint.startswith("==") and installed and installed != constraint[2:]:
            mismatched.append(f"{name}: 需要 {constraint[2:]}，实际 {installed}")
            continue
        ok_count += 1

    if ok_count:
        print(f"  [OK] {ok_count} 个依赖就绪")
    for item in missing:
        print(f"  [!] 缺失：{item}")
    for item in mismatched:
        print(f"  [!] 版本不符：{item}")

    if missing or mismatched:
        print(f"\n离线安装不完整：{len(missing)} 个缺失，{len(mismatched)} 个版本不符。")
        return 1
    print("依赖检查通过。")
    return 0


def list_packages() -> int:
    """打印 requirements.txt 里的包名，一行一个（供安装脚本的兜底循环使用）。"""
    req_path = Path(sys.argv[2]) if len(sys.argv) > 2 else REPO_ROOT / "aion-chat" / "requirements.txt"
    if not req_path.is_file():
        return 1
    for name, _ in parse_requirements(req_path):
        print(name)
    return 0


def install_missing(vendor_dir: Path) -> int:
    """逐个安装缺失的依赖（离线安装的兜底路径）。

    整个 requirements 一次装不上时，通常是其中一两个包缺预编译轮子。
    这里把缺的逐个补上，比在批处理里写 for 循环稳得多 —— cmd 的嵌套引号
    很容易把这种调用搞坏。
    """
    import subprocess

    requirements = parse_requirements(REPO_ROOT / "aion-chat" / "requirements.txt")
    failed: list[str] = []
    for name, _ in requirements:
        module_name = IMPORT_NAME.get(name, name)
        try:
            importlib.import_module(module_name)
            continue
        except Exception:  # noqa: BLE001
            pass
        print(f"  正在安装 {name} ...")
        result = subprocess.run(
            [
                sys.executable, "-m", "pip", "install", "--no-index",
                "--find-links", str(vendor_dir), name, "-q",
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
        )
        if result.returncode != 0:
            failed.append(name)
            print(f"  [跳过] {name} 安装失败（可能缺少对应 Python 版本的预编译包）")
    if failed:
        print(f"仍有 {len(failed)} 个包装不上：{', '.join(failed)}")
        return 1
    return 0


if __name__ == "__main__":
    if "--list" in sys.argv:
        raise SystemExit(list_packages())
    if "--install-missing" in sys.argv:
        vendor = Path(sys.argv[sys.argv.index("--install-missing") + 1]) if (
            "--install-missing" in sys.argv and len(sys.argv) > sys.argv.index("--install-missing") + 1
        ) else REPO_ROOT / "vendor"
        raise SystemExit(install_missing(vendor))
    raise SystemExit(check())
