"""「寄往以后」便携导出与导入（面向未来新小家完整迁移）。

迁移保证：
- 包含全部未拆信件、已拆信件、附件、作者/收信人身份、模型来源、封存条件、原始解锁时刻、已拆时刻及 SHA-256。
- 导出与导入绝不提前解锁、绝不重新计算随机解锁时刻、绝不丢失已读状态、绝不进入普通搜索或记忆索引。
- 导入支持身份映射表（identity_map），只写入 mapped_author_id/mapped_recipient_id，绝不改写原文或原始作者。
- 路径处理跨平台安全（拒绝目录穿越与 Windows 保留设备名）。
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import unicodedata
import zipfile
from pathlib import Path
from typing import Any

from .domain import LetterError, utc_now_iso, verify_letter_integrity
from .store import FutureLettersStore

ARCHIVE_FORMAT = "future-letters-archive-v1"
_WIN_DEVICE_RE = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(?=\.|$)", re.IGNORECASE)


def _safe_zip_segment(name: str) -> str:
    norm = unicodedata.normalize("NFC", str(name or "").strip())
    norm = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", norm).strip(". ")
    if not norm:
        norm = "file"
    if _WIN_DEVICE_RE.match(norm):
        norm = f"_{norm}"
    return norm[:96]


def export_archive_bytes(store: FutureLettersStore) -> tuple[bytes, dict[str, Any]]:
    """将当前信匣完整导出为便携 ZIP 字节流与清单摘要。"""
    records = store.iter_raw_records_for_archive()
    exported_at = utc_now_iso()

    letters_payload: list[dict[str, Any]] = []
    attachment_entries: list[tuple[str, bytes, dict[str, Any]]] = []
    integrity_warnings: list[str] = []

    for rec, att_list in records:
        if not verify_letter_integrity(rec):
            integrity_warnings.append(rec["id"])
        att_manifest: list[dict[str, Any]] = []
        for att in att_list:
            rel_path = str(att.get("rel_path") or "")
            file_path = (store.attachments_dir / rel_path).resolve()
            root = store.attachments_dir.resolve()
            if not file_path.is_relative_to(root) or not file_path.is_file():
                integrity_warnings.append(f"{rec['id']}:missing_attachment:{att['id']}")
                continue
            raw_bytes = file_path.read_bytes()
            zip_rel = f"attachments/{_safe_zip_segment(rec['id'])}/{_safe_zip_segment(att['id'])}_{_safe_zip_segment(att['filename'])}"
            raw_meta = att.get("meta_json")
            parsed_meta: dict[str, Any] = {}
            if isinstance(raw_meta, dict):
                parsed_meta = raw_meta
            elif isinstance(raw_meta, str) and raw_meta.strip():
                try:
                    loaded = json.loads(raw_meta)
                    if isinstance(loaded, dict):
                        parsed_meta = loaded
                except Exception:
                    parsed_meta = {}
            att_info = {
                "id": att["id"],
                "filename": att["filename"],
                "mime_type": att["mime_type"],
                "size_bytes": len(raw_bytes),
                "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                "meta": parsed_meta,
                "created_at": att["created_at"],
                "archive_path": zip_rel,
            }
            att_manifest.append(att_info)
            attachment_entries.append((zip_rel, raw_bytes, att_info))

        entry = dict(rec)
        entry.pop("attachment_count", None)
        entry["attachments"] = att_manifest
        letters_payload.append(entry)

    letters_bytes = json.dumps(letters_payload, ensure_ascii=False, indent=2).encode("utf-8")
    letters_sha256 = hashlib.sha256(letters_bytes).hexdigest()

    manifest = {
        "format": ARCHIVE_FORMAT,
        "exported_at": exported_at,
        "letter_count": len(letters_payload),
        "sealed_count": sum(1 for item in letters_payload if not item.get("opened_at")),
        "opened_count": sum(1 for item in letters_payload if item.get("opened_at")),
        "attachment_count": len(attachment_entries),
        "letters_sha256": letters_sha256,
        "integrity_warnings": integrity_warnings,
    }
    manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", manifest_bytes)
        zf.writestr("letters.json", letters_bytes)
        for zip_rel, raw_bytes, _meta in attachment_entries:
            zf.writestr(zip_rel, raw_bytes)

    return buf.getvalue(), manifest


def import_archive_bytes(
    store: FutureLettersStore,
    archive_bytes: bytes,
    *,
    identity_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """从便携 ZIP 归档导入到目标信匣（支持空白环境与新旧成员身份映射）。"""
    if not archive_bytes:
        raise LetterError("archive:empty", "导入文件为空", status_code=422)
    try:
        zf = zipfile.ZipFile(io.BytesIO(archive_bytes), mode="r")
    except zipfile.BadZipFile as exc:
        raise LetterError("archive:invalid", "导入文件不是有效的归档包（ZIP）", status_code=422) from exc

    with zf:
        names = set(zf.namelist())
        if "manifest.json" not in names or "letters.json" not in names:
            raise LetterError("archive:invalid", "归档包缺少 manifest.json 或 letters.json", status_code=422)

        # 路径越界防御
        for member in names:
            if member.startswith("/") or member.startswith("\\") or ".." in Path(member).parts:
                raise LetterError("archive:unsafePath", f"归档包内含非法路径：{member}", status_code=422)

        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        if manifest.get("format") != ARCHIVE_FORMAT:
            raise LetterError(
                "archive:unsupportedFormat",
                f"不支持的归档格式：{manifest.get('format')}",
                status_code=422,
            )

        letters_bytes = zf.read("letters.json")
        expected_sha = str(manifest.get("letters_sha256") or "").lower()
        actual_sha = hashlib.sha256(letters_bytes).hexdigest()
        if expected_sha and expected_sha != actual_sha:
            raise LetterError("archive:corrupt", "归档包 letters.json 完整性校验失败", status_code=422)

        letters_list = json.loads(letters_bytes.decode("utf-8"))
        if not isinstance(letters_list, list):
            raise LetterError("archive:invalid", "letters.json 格式无效", status_code=422)

        imported = 0
        skipped = 0
        errors: list[dict[str, str]] = []
        for item in letters_list:
            if not isinstance(item, dict):
                continue
            att_pairs: list[tuple[dict[str, Any], bytes]] = []
            try:
                for att in item.get("attachments") or []:
                    arc_path = str(att.get("archive_path") or "")
                    if not arc_path or arc_path not in names:
                        raise LetterError("archive:missingAttachment", f"缺少附件：{arc_path}", status_code=422)
                    att_pairs.append((att, zf.read(arc_path)))
                status = store.import_raw_record(item, att_pairs, identity_map=identity_map)
                if status == "imported":
                    imported += 1
                else:
                    skipped += 1
            except LetterError as exc:
                errors.append({"letter_id": str(item.get("id") or ""), "code": exc.code, "message": exc.message})

    return {
        "format": ARCHIVE_FORMAT,
        "imported": imported,
        "skipped_duplicate": skipped,
        "error_count": len(errors),
        "errors": errors,
        "identity_map_applied": dict(identity_map or {}),
    }
