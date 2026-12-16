"""「寄往以后」独立 SQLite 持久化层（future_letters.db）。

隔离与不可变保证：
- 独立数据库文件与独立附件目录，不碰主库 chat.db 任何表。
- SQLite 触发器层硬性禁止对已封存信件的正文、原始作者、拆封契约和完整性摘要执行 UPDATE，
  只允许更新拆封状态（opened_at/opened_by）和迁移身份映射（mapped_author_id/mapped_recipient_id）。
- 支持 idempotency_key 唯一约束，网络重试不会造成重复投递。
"""
from __future__ import annotations

import hashlib
import json
import mimetypes
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .domain import (
    AUDIO_FILENAMES,
    AUDIO_KINDS,
    MAX_BODY_CHARS,
    MAX_CONDITION_CHARS,
    MAX_EPIGRAPH_CHARS,
    MAX_TITLE_CHARS,
    RAW_ARCHIVE_FILENAME_PREFIX,
    UNLOCK_MODES,
    LetterError,
    compute_letter_integrity,
    evaluate_unlock_state,
    is_internal_attachment_filename,
    normalize_iso_datetime,
    parse_iso_timestamp,
    pick_random_unlock_iso,
    sanitize_category_label,
    sanitize_visual_style,
    sanitize_voice_note_script,
    to_envelope_dto,
    to_opened_letter_dto,
    utc_now_iso,
    verify_letter_integrity,
)

DB_FILENAME = "future_letters.db"
ATTACHMENTS_DIRNAME = "future_letters_attachments"

