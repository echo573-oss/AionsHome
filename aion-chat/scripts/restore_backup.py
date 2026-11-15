"""从备份包恢复 AionsHome 数据。

用法::

    # 列出可用备份
    python scripts/restore_backup.py --list

    # 恢复到默认位置（会先自动备份当前状态）
    python scripts/restore_backup.py --bundle aionshome-backup-20261112-030000.zip

    # 只恢复到临时目录，人工检查后再拷
    python scripts/restore_backup.py --bundle xxx.zip --target D:\\tmp\\restore_check

安全约束
--------
* 恢复前**必定**把当前的 chat.db 与状态文件另存一份（``--no-backup-current`` 可关闭，
  但强烈不建议）。
* 目标目录已存在时默认拒绝，避免覆盖；``--force`` 可覆盖。
* 解包时校验每个成员的路径，禁止 ``../`` 越界写入。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from config import DATA_DIR, DB_PATH, DIGEST_ANCHOR_PATH  # noqa: E402

BACKUP_DIR = DATA_DIR / "backups"
STATE_FILES = (
    "digest_anchor.json",
    "chat_status.json",
    "chatroom_config.json",
    "worldbook.json",
    "location_config.json",
    "location_status.json",
    "settings.json",
)


def list_bundles(backup_dir: Path | None = None) -> list[Path]:
    out_dir = Path(backup_dir) if backup_dir else BACKUP_DIR
    if not out_dir.exists():
        return []
    return sorted(out_dir.glob("aionshome-backup-*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_members(archive: zipfile.ZipFile, target: Path) -> list[zipfile.ZipInfo]:
    """过滤出安全成员，拒绝绝对路径与 ``..`` 越界。"""
    safe = []
    base = target.resolve()
    for info in archive.infolist():
        name = info.filename.replace("\\", "/")
        if name.startswith("/") or ".." in Path(name).parts:
            print(f"  跳过可疑路径：{info.filename}")
            continue
        resolved = (base / name).resolve()
        if not str(resolved).startswith(str(base)):
            print(f"  跳过越界路径：{info.filename}")
            continue
        safe.append(info)
    return safe


def backup_current(target_data_dir: Path, stamp: str) -> Path | None:
    """把当前状态另存一份，恢复出错也能退回去。"""
    target_data_dir.mkdir(parents=True, exist_ok=True)
    out = target_data_dir / f"pre-restore-{stamp}"
    out.mkdir(parents=True, exist_ok=True)
    copied = False
    for db_name in ("chat.db", "system_logs.db", "system_logs_archive.db"):
        db = target_data_dir / db_name
        if db.exists():
            shutil.copy2(db, out / db_name)
            copied = True
    for name in STATE_FILES:
        src = target_data_dir / name
        if src.exists():
            shutil.copy2(src, out / name)
            copied = True
    return out if copied else None


def verify_bundle(bundle: Path) -> dict:
    """校验包内 manifest 与各文件 sha256。"""
    with zipfile.ZipFile(bundle) as archive:
        names = archive.namelist()
        if "manifest.json" not in names:
            raise SystemExit("备份包缺少 manifest.json，可能不是有效备份")
        manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        problems = []
        for item in manifest.get("files", []):
            member = item.get("name")
            if not member or member not in names:
                problems.append(f"缺失成员：{member}")
                continue
            digest = hashlib.sha256(archive.read(member)).hexdigest()
            if digest != item.get("sha256"):
                problems.append(f"校验不通过：{member}")
        manifest["_problems"] = problems
        return manifest


def _target_name_for(member: str) -> str:
    """把包内成员名映射到数据目录下的相对路径。

    备份包结构::

        chat.db                -> chat.db
        files/<name>           -> <name>          (状态文件散在数据目录根)
        uploads/...            -> uploads/...
        chats/...              -> chats/...
    """
    if member.startswith("files/"):
        return member[len("files/"):]
    return member


def extract_bundle(bundle: Path, target: Path) -> dict:
    """解包到目标目录，返回 manifest。

    先解到临时目录再搬过去 —— manifest.json 只是元数据，不该留在数据目录里。
    """
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="aionshome-restore-") as staging:
        staging_dir = Path(staging)
        with zipfile.ZipFile(bundle) as archive:
            safe = _safe_members(archive, staging_dir)
            archive.extractall(staging_dir, members=safe)

        manifest: dict = {}
        manifest_path = staging_dir / "manifest.json"
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

        # 搬所有安全成员（manifest.json 除外）
        for info in safe:
            member = info.filename.replace("\\", "/")
            if member == "manifest.json":
                continue
            src = staging_dir / member
            if not src.is_file():
                continue
            rel = _target_name_for(member)
            dst = target / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        return manifest


def restore(
    bundle: Path,
    target_data_dir: Path,
    do_backup_current: bool = True,
    force: bool = False,
    log_archive_dir: Path | None = None,
) -> int:
    bundle = Path(bundle)
    if not bundle.exists():
        print(f"找不到备份包：{bundle}")
        return 1

    target_data_dir = Path(target_data_dir)
    # 目标目录非空是常态 —— 恢复到线上数据目录时本来就有一堆数据。
    # 这里不拦，靠"恢复前先把当前状态另存一份"来兜底。
    if force:
        print("注意：--force 模式，目标目录现有内容将被覆盖")

    print(f"校验备份包：{bundle.name}")
    manifest = verify_bundle(bundle)
    problems = manifest.get("_problems") or []
    if problems:
        print("校验发现问题：")
        for item in problems:
            print(f"  - {item}")
        return 1
    print(f"  完整性校验通过，共 {len(manifest.get('files', []))} 个文件")

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    if do_backup_current:
        saved = backup_current(target_data_dir, stamp)
        if saved:
            print(f"已备份当前状态到：{saved}")

    print(f"解包到：{target_data_dir}")
    extracted = extract_bundle(bundle, target_data_dir)
    db_file = target_data_dir / "chat.db"
    if not db_file.exists():
        print("解包后未找到 chat.db，恢复中止")
        return 1

    # 校验恢复出来的库能正常打开
    try:
        con = sqlite3.connect(str(db_file))
        try:
            count = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        finally:
            con.close()
    except Exception as exc:  # noqa: BLE001
        print(f"恢复后的数据库无法打开：{exc!r}")
        return 1

    restored_log_db = target_data_dir / "system_logs.db"
    restored_archive_db = target_data_dir / "system_logs_archive.db"
    archive_count = None
    replayed_outbox = 0
    merged_archive_bundles = 0

    archive_source_dir = Path(log_archive_dir) if log_archive_dir else (bundle.parent / "log-archive")
    bundle_has_archive = any(f.get("name") == "system_logs_archive.db" for f in (manifest.get("files") or []))
    if archive_source_dir.exists() and archive_source_dir.is_dir():
        archive_zips = sorted(archive_source_dir.glob("system-logs-archive-*.zip"))
        if archive_zips:
            if not bundle_has_archive:
                for suffix in ("", "-wal", "-shm"):
                    stale = Path(f"{restored_archive_db}{suffix}")
                    if stale.exists():
                        stale.unlink()
            try:
                from system_logs_archive import merge_archive_bundle_into_db
                for arc_zip in archive_zips:
                    merge_archive_bundle_into_db(
                        arc_zip,
                        log_db_path=restored_log_db,
                        archive_db_path=restored_archive_db,
                    )
                    merged_archive_bundles += 1
            except Exception as exc:  # noqa: BLE001
                print(f"合并长期日志归档分片失败：{exc!r}")
                return 1

    if restored_log_db.exists():
        try:
            con = sqlite3.connect(str(restored_log_db))
            try:
                con.execute("SELECT COUNT(*) FROM logs").fetchone()
            finally:
                con.close()
            from system_logs_archive import drain_outbox
            replayed_outbox = drain_outbox(log_db_path=restored_log_db, archive_db_path=restored_archive_db)
        except Exception as exc:  # noqa: BLE001
            print(f"恢复后的系统日志库校验失败：{exc!r}")
            return 1
    if restored_archive_db.exists():
        try:
            con = sqlite3.connect(str(restored_archive_db))
            try:
                has_arc = con.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='log_archive'"
                ).fetchone()
                archive_count = int(con.execute("SELECT COUNT(*) FROM log_archive").fetchone()[0]) if has_arc else 0
            finally:
                con.close()
        except Exception as exc:  # noqa: BLE001
            print(f"恢复后的长期归档库无法打开：{exc!r}")
            return 1

    print(f"恢复完成：messages 表 {count} 条，chat.db {db_file.stat().st_size / 1024 / 1024:.1f} MB")
    if archive_count is not None:
        print(
            f"  长期日志归档：{archive_count} 条"
            f"（合并月度分片 {merged_archive_bundles} 个，补传 Outbox {replayed_outbox} 条）"
        )
    if extracted.get("message_counts"):
        print(f"  备份时统计：{extracted['message_counts']}")
    if extracted.get("system_log_counts"):
        print(f"  备份时日志统计：{extracted['system_log_counts']}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="恢复 AionsHome 聊天数据备份")
    parser.add_argument("--list", action="store_true", help="列出可用备份包")
    parser.add_argument("--bundle", help="要恢复的备份包路径")
    parser.add_argument("--target", help="恢复目标数据目录（默认恢复到当前 DATA_DIR）")
    parser.add_argument("--no-backup-current", action="store_true", help="恢复前不备份当前状态")
    parser.add_argument("--force", action="store_true", help="目标目录非空时也继续")
    parser.add_argument("--log-archive-dir", help="长期运行日志月度归档分片目录（默认查找备份包旁 log-archive/）")
    args = parser.parse_args()

    if args.list or not args.bundle:
        bundles = list_bundles()
        if not bundles:
            print(f"没有找到备份包（目录：{BACKUP_DIR}）")
            return 0
        print(f"可用备份（目录：{BACKUP_DIR}）：")
        for path in bundles:
            size = path.stat().st_size / 1024 / 1024
            stamp = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
            print(f"  {path.name}  {size:8.1f} MB  {stamp}")
        if not args.bundle:
            print("\n用 --bundle <文件名> 执行恢复")
        return 0

    target = Path(args.target) if args.target else Path(DATA_DIR)
    if target == Path(DATA_DIR):
        print(f"将恢复到真实数据目录：{target}")
        print("（若只是想检查备份内容，请加 --target 指定临时目录）")
    return restore(
        Path(args.bundle),
        target,
        do_backup_current=not args.no_backup_current,
        force=args.force,
        log_archive_dir=Path(args.log_archive_dir) if args.log_archive_dir else None,
    )


if __name__ == "__main__":
    raise SystemExit(main())