_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS future_letters (
    id TEXT PRIMARY KEY,
    idempotency_key TEXT UNIQUE,
    author_id TEXT NOT NULL,
    author_name TEXT NOT NULL,
    mapped_author_id TEXT,
    recipient_id TEXT NOT NULL,
    recipient_name TEXT NOT NULL,
    mapped_recipient_id TEXT,
    title TEXT NOT NULL,
    epigraph TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    voice_note_script TEXT NOT NULL DEFAULT '',
    visual_style_json TEXT NOT NULL DEFAULT '{}',
    unlock_mode TEXT NOT NULL,
    unlock_at TEXT,
    unlock_window_start TEXT,
    unlock_window_end TEXT,
    unlock_condition TEXT NOT NULL DEFAULT '',
    written_at TEXT NOT NULL,
    sealed_at TEXT NOT NULL,
    opened_at TEXT,
    opened_by TEXT,
    model_key TEXT NOT NULL DEFAULT '',
    model_provider TEXT NOT NULL DEFAULT '',
    model_id TEXT NOT NULL DEFAULT '',
    persona_source TEXT NOT NULL DEFAULT '',
    writing_mode TEXT NOT NULL DEFAULT '',
    campaign_id TEXT,
    opportunity_id TEXT,
    source_trace_json TEXT NOT NULL DEFAULT '{}',
    integrity_sha256 TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_fl_recipient_sealed
    ON future_letters(recipient_id, sealed_at DESC);
CREATE INDEX IF NOT EXISTS idx_fl_author_sealed
    ON future_letters(author_id, sealed_at DESC);
CREATE INDEX IF NOT EXISTS idx_fl_campaign
    ON future_letters(campaign_id, opportunity_id);

CREATE TABLE IF NOT EXISTS future_letter_attachments (
    id TEXT PRIMARY KEY,
    letter_id TEXT NOT NULL REFERENCES future_letters(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_fla_letter ON future_letter_attachments(letter_id);

CREATE TABLE IF NOT EXISTS writing_campaigns (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    locked_model_key TEXT NOT NULL,
    locked_provider TEXT NOT NULL DEFAULT '',
    locked_model_id TEXT NOT NULL DEFAULT '',
    reasoning_effort TEXT,
    temperature REAL,
    max_tokens INTEGER,
    allowed_modes_json TEXT NOT NULL DEFAULT '[]',
    opportunity_count INTEGER NOT NULL DEFAULT 3,
    max_exploration_rounds INTEGER NOT NULL DEFAULT 8,
    max_total_model_calls INTEGER NOT NULL DEFAULT 48,
    used_model_calls INTEGER NOT NULL DEFAULT 0,
    pause_reason TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_wc_updated ON writing_campaigns(updated_at DESC);

CREATE TABLE IF NOT EXISTS writing_opportunities (
    id TEXT PRIMARY KEY,
    campaign_id TEXT REFERENCES writing_campaigns(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL DEFAULT 1,
    actor_id TEXT NOT NULL,
    writing_mode TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    locked_model_key TEXT NOT NULL DEFAULT '',
    prompt_hint TEXT NOT NULL DEFAULT '',
    branch_spec_json TEXT NOT NULL DEFAULT '{}',
    attempt_count INTEGER NOT NULL DEFAULT 0,
    model_calls_used INTEGER NOT NULL DEFAULT 0,
    letters_created_count INTEGER NOT NULL DEFAULT 0,
    letter_ids_json TEXT NOT NULL DEFAULT '[]',
    decision_note TEXT NOT NULL DEFAULT '',
    error_code TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    origin TEXT NOT NULL DEFAULT 'campaign',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_wo_campaign_seq ON writing_opportunities(campaign_id, seq ASC);
CREATE INDEX IF NOT EXISTS idx_wo_status ON writing_opportunities(status, created_at DESC);

CREATE TABLE IF NOT EXISTS writing_session_checkpoints (
    opportunity_id TEXT PRIMARY KEY REFERENCES writing_opportunities(id) ON DELETE CASCADE,
    state_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

_IMMUTABLE_TRIGGER_SQL = """
-- 不可变封存硬保护：封存后禁止任何代码路径改写原文、语音文稿、历史作者、封存条件或校验和
DROP TRIGGER IF EXISTS trg_future_letters_immutable;
CREATE TRIGGER trg_future_letters_immutable
BEFORE UPDATE ON future_letters
WHEN
    NEW.id != OLD.id OR
    NEW.author_id != OLD.author_id OR
    NEW.recipient_id != OLD.recipient_id OR
    NEW.title != OLD.title OR
    NEW.epigraph != OLD.epigraph OR
    NEW.body != OLD.body OR
    COALESCE(NEW.voice_note_script, '') != COALESCE(OLD.voice_note_script, '') OR
    NEW.unlock_mode != OLD.unlock_mode OR
    COALESCE(NEW.unlock_at, '') != COALESCE(OLD.unlock_at, '') OR
    COALESCE(NEW.unlock_window_start, '') != COALESCE(OLD.unlock_window_start, '') OR
    COALESCE(NEW.unlock_window_end, '') != COALESCE(OLD.unlock_window_end, '') OR
    NEW.unlock_condition != OLD.unlock_condition OR
    NEW.written_at != OLD.written_at OR
    NEW.sealed_at != OLD.sealed_at OR
    NEW.model_key != OLD.model_key OR
    NEW.model_provider != OLD.model_provider OR
    NEW.model_id != OLD.model_id OR
    NEW.integrity_sha256 != OLD.integrity_sha256 OR
    (OLD.opened_at IS NOT NULL AND NEW.opened_at != OLD.opened_at)
BEGIN
    SELECT RAISE(ABORT, 'letter:immutable');
END;
"""

_NON_AUDIO_ATT_FILTER = (
    "filename NOT IN ('__voice_body__.mp3', '__voice_note__.mp3') "
    f"AND filename NOT LIKE '{RAW_ARCHIVE_FILENAME_PREFIX}%'"
)


def _safe_json_loads(raw: Any, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    if not raw:
        return default
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, type(default)) else default
    except Exception:
        return default


def _sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name or "").strip())
    cleaned = cleaned.strip(". ")
    if not cleaned:
        return "attachment.bin"
    return cleaned[:120]


class FutureLettersStore:
    """独立可移植的「寄往以后」存储引擎（同步标准库 sqlite3，跨平台安全）。"""

    def __init__(self, data_dir: Path | str):
        self.data_dir = Path(data_dir)
        self.db_path = self.data_dir / DB_FILENAME
        self.attachments_dir = self.data_dir / ATTACHMENTS_DIRNAME
        self._init_lock = threading.Lock()
        self._initialized = False

    def ensure_ready(self) -> None:
        if self._initialized and self.db_path.exists():
            return
        with self._init_lock:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            self.attachments_dir.mkdir(parents=True, exist_ok=True)
            con = sqlite3.connect(str(self.db_path), timeout=15)
            try:
                con.executescript(_SCHEMA_SQL)
                for alter_sql in (
                    "ALTER TABLE writing_opportunities ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 0",
                    "ALTER TABLE future_letters ADD COLUMN voice_note_script TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE future_letter_attachments ADD COLUMN meta_json TEXT NOT NULL DEFAULT '{}'",
                ):
                    try:
                        con.execute(alter_sql)
                    except sqlite3.OperationalError:
                        pass
                con.executescript(_IMMUTABLE_TRIGGER_SQL)
                con.commit()
            finally:
                con.close()
            self._initialized = True

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self.ensure_ready()
        con = sqlite3.connect(str(self.db_path), timeout=15)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        try:
            yield con
        finally:
            con.close()

    # ── 内部行转换 ──
    def _row_to_record(self, row: sqlite3.Row, *, attachment_count: int = 0) -> dict[str, Any]:
        return {
            "id": row["id"],
            "idempotency_key": row["idempotency_key"],
            "author_id": row["author_id"],
            "author_name": row["author_name"],
            "mapped_author_id": row["mapped_author_id"],
            "recipient_id": row["recipient_id"],
            "recipient_name": row["recipient_name"],
            "mapped_recipient_id": row["mapped_recipient_id"],
            "title": row["title"],
            "epigraph": row["epigraph"],
            "body": row["body"],
            "voice_note_script": row["voice_note_script"] if "voice_note_script" in row.keys() else "",
            "visual_style": _safe_json_loads(row["visual_style_json"], {}),
            "unlock_mode": row["unlock_mode"],
            "unlock_at": row["unlock_at"],
            "unlock_window_start": row["unlock_window_start"],
            "unlock_window_end": row["unlock_window_end"],
            "unlock_condition": row["unlock_condition"],
            "written_at": row["written_at"],
            "sealed_at": row["sealed_at"],
            "opened_at": row["opened_at"],
            "opened_by": row["opened_by"],
            "model_key": row["model_key"],
            "model_provider": row["model_provider"],
            "model_id": row["model_id"],
            "persona_source": row["persona_source"],
            "writing_mode": row["writing_mode"],
            "campaign_id": row["campaign_id"],
            "opportunity_id": row["opportunity_id"],
            "source_trace": _safe_json_loads(row["source_trace_json"], {}),
            "integrity_sha256": row["integrity_sha256"],
            "attachment_count": attachment_count,
        }

    # ── 信件封存与查询 ──
    def seal_letter(
        self,
        *,
        author_id: str,
        author_name: str,
        recipient_id: str,
        recipient_name: str,
        title: str,
        body: str,
        epigraph: str = "",
        voice_note_script: str = "",
        visual_style: dict[str, Any] | None = None,
        unlock_mode: str = "free",
        unlock_at: str | None = None,
        unlock_window_start: str | None = None,
        unlock_window_end: str | None = None,
        unlock_condition: str = "",
        category_label: str = "",
        written_at: str | None = None,
        model_key: str = "",
        model_provider: str = "",
        model_id: str = "",
        persona_source: str = "",
        writing_mode: str = "",
        campaign_id: str | None = None,
        opportunity_id: str | None = None,
        source_trace: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        attachments: list[dict[str, Any]] | None = None,
        viewer_id: str = "user",
    ) -> dict[str, Any]:
        """永久封存一封新信件（幂等防重、返回公开信封 DTO，绝不回传正文）。"""
        idem = str(idempotency_key or "").strip() or None
        if idem:
            existing = self._get_record_by_idempotency(idem)
            if existing is not None:
                return {
                    "envelope": to_envelope_dto(existing, viewer_id=viewer_id),
                    "deduplicated": True,
                }

        clean_author_id = str(author_id or "").strip()
        clean_recipient_id = str(recipient_id or "").strip()
        if not clean_author_id or not clean_recipient_id:
            raise LetterError("letter:badActor", "写信人与收信人不能为空", status_code=422)

        clean_body = str(body or "").strip()
        if not clean_body:
            raise LetterError("letter:empty", "信件正文不能为空", status_code=422)
        if len(clean_body) > MAX_BODY_CHARS:
            raise LetterError("letter:tooLong", f"信件正文超过长度上限（{MAX_BODY_CHARS} 字）", status_code=422)

        clean_title = str(title or "").strip()[:MAX_TITLE_CHARS] or "寄往以后的一封信"
        clean_epigraph = str(epigraph or "").strip()[:MAX_EPIGRAPH_CHARS]
        clean_voice_note = sanitize_voice_note_script(voice_note_script)
        mode = str(unlock_mode or "free").strip().lower()
        if mode not in UNLOCK_MODES:
            raise LetterError("letter:badUnlockMode", f"不支持的拆封方式：{unlock_mode}", status_code=422)

        final_unlock_at: str | None = None
        final_win_start: str | None = None
        final_win_end: str | None = None
        final_condition = ""

        if mode == "scheduled":
            final_unlock_at = normalize_iso_datetime(unlock_at, end_of_day=False)
            if not final_unlock_at:
                raise LetterError("letter:badDate", "定时解锁必须指定解锁日期", status_code=422)
        elif mode == "random":
            final_win_start, final_win_end, final_unlock_at = pick_random_unlock_iso(
                str(unlock_window_start or ""),
                str(unlock_window_end or ""),
            )
        elif mode == "condition":
            final_condition = str(unlock_condition or "").strip()[:MAX_CONDITION_CHARS]
            if not final_condition:
                raise LetterError("letter:badCondition", "情境信需要写明开启条件", status_code=422)

        now_iso = utc_now_iso()
        final_written_at = normalize_iso_datetime(written_at) if written_at else now_iso
        letter_id = f"flt_{uuid.uuid4().hex[:14]}"
        clean_visual = sanitize_visual_style(visual_style)
        clean_trace = dict(source_trace or {})
        clean_category = sanitize_category_label(category_label or clean_trace.get("category_label"))
        if clean_category:
            clean_trace["category_label"] = clean_category

        record: dict[str, Any] = {
            "id": letter_id,
            "idempotency_key": idem,
            "author_id": clean_author_id,
            "author_name": str(author_name or clean_author_id).strip()[:64],
            "mapped_author_id": clean_author_id,
            "recipient_id": clean_recipient_id,
            "recipient_name": str(recipient_name or clean_recipient_id).strip()[:64],
            "mapped_recipient_id": clean_recipient_id,
            "title": clean_title,
            "epigraph": clean_epigraph,
            "body": clean_body,
            "voice_note_script": clean_voice_note,
            "visual_style": clean_visual,
            "unlock_mode": mode,
            "unlock_at": final_unlock_at,
            "unlock_window_start": final_win_start,
            "unlock_window_end": final_win_end,
            "unlock_condition": final_condition,
            "written_at": final_written_at,
            "sealed_at": now_iso,
            "opened_at": None,
            "opened_by": None,
            "model_key": str(model_key or "").strip()[:120],
            "model_provider": str(model_provider or "").strip()[:64],
            "model_id": str(model_id or "").strip()[:120],
            "persona_source": str(persona_source or "").strip()[:200],
            "writing_mode": str(writing_mode or "").strip()[:64],
            "campaign_id": str(campaign_id or "").strip() or None,
            "opportunity_id": str(opportunity_id or "").strip() or None,
            "source_trace": clean_trace,
        }
        saved_attachment_rows: list[tuple[Any, ...]] = []
        sealed_att_digests: list[dict[str, str]] = []
        public_att_count = 0
        written_files: list[Path] = []
        try:
            for item in attachments or []:
                raw_bytes = item.get("data")
                if not isinstance(raw_bytes, (bytes, bytearray)) or not raw_bytes:
                    continue
                att_id = str(item.get("id") or "").strip() or f"fla_{uuid.uuid4().hex[:12]}"
                fname = _sanitize_filename(str(item.get("filename") or "attachment.bin"))
                mime = str(item.get("mime_type") or "").strip() or (
                    mimetypes.guess_type(fname)[0] or "application/octet-stream"
                )
                att_meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
                sha = hashlib.sha256(raw_bytes).hexdigest()
                rel_path = f"{letter_id}/{att_id}_{fname}"
                dest = self.attachments_dir / letter_id / f"{att_id}_{fname}"
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(bytes(raw_bytes))
                written_files.append(dest)
                is_internal = is_internal_attachment_filename(fname) or str(att_meta.get("role") or "") == "raw_archive"
                if not is_internal:
                    public_att_count += 1
                sealed_att_digests.append({
                    "id": att_id,
                    "sha256": sha,
                    "role": "raw_archive" if is_internal else "public",
                })
                saved_attachment_rows.append(
                    (
                        att_id,
                        letter_id,
                        fname,
                        mime,
                        len(raw_bytes),
                        sha,
                        rel_path,
                        json.dumps(att_meta, ensure_ascii=False),
                        now_iso,
                    )
                )

            if sealed_att_digests:
                clean_trace["sealed_attachments"] = sealed_att_digests
            record["source_trace"] = clean_trace
            record["integrity_sha256"] = compute_letter_integrity(record)

            with self._connect() as con:
                try:
                    con.execute(
                        """
                        INSERT INTO future_letters (
                            id, idempotency_key, author_id, author_name, mapped_author_id,
                            recipient_id, recipient_name, mapped_recipient_id,
                            title, epigraph, body, voice_note_script, visual_style_json,
                            unlock_mode, unlock_at, unlock_window_start, unlock_window_end, unlock_condition,
                            written_at, sealed_at, opened_at, opened_by,
                            model_key, model_provider, model_id, persona_source,
                            writing_mode, campaign_id, opportunity_id, source_trace_json, integrity_sha256
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            record["id"],
                            record["idempotency_key"],
                            record["author_id"],
                            record["author_name"],
                            record["mapped_author_id"],
                            record["recipient_id"],
                            record["recipient_name"],
                            record["mapped_recipient_id"],
                            record["title"],
                            record["epigraph"],
                            record["body"],
                            record["voice_note_script"],
                            json.dumps(record["visual_style"], ensure_ascii=False),
                            record["unlock_mode"],
                            record["unlock_at"],
                            record["unlock_window_start"],
                            record["unlock_window_end"],
                            record["unlock_condition"],
                            record["written_at"],
                            record["sealed_at"],
                            record["model_key"],
                            record["model_provider"],
                            record["model_id"],
                            record["persona_source"],
                            record["writing_mode"],
                            record["campaign_id"],
                            record["opportunity_id"],
                            json.dumps(record["source_trace"], ensure_ascii=False),
                            record["integrity_sha256"],
                        ),
                    )
                    if saved_attachment_rows:
                        con.executemany(
                            """
                            INSERT INTO future_letter_attachments
                                (id, letter_id, filename, mime_type, size_bytes, sha256, rel_path, meta_json, created_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            saved_attachment_rows,
                        )
                    con.commit()
                except sqlite3.IntegrityError:
                    # 并发同 idempotency_key 竞态兜底
                    if idem:
                        existing = self._get_record_by_idempotency(idem)
                        if existing is not None:
                            for fp in written_files:
                                fp.unlink(missing_ok=True)
                            return {
                                "envelope": to_envelope_dto(existing, viewer_id=viewer_id),
                                "deduplicated": True,
                            }
                    raise
        except Exception:
            for fp in written_files:
                fp.unlink(missing_ok=True)
            raise

        record["attachment_count"] = public_att_count
        return {
            "envelope": to_envelope_dto(record, viewer_id=viewer_id),
            "deduplicated": False,
        }

    def _get_record_by_idempotency(self, idempotency_key: str) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute(
                f"""
                SELECT l.*, (SELECT COUNT(*) FROM future_letter_attachments a WHERE a.letter_id = l.id AND {_NON_AUDIO_ATT_FILTER}) AS att_cnt
                FROM future_letters l
                WHERE l.idempotency_key = ?
                """,
                (idempotency_key,),
            ).fetchone()
        if not row:
            return None
        return self._row_to_record(row, attachment_count=int(row["att_cnt"] or 0))

    def _get_record_by_id(self, letter_id: str) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute(
                f"""
                SELECT l.*, (SELECT COUNT(*) FROM future_letter_attachments a WHERE a.letter_id = l.id AND {_NON_AUDIO_ATT_FILTER}) AS att_cnt
                FROM future_letters l
                WHERE l.id = ?
                """,
                (letter_id,),
            ).fetchone()
        if not row:
            return None
        return self._row_to_record(row, attachment_count=int(row["att_cnt"] or 0))

    def list_envelopes(
        self,
        *,
        viewer_id: str = "user",
        recipient_id: str | None = None,
        author_id: str | None = None,
        state_filter: str | None = None,
        now_ts: float | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """列出信封公开信息（绝不含任何正文或未解锁随机时间）。"""
        limit = max(1, min(500, int(limit or 200)))
        clauses: list[str] = []
        params: list[Any] = []
        if recipient_id:
            clauses.append("(COALESCE(l.mapped_recipient_id, l.recipient_id) = ? OR l.recipient_id = ?)")
            params.extend([recipient_id, recipient_id])
        if author_id:
            clauses.append("(COALESCE(l.mapped_author_id, l.author_id) = ? OR l.author_id = ?)")
            params.extend([author_id, author_id])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as con:
            rows = con.execute(
                f"""
                SELECT l.*, (SELECT COUNT(*) FROM future_letter_attachments a WHERE a.letter_id = l.id AND {_NON_AUDIO_ATT_FILTER}) AS att_cnt
                FROM future_letters l
                {where_sql}
                ORDER BY l.sealed_at DESC, l.rowid DESC
                LIMIT ?
                """,
                (*params, limit),
            ).fetchall()

        envelopes = [
            to_envelope_dto(
                self._row_to_record(r, attachment_count=int(r["att_cnt"] or 0)),
                now_ts=now_ts,
                viewer_id=viewer_id,
            )
            for r in rows
        ]
        if state_filter and state_filter != "all":
            envelopes = [e for e in envelopes if e["state"] == state_filter]
        return envelopes

    def get_envelope(
        self,
        letter_id: str,
        *,
        viewer_id: str = "user",
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        record = self._get_record_by_id(letter_id)
        if not record:
            raise LetterError("letter:notFound", "信件不存在", status_code=404)
        return to_envelope_dto(record, now_ts=now_ts, viewer_id=viewer_id)

    def open_letter(
        self,
        letter_id: str,
        *,
        viewer_id: str = "user",
        confirm_condition: bool = False,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """主动拆封并读取信件正文（严格服务端门禁与权限检查）。"""
        record = self._get_record_by_id(letter_id)
        if not record:
            raise LetterError("letter:notFound", "信件不存在", status_code=404)

        effective_recipient = str(record.get("mapped_recipient_id") or record.get("recipient_id") or "")
        if effective_recipient != "all" and viewer_id != effective_recipient:
            raise LetterError("letter:forbidden", "只有收信人本人可以拆开这封信", status_code=403)

        state_info = evaluate_unlock_state(record, now_ts=now_ts)
        if not state_info["is_opened"]:
            if not state_info["is_available"]:
                raise LetterError("letter:notYet", "这封信的拆封时刻还没有到，先好好留着吧。", status_code=423)
            if state_info["requires_condition_confirm"] and not confirm_condition:
                raise LetterError(
                    "letter:conditionRequired",
                    f"这是一封情境信，请先确认是否已满足开启条件：{record.get('unlock_condition') or ''}",
                    status_code=409,
                )
            opened_iso = utc_now_iso()
            with self._connect() as con:
                con.execute(
                    "UPDATE future_letters SET opened_at = ?, opened_by = ? WHERE id = ? AND opened_at IS NULL",
                    (opened_iso, viewer_id, letter_id),
                )
                con.commit()
            record = self._get_record_by_id(letter_id)
            assert record is not None

        attachments = self._list_attachments_raw(letter_id)
        audio_state = self._build_audio_state(letter_id, record, viewer_id=viewer_id)
        return to_opened_letter_dto(
            record,
            attachments=attachments,
            audio_state=audio_state,
            now_ts=now_ts,
            viewer_id=viewer_id,
        )

    def read_opened_letter(
        self,
        letter_id: str,
        *,
        viewer_id: str = "user",
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """重读已经拆封过的信件；未拆封的一律拒绝（423）。"""
        record = self._get_record_by_id(letter_id)
        if not record:
            raise LetterError("letter:notFound", "信件不存在", status_code=404)
        effective_recipient = str(record.get("mapped_recipient_id") or record.get("recipient_id") or "")
        if effective_recipient != "all" and viewer_id != effective_recipient:
            raise LetterError("letter:forbidden", "无权查看这封信的正文", status_code=403)
        if not record.get("opened_at"):
            raise LetterError("letter:notOpened", "这封信尚未拆封，请先主动拆开。", status_code=423)
        attachments = self._list_attachments_raw(letter_id)
        audio_state = self._build_audio_state(letter_id, record, viewer_id=viewer_id)
        return to_opened_letter_dto(
            record,
            attachments=attachments,
            audio_state=audio_state,
            now_ts=now_ts,
            viewer_id=viewer_id,
        )

    def _list_attachments_raw(self, letter_id: str) -> list[dict[str, Any]]:
        with self._connect() as con:
            rows = con.execute(
                f"""
                SELECT id, letter_id, filename, mime_type, size_bytes, sha256, rel_path, meta_json, created_at
                FROM future_letter_attachments
                WHERE letter_id = ? AND {_NON_AUDIO_ATT_FILTER}
                ORDER BY created_at ASC, rowid ASC
                """,
                (letter_id,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            meta = _safe_json_loads(r["meta_json"] if "meta_json" in r.keys() else "{}", {})
            if str(meta.get("role") or "") == "raw_archive":
                continue
            item: dict[str, Any] = {
                "id": r["id"],
                "letter_id": r["letter_id"],
                "filename": r["filename"],
                "mime_type": r["mime_type"],
                "size_bytes": int(r["size_bytes"] or 0),
                "sha256": r["sha256"],
                "created_at": r["created_at"],
                "kind": str(meta.get("kind") or ("image" if str(r["mime_type"] or "").startswith("image/") else "file")),
                "media_format": str(meta.get("media_format") or ""),
                "slot_key": str(meta.get("slot_key") or ""),
                "title": str(meta.get("title") or ""),
                "caption": str(meta.get("caption") or ""),
                "placement": str(meta.get("placement") or "end"),
                "width": meta.get("width"),
                "height": meta.get("height"),
                "meta": meta,
            }
            out.append(item)
        return out

    # ── 按需语音附属资产（不改原始信件行，随附件目录与 ZIP 归档完整迁移） ──
    def _validate_audio_kind(self, kind: str) -> str:
        clean = str(kind or "").strip().lower()
        if clean not in AUDIO_KINDS:
            raise LetterError("audio:badKind", f"不支持的语音类型：{kind}", status_code=422)
        return clean

    def _require_opened_record(self, letter_id: str, *, viewer_id: str = "user") -> dict[str, Any]:
        record = self._get_record_by_id(letter_id)
        if not record:
            raise LetterError("letter:notFound", "信件不存在", status_code=404)
        effective_recipient = str(record.get("mapped_recipient_id") or record.get("recipient_id") or "")
        if effective_recipient != "all" and viewer_id != effective_recipient:
            raise LetterError("letter:forbidden", "无权访问这封信的语音", status_code=403)
        if not record.get("opened_at"):
            raise LetterError("letter:notOpened", "信件尚未拆封，禁止生成或收听语音", status_code=423)
        return record

    def _find_audio_attachment(self, letter_id: str, kind: str) -> tuple[Path, dict[str, Any]] | None:
        clean_kind = self._validate_audio_kind(kind)
        target_name = AUDIO_FILENAMES[clean_kind]
        with self._connect() as con:
            row = con.execute(
                """
                SELECT * FROM future_letter_attachments
                WHERE letter_id = ? AND filename = ?
                ORDER BY created_at DESC, rowid DESC
                LIMIT 1
                """,
                (letter_id, target_name),
            ).fetchone()
        if not row:
            return None
        target = (self.attachments_dir / row["rel_path"]).resolve()
        root = self.attachments_dir.resolve()
        if not target.is_relative_to(root) or not target.is_file():
            return None
        return target, dict(row)

    def _build_audio_state(
        self,
        letter_id: str,
        record: dict[str, Any],
        *,
        viewer_id: str = "user",
    ) -> dict[str, Any]:
        has_voice_note = bool(str(record.get("voice_note_script") or "").strip())
        body_ready = self._find_audio_attachment(letter_id, "body") is not None
        note_ready = has_voice_note and self._find_audio_attachment(letter_id, "voice_note") is not None
        qs = f"?viewer_id={viewer_id}" if viewer_id else ""
        return {
            "body": {
                "ready": body_ready,
                "url": f"/api/future-letters/letters/{letter_id}/audio/body{qs}" if body_ready else None,
            },
            "voice_note": {
                "has_script": has_voice_note,
                "ready": note_ready,
                "url": f"/api/future-letters/letters/{letter_id}/audio/voice_note{qs}" if note_ready else None,
            },
        }

    def get_opened_letter_voice_source(
        self,
        letter_id: str,
        kind: str,
        *,
        viewer_id: str = "user",
    ) -> dict[str, Any]:
        """受拆封门禁保护的语音合成素材读取（未拆封返回 423）。"""
        clean_kind = self._validate_audio_kind(kind)
        record = self._require_opened_record(letter_id, viewer_id=viewer_id)
        if clean_kind == "body":
            title = str(record.get("title") or "").strip()
            body = str(record.get("body") or "").strip()
            text = "\n\n".join(part for part in (title, body) if part)
            if not text:
                raise LetterError("audio:empty", "信件正文为空，无法生成语音", status_code=422)
        else:
            text = str(record.get("voice_note_script") or "").strip()
            if not text:
                raise LetterError("audio:noVoiceNote", "这封信没有附带语音留言", status_code=404)
        return {
            "letter_id": letter_id,
            "kind": clean_kind,
            "author_id": str(record.get("mapped_author_id") or record.get("author_id") or ""),
            "original_author_id": str(record.get("author_id") or ""),
            "author_name": str(record.get("author_name") or record.get("author_id") or ""),
            "text": text,
        }

    def find_opened_letter_audio(
        self,
        letter_id: str,
        kind: str,
        *,
        viewer_id: str = "user",
    ) -> tuple[Path, dict[str, Any]] | None:
        """受拆封门禁保护的已缓存音频查询（未生成返回 None）。"""
        clean_kind = self._validate_audio_kind(kind)
        self._require_opened_record(letter_id, viewer_id=viewer_id)
        return self._find_audio_attachment(letter_id, clean_kind)

    def get_opened_letter_audio(
        self,
        letter_id: str,
        kind: str,
        *,
        viewer_id: str = "user",
    ) -> tuple[Path, dict[str, Any]]:
        """受拆封门禁保护的音频文件读取（未拆封 423，未生成 404）。"""
        found = self.find_opened_letter_audio(letter_id, kind, viewer_id=viewer_id)
        if not found:
            raise LetterError("audio:notFound", "尚未生成该信件语音", status_code=404)
        return found

    def save_letter_audio(
        self,
        letter_id: str,
        kind: str,
        audio_bytes: bytes,
        *,
        viewer_id: str = "user",
    ) -> tuple[Path, dict[str, Any]]:
        """将已拆封信件按需生成的 MP3 持久化为附属资产（不改原始信件行）。"""
        clean_kind = self._validate_audio_kind(kind)
        record = self._require_opened_record(letter_id, viewer_id=viewer_id)
        if clean_kind == "voice_note" and not str(record.get("voice_note_script") or "").strip():
            raise LetterError("audio:noVoiceNote", "这封信没有附带语音留言", status_code=404)
        if not isinstance(audio_bytes, (bytes, bytearray)) or not audio_bytes:
            raise LetterError("audio:empty", "生成的音频内容为空", status_code=502)

        existing = self._find_audio_attachment(letter_id, clean_kind)
        if existing:
            return existing

        fname = AUDIO_FILENAMES[clean_kind]
        att_id = f"flaud_{uuid.uuid4().hex[:12]}"
        raw = bytes(audio_bytes)
        sha = hashlib.sha256(raw).hexdigest()
        rel_path = f"{letter_id}/{att_id}_{fname}"
        dest = self.attachments_dir / letter_id / f"{att_id}_{fname}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        now_iso = utc_now_iso()

        tmp_dest = dest.with_suffix(".mp3.tmp")
        try:
            tmp_dest.write_bytes(raw)
            tmp_dest.replace(dest)
            with self._connect() as con:
                con.execute(
                    "DELETE FROM future_letter_attachments WHERE letter_id = ? AND filename = ?",
                    (letter_id, fname),
                )
                con.execute(
                    """
                    INSERT INTO future_letter_attachments
                        (id, letter_id, filename, mime_type, size_bytes, sha256, rel_path, created_at)
                    VALUES (?, ?, ?, 'audio/mpeg', ?, ?, ?, ?)
                    """,
                    (att_id, letter_id, fname, len(raw), sha, rel_path, now_iso),
                )
                con.commit()
        except Exception:
            tmp_dest.unlink(missing_ok=True)
            dest.unlink(missing_ok=True)
            raise

        meta = {
            "id": att_id,
            "letter_id": letter_id,
            "filename": fname,
            "mime_type": "audio/mpeg",
            "size_bytes": len(raw),
            "sha256": sha,
            "rel_path": rel_path,
            "created_at": now_iso,
        }
        return dest, meta

    def get_opened_attachment_file(
        self,
        letter_id: str,
        attachment_id: str,
        *,
        viewer_id: str = "user",
    ) -> tuple[Path, dict[str, Any]]:
        """受拆封门禁保护的附件读取（未拆封绝不提供附件路径或字节）。"""
        record = self._get_record_by_id(letter_id)
        if not record:
            raise LetterError("letter:notFound", "信件不存在", status_code=404)
        effective_recipient = str(record.get("mapped_recipient_id") or record.get("recipient_id") or "")
        if effective_recipient != "all" and viewer_id != effective_recipient:
            raise LetterError("letter:forbidden", "无权读取该信件附件", status_code=403)
        if not record.get("opened_at"):
            raise LetterError("letter:notOpened", "信件尚未拆封，无法读取附件", status_code=423)
        with self._connect() as con:
            row = con.execute(
                "SELECT * FROM future_letter_attachments WHERE id = ? AND letter_id = ?",
                (attachment_id, letter_id),
            ).fetchone()
        if not row:
            raise LetterError("letter:attachmentNotFound", "附件不存在", status_code=404)
        row_meta = _safe_json_loads(row["meta_json"] if "meta_json" in row.keys() else "{}", {})
        if is_internal_attachment_filename(row["filename"]) or str(row_meta.get("role") or "") == "raw_archive":
            raise LetterError("letter:attachmentNotFound", "附件不存在", status_code=404)
        target = (self.attachments_dir / row["rel_path"]).resolve()
        root = self.attachments_dir.resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise LetterError("letter:attachmentMissing", "附件文件丢失或路径无效", status_code=404)
        return target, dict(row)

    def get_mailbox_summary(self, *, viewer_id: str = "user", now_ts: float | None = None) -> dict[str, Any]:
        envelopes = self.list_envelopes(viewer_id=viewer_id, now_ts=now_ts, limit=500)
        ready_count = sum(1 for e in envelopes if e["state"] == "ready" and e["can_open"])
        condition_count = sum(1 for e in envelopes if e["state"] == "condition_waiting" and e["can_open"])
        sealed_count = sum(1 for e in envelopes if e["state"] == "sealed")
        opened_count = sum(1 for e in envelopes if e["state"] == "opened")
        integrity_failed = sum(1 for e in envelopes if not e["integrity_ok"])
        return {
            "total": len(envelopes),
            "ready_to_open": ready_count,
            "condition_waiting": condition_count,
            "sealed_waiting": sealed_count,
            "opened": opened_count,
            "integrity_failed": integrity_failed,
        }

    def check_all_integrity(self) -> dict[str, Any]:
        """全量校验库中信件原文与封存附件完整性（不返回任何正文，仅返回统计与异常 ID）。"""
        with self._connect() as con:
            rows = con.execute("SELECT * FROM future_letters ORDER BY sealed_at ASC").fetchall()
            att_rows = con.execute("SELECT * FROM future_letter_attachments").fetchall()
        att_by_letter: dict[str, dict[str, dict[str, Any]]] = {}
        for a in att_rows:
            att_by_letter.setdefault(a["letter_id"], {})[a["id"]] = dict(a)
        root = self.attachments_dir.resolve()
        total = len(rows)
        corrupted: list[str] = []
        for row in rows:
            rec = self._row_to_record(row)
            if not verify_letter_integrity(rec):
                corrupted.append(rec["id"])
                continue
            sealed_atts = (rec.get("source_trace") or {}).get("sealed_attachments")
            if isinstance(sealed_atts, list) and sealed_atts:
                letter_atts = att_by_letter.get(rec["id"], {})
                att_ok = True
                for expected in sealed_atts:
                    if not isinstance(expected, dict):
                        continue
                    att_id = str(expected.get("id") or "")
                    exp_sha = str(expected.get("sha256") or "").lower()
                    att_row = letter_atts.get(att_id)
                    if not att_row or not exp_sha:
                        att_ok = False
                        break
                    target = (self.attachments_dir / str(att_row.get("rel_path") or "")).resolve()
                    if not target.is_relative_to(root) or not target.is_file():
                        att_ok = False
                        break
                    actual_sha = hashlib.sha256(target.read_bytes()).hexdigest()
                    if actual_sha != exp_sha:
                        att_ok = False
                        break
                if not att_ok:
                    corrupted.append(rec["id"])
        return {
            "total": total,
            "ok_count": total - len(corrupted),
            "corrupted_count": len(corrupted),
            "corrupted_ids": corrupted,
            "all_ok": len(corrupted) == 0,
        }

    # ── 供导出/导入模块使用的底层记录接口 ──
    def iter_raw_records_for_archive(self) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
        with self._connect() as con:
            letter_rows = con.execute("SELECT * FROM future_letters ORDER BY sealed_at ASC, rowid ASC").fetchall()
            att_rows = con.execute("SELECT * FROM future_letter_attachments ORDER BY created_at ASC, rowid ASC").fetchall()
        by_letter: dict[str, list[dict[str, Any]]] = {}
        for a in att_rows:
            by_letter.setdefault(a["letter_id"], []).append(dict(a))
        out = []
        for row in letter_rows:
            rec = self._row_to_record(row, attachment_count=len(by_letter.get(row["id"], [])))
            out.append((rec, by_letter.get(row["id"], [])))
        return out

    def import_raw_record(
        self,
        record: dict[str, Any],
        attachments_payload: list[tuple[dict[str, Any], bytes]],
        *,
        identity_map: dict[str, str] | None = None,
    ) -> str:
        """导入单封归档信件：保持原文/历史作者/unlock_at/opened_at 原样，仅按 identity_map 写 mapped_*。

        返回 'imported' | 'skipped_duplicate'。
        """
        if not verify_letter_integrity(record):
            raise LetterError("letter:corrupt", f"信件 {record.get('id')} 完整性校验失败，已拒绝导入", status_code=422)

        imap = {str(k).strip(): str(v).strip() for k, v in (identity_map or {}).items() if str(k).strip() and str(v).strip()}
        orig_author = str(record["author_id"])
        orig_recipient = str(record["recipient_id"])
        mapped_author = imap.get(orig_author, str(record.get("mapped_author_id") or orig_author))
        mapped_recipient = imap.get(orig_recipient, str(record.get("mapped_recipient_id") or orig_recipient))

        with self._connect() as con:
            exists = con.execute("SELECT 1 FROM future_letters WHERE id = ?", (record["id"],)).fetchone()
            if exists:
                return "skipped_duplicate"

            written_files: list[Path] = []
            try:
                att_rows_to_insert: list[tuple[Any, ...]] = []
                for meta, data_bytes in attachments_payload:
                    actual_sha = hashlib.sha256(data_bytes).hexdigest()
                    if meta.get("sha256") and actual_sha != str(meta["sha256"]).lower():
                        raise LetterError("letter:corrupt", f"附件 {meta.get('filename')} SHA-256 校验失败", status_code=422)
                    att_id = str(meta.get("id") or f"fla_{uuid.uuid4().hex[:12]}")
                    fname = _sanitize_filename(str(meta.get("filename") or "attachment.bin"))
                    rel_path = f"{record['id']}/{att_id}_{fname}"
                    dest = self.attachments_dir / record["id"] / f"{att_id}_{fname}"
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(data_bytes)
                    written_files.append(dest)
                    att_meta = meta.get("meta") if isinstance(meta.get("meta"), dict) else {}
                    att_rows_to_insert.append(
                        (
                            att_id,
                            record["id"],
                            fname,
                            str(meta.get("mime_type") or "application/octet-stream"),
                            len(data_bytes),
                            actual_sha,
                            rel_path,
                            json.dumps(att_meta, ensure_ascii=False),
                            str(meta.get("created_at") or record.get("sealed_at") or utc_now_iso()),
                        )
                    )

                con.execute(
                    """
                    INSERT INTO future_letters (
                        id, idempotency_key, author_id, author_name, mapped_author_id,
                        recipient_id, recipient_name, mapped_recipient_id,
                        title, epigraph, body, voice_note_script, visual_style_json,
                        unlock_mode, unlock_at, unlock_window_start, unlock_window_end, unlock_condition,
                        written_at, sealed_at, opened_at, opened_by,
                        model_key, model_provider, model_id, persona_source,
                        writing_mode, campaign_id, opportunity_id, source_trace_json, integrity_sha256
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record["id"],
                        record.get("idempotency_key"),
                        orig_author,
                        str(record.get("author_name") or orig_author),
                        mapped_author,
                        orig_recipient,
                        str(record.get("recipient_name") or orig_recipient),
                        mapped_recipient,
                        str(record.get("title") or "寄往以后的一封信"),
                        str(record.get("epigraph") or ""),
                        str(record.get("body") or ""),
                        str(record.get("voice_note_script") or ""),
                        json.dumps(sanitize_visual_style(record.get("visual_style")), ensure_ascii=False),
                        str(record["unlock_mode"]),
                        record.get("unlock_at"),
                        record.get("unlock_window_start"),
                        record.get("unlock_window_end"),
                        str(record.get("unlock_condition") or ""),
                        str(record["written_at"]),
                        str(record["sealed_at"]),
                        record.get("opened_at"),
                        record.get("opened_by"),
                        str(record.get("model_key") or ""),
                        str(record.get("model_provider") or ""),
                        str(record.get("model_id") or ""),
                        str(record.get("persona_source") or ""),
                        str(record.get("writing_mode") or ""),
                        record.get("campaign_id"),
                        record.get("opportunity_id"),
                        json.dumps(record.get("source_trace") or {}, ensure_ascii=False),
                        str(record["integrity_sha256"]),
                    ),
                )
                if att_rows_to_insert:
                    con.executemany(
                        """
                        INSERT INTO future_letter_attachments
                            (id, letter_id, filename, mime_type, size_bytes, sha256, rel_path, meta_json, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        att_rows_to_insert,
                    )
                con.commit()
                return "imported"
            except Exception:
                for fp in written_files:
                    fp.unlink(missing_ok=True)
                raise

    # ── 写信日活动 & 独立写信机会持久化 ──
    def create_campaign(
        self,
        *,
        title: str,
        actor_id: str,
        locked_model_key: str,
        locked_provider: str,
        locked_model_id: str,
        opportunities_spec: list[dict[str, Any]],
        allowed_modes: list[str],
        reasoning_effort: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        max_exploration_rounds: int = 8,
        max_total_model_calls: int = 48,
    ) -> dict[str, Any]:
        cid = f"flc_{uuid.uuid4().hex[:12]}"
        now_iso = utc_now_iso()
        clean_title = str(title or "").strip()[:100] or "写信日"
        with self._connect() as con:
            con.execute(
                """
                INSERT INTO writing_campaigns (
                    id, title, actor_id, status,
                    locked_model_key, locked_provider, locked_model_id,
                    reasoning_effort, temperature, max_tokens,
                    allowed_modes_json, opportunity_count,
                    max_exploration_rounds, max_total_model_calls, used_model_calls,
                    pause_reason, last_error, created_at, updated_at
                ) VALUES (?, ?, ?, 'draft', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '', '', ?, ?)
                """,
                (
                    cid,
                    clean_title,
                    actor_id,
                    locked_model_key,
                    locked_provider,
                    locked_model_id,
                    reasoning_effort,
                    temperature,
                    max_tokens,
                    json.dumps(list(allowed_modes), ensure_ascii=False),
                    len(opportunities_spec),
                    max(1, int(max_exploration_rounds)),
                    max(1, min(2000, int(max_total_model_calls))),
                    now_iso,
                    now_iso,
                ),
            )
            for idx, spec in enumerate(opportunities_spec, start=1):
                oid = f"flo_{uuid.uuid4().hex[:12]}"
                con.execute(
                    """
                    INSERT INTO writing_opportunities (
                        id, campaign_id, seq, actor_id, writing_mode, status,
                        locked_model_key, prompt_hint, branch_spec_json,
                        origin, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, 'campaign', ?, ?)
                    """,
                    (
                        oid,
                        cid,
                        idx,
                        actor_id,
                        str(spec.get("writing_mode") or "quiet_solitude"),
                        locked_model_key,
                        str(spec.get("prompt_hint") or "")[:400],
                        json.dumps(spec.get("branch_spec") or {}, ensure_ascii=False),
                        now_iso,
                        now_iso,
                    ),
                )
            con.commit()
        return self.get_campaign(cid)  # type: ignore[return-value]

    def create_standalone_opportunity(
        self,
        *,
        actor_id: str,
        writing_mode: str,
        locked_model_key: str,
        prompt_hint: str = "",
        branch_spec: dict[str, Any] | None = None,
        origin: str = "manual",
    ) -> dict[str, Any]:
        oid = f"flo_{uuid.uuid4().hex[:12]}"
        now_iso = utc_now_iso()
        with self._connect() as con:
            con.execute(
                """
                INSERT INTO writing_opportunities (
                    id, campaign_id, seq, actor_id, writing_mode, status,
                    locked_model_key, prompt_hint, branch_spec_json,
                    origin, created_at, updated_at
                ) VALUES (?, NULL, 1, ?, ?, 'pending', ?, ?, ?, ?, ?, ?)
                """,
                (
                    oid,
                    actor_id,
                    writing_mode,
                    locked_model_key,
                    str(prompt_hint or "")[:400],
                    json.dumps(branch_spec or {}, ensure_ascii=False),
                    origin,
                    now_iso,
                    now_iso,
                ),
            )
            con.commit()
        return self.get_opportunity(oid)  # type: ignore[return-value]

    def _row_to_campaign(self, row: sqlite3.Row, opportunities: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        opps = opportunities if opportunities is not None else []
        return {
            "id": row["id"],
            "title": row["title"],
            "actor_id": row["actor_id"],
            "status": row["status"],
            "locked_model_key": row["locked_model_key"],
            "locked_provider": row["locked_provider"],
            "locked_model_id": row["locked_model_id"],
            "reasoning_effort": row["reasoning_effort"],
            "temperature": row["temperature"],
            "max_tokens": row["max_tokens"],
            "allowed_modes": _safe_json_loads(row["allowed_modes_json"], []),
            "opportunity_count": int(row["opportunity_count"] or 0),
            "max_exploration_rounds": int(row["max_exploration_rounds"] or 8),
            "max_total_model_calls": int(row["max_total_model_calls"] or 24),
            "used_model_calls": int(row["used_model_calls"] or 0),
            "pause_reason": row["pause_reason"] or "",
            "last_error": row["last_error"] or "",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "opportunities": opps,
            "completed_opportunities": sum(1 for o in opps if o["status"] == "completed"),
            "letters_sealed": sum(int(o.get("letters_created_count") or 0) for o in opps),
        }

    def _row_to_opportunity(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "campaign_id": row["campaign_id"],
            "seq": int(row["seq"] or 1),
            "actor_id": row["actor_id"],
            "writing_mode": row["writing_mode"],
            "status": row["status"],
            "locked_model_key": row["locked_model_key"] or "",
            "prompt_hint": row["prompt_hint"] or "",
            "branch_spec": _safe_json_loads(row["branch_spec_json"], {}),
            "attempt_count": int(row["attempt_count"] or 0) if "attempt_count" in row.keys() else 0,
            "model_calls_used": int(row["model_calls_used"] or 0),
            "letters_created_count": int(row["letters_created_count"] or 0),
            "letter_ids": _safe_json_loads(row["letter_ids_json"], []),
            "decision_note": row["decision_note"] or "",
            "error_code": row["error_code"] or "",
            "error_message": row["error_message"] or "",
            "origin": row["origin"] or "campaign",
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
        }

    def get_campaign(self, campaign_id: str) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute("SELECT * FROM writing_campaigns WHERE id = ?", (campaign_id,)).fetchone()
            if not row:
                return None
            opp_rows = con.execute(
                "SELECT * FROM writing_opportunities WHERE campaign_id = ? ORDER BY seq ASC",
                (campaign_id,),
            ).fetchall()
        return self._row_to_campaign(row, [self._row_to_opportunity(o) for o in opp_rows])

    def list_campaigns(self, *, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(200, int(limit or 50)))
        with self._connect() as con:
            rows = con.execute(
                "SELECT * FROM writing_campaigns ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out = []
            for row in rows:
                opp_rows = con.execute(
                    "SELECT * FROM writing_opportunities WHERE campaign_id = ? ORDER BY seq ASC",
                    (row["id"],),
                ).fetchall()
                out.append(self._row_to_campaign(row, [self._row_to_opportunity(o) for o in opp_rows]))
        return out

    def get_opportunity(self, opportunity_id: str) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute("SELECT * FROM writing_opportunities WHERE id = ?", (opportunity_id,)).fetchone()
        return self._row_to_opportunity(row) if row else None

    def list_standalone_opportunities(self, *, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(200, int(limit or 50)))
        with self._connect() as con:
            rows = con.execute(
                """
                SELECT * FROM writing_opportunities
                WHERE campaign_id IS NULL
                ORDER BY created_at DESC LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [self._row_to_opportunity(r) for r in rows]

    def update_campaign_state(
        self,
        campaign_id: str,
        *,
        status: str | None = None,
        used_model_calls: int | None = None,
        pause_reason: str | None = None,
        last_error: str | None = None,
        started_at: str | None = None,
        finished_at: str | None = None,
    ) -> None:
        sets = ["updated_at = ?"]
        vals: list[Any] = [utc_now_iso()]
        if status is not None:
            sets.append("status = ?")
            vals.append(status)
        if used_model_calls is not None:
            sets.append("used_model_calls = ?")
            vals.append(int(used_model_calls))
        if pause_reason is not None:
            sets.append("pause_reason = ?")
            vals.append(pause_reason[:400])
        if last_error is not None:
            sets.append("last_error = ?")
            vals.append(last_error[:600])
        if started_at is not None:
            sets.append("started_at = COALESCE(started_at, ?)")
            vals.append(started_at)
        if finished_at is not None:
            sets.append("finished_at = ?")
            vals.append(finished_at)
        vals.append(campaign_id)
        with self._connect() as con:
            con.execute(f"UPDATE writing_campaigns SET {', '.join(sets)} WHERE id = ?", vals)
            con.commit()

    def update_opportunity_state(
        self,
        opportunity_id: str,
        *,
        status: str | None = None,
        model_calls_used: int | None = None,
        letter_ids: list[str] | None = None,
        decision_note: str | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        started_at: str | None = None,
        finished_at: str | None = None,
    ) -> None:
        sets = ["updated_at = ?"]
        vals: list[Any] = [utc_now_iso()]
        if status is not None:
            sets.append("status = ?")
            vals.append(status)
        if model_calls_used is not None:
            sets.append("model_calls_used = ?")
            vals.append(int(model_calls_used))
        if letter_ids is not None:
            sets.append("letter_ids_json = ?")
            vals.append(json.dumps(letter_ids, ensure_ascii=False))
            sets.append("letters_created_count = ?")
            vals.append(len(letter_ids))
        if decision_note is not None:
            sets.append("decision_note = ?")
            vals.append(decision_note[:400])
        if error_code is not None:
            sets.append("error_code = ?")
            vals.append(error_code[:80])
        if error_message is not None:
            sets.append("error_message = ?")
            vals.append(error_message[:600])
        if started_at is not None:
            sets.append("started_at = COALESCE(started_at, ?)")
            vals.append(started_at)
        if finished_at is not None:
            sets.append("finished_at = ?")
            vals.append(finished_at)
        vals.append(opportunity_id)
        with self._connect() as con:
            con.execute(f"UPDATE writing_opportunities SET {', '.join(sets)} WHERE id = ?", vals)
            con.commit()

    def begin_opportunity_attempt(self, opportunity_id: str) -> int:
        """原子递增执行轮次编号（attempt_count）并置为 running，防止重试撞上历史幂等键。"""
        now_iso = utc_now_iso()
        with self._connect() as con:
            con.execute(
                """
                UPDATE writing_opportunities
                SET status = 'running',
                    attempt_count = COALESCE(attempt_count, 0) + 1,
                    error_code = '',
                    error_message = '',
                    started_at = COALESCE(started_at, ?),
                    updated_at = ?
                WHERE id = ?
                """,
                (now_iso, now_iso, opportunity_id),
            )
            row = con.execute(
                "SELECT attempt_count FROM writing_opportunities WHERE id = ?",
                (opportunity_id,),
            ).fetchone()
            con.commit()
        return int(row["attempt_count"] or 1) if row else 1

    def append_opportunity_letter(self, opportunity_id: str, letter_id: str) -> list[str]:
        """增量登记已封存信件 ID（合并去重，绝不覆盖丢失先前部分投递成功的信件）。"""
        now_iso = utc_now_iso()
        with self._connect() as con:
            row = con.execute(
                "SELECT letter_ids_json FROM writing_opportunities WHERE id = ?",
                (opportunity_id,),
            ).fetchone()
            existing = _safe_json_loads(row["letter_ids_json"], []) if row else []
            merged = list(existing)
            if letter_id and letter_id not in merged:
                merged.append(letter_id)
            con.execute(
                """
                UPDATE writing_opportunities
                SET letter_ids_json = ?,
                    letters_created_count = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (json.dumps(merged, ensure_ascii=False), len(merged), now_iso, opportunity_id),
            )
            con.commit()
        return merged

    def increment_model_calls(
        self,
        opportunity_id: str,
        *,
        campaign_id: str | None = None,
        delta: int = 1,
    ) -> None:
        """每次底层模型调用后立即原子记账，确保异常或暂停绝不漏计调用预算。"""
        step = max(0, int(delta or 0))
        if step <= 0:
            return
        now_iso = utc_now_iso()
        with self._connect() as con:
            con.execute(
                """
                UPDATE writing_opportunities
                SET model_calls_used = COALESCE(model_calls_used, 0) + ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (step, now_iso, opportunity_id),
            )
            if campaign_id:
                con.execute(
                    """
                    UPDATE writing_campaigns
                    SET used_model_calls = COALESCE(used_model_calls, 0) + ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (step, now_iso, campaign_id),
                )
            con.commit()

    def recover_interrupted_campaigns(self) -> int:
        """服务启动时将意外中断的 running 活动与机会降级为 paused/pending，绝不擅自重启耗额度。"""
        now_iso = utc_now_iso()
        with self._connect() as con:
            cur = con.execute(
                """
                UPDATE writing_campaigns
                SET status = 'paused',
                    pause_reason = '服务重启已自动暂停，可手动继续',
                    updated_at = ?
                WHERE status = 'running'
                """,
                (now_iso,),
            )
            recovered = int(cur.rowcount or 0)
            con.execute(
                """
                UPDATE writing_opportunities
                SET status = 'pending',
                    error_code = '',
                    error_message = '上次执行因服务重启中断，等待重新运行',
                    updated_at = ?
                WHERE status = 'running'
                """,
                (now_iso,),
            )
            con.commit()
        return recovered

    # ── 私有会话断点（仅用于暂停后恢复，绝不对外接口暴露或导出，完成后立即清除） ──
    def save_session_checkpoint(self, opportunity_id: str, state: dict[str, Any]) -> None:
        now_iso = utc_now_iso()
        blob = json.dumps(state, ensure_ascii=False)
        with self._connect() as con:
            con.execute(
                """
                INSERT INTO writing_session_checkpoints (opportunity_id, state_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(opportunity_id) DO UPDATE SET
                    state_json = excluded.state_json,
                    updated_at = excluded.updated_at
                """,
                (opportunity_id, blob, now_iso),
            )
            con.commit()

    def load_session_checkpoint(self, opportunity_id: str) -> dict[str, Any] | None:
        with self._connect() as con:
            row = con.execute(
                "SELECT state_json, updated_at FROM writing_session_checkpoints WHERE opportunity_id = ?",
                (opportunity_id,),
            ).fetchone()
        if not row:
            return None
        parsed = _safe_json_loads(row["state_json"], {})
        if not isinstance(parsed, dict) or not parsed:
            return None
        parsed.setdefault("updated_at", row["updated_at"])
        return parsed

    def clear_session_checkpoint(self, opportunity_id: str) -> None:
        with self._connect() as con:
            con.execute(
                "DELETE FROM writing_session_checkpoints WHERE opportunity_id = ?",
                (opportunity_id,),
            )
            con.commit()
