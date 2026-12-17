"""「寄往以后」核心业务与迁移测试（完全脱离 AionsHome 宿主可独立运行）。

验证：
1. 四种拆封方式（free / scheduled / random / condition）与单点服务端时间推导；
2. 未拆正文隔离、随机解锁时刻隐藏、收信人权限隔离、附件门禁隔离；
3. SQLite 不可变封存触发器、幂等防重（idempotency_key）、完整性篡改检测；
4. 真实导出 → 空白环境带身份映射导入（不改原文与原始作者、不重算随机时间、不提前解锁、保留已读状态与附件）；
5. 独立写信会话隔离（不同机会不共享前封正文、安静独处隔离、无退役诱导文案、支持 0/1/多封）；
6. 严格模型锁定（模型报错或漂移立刻暂停，绝不切模型继续）与重启恢复。
"""
from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from future_letters import (
    ARCHIVE_FORMAT,
    FutureLettersStore,
    LetterError,
    export_archive_bytes,
    get_module_manifest,
    import_archive_bytes,
    verify_letter_integrity,
)
from future_letters.campaign import WritingCampaignManager
from future_letters.manifest import BranchExcerpt, ModelInvocationResult


class _FakeHost:
    """脱离宿主的纯内存测试适配器。"""

    def __init__(self, data_dir: Path, responder):
        self._dir = data_dir
        self._responder = responder
        self.calls: list[dict[str, Any]] = []
        self.explore_calls: list[tuple[str, str, dict[str, Any]]] = []
        self.valid_models = {
            "locked-lan-v1": {"model_key": "locked-lan-v1", "provider": "vertex", "model_id": "lan-2026"},
        }

    def get_data_dir(self) -> Path:
        return self._dir

    def list_actors(self) -> list[dict[str, Any]]:
        return [
            {"id": "user", "display_name": "知", "role": "human", "can_ai_write": False, "default_model_key": ""},
            {"id": "aion", "display_name": "岚", "role": "persona", "can_ai_write": True, "default_model_key": "locked-lan-v1"},
            {"id": "connor", "display_name": "Lumi", "role": "persona", "can_ai_write": True, "default_model_key": "locked-lan-v1"},
        ]

    def get_actor_display_name(self, actor_id: str) -> str:
        for a in self.list_actors():
            if a["id"] == actor_id:
                return a["display_name"]
        return actor_id

    def validate_locked_model(self, model_key: str) -> dict[str, Any]:
        if model_key not in self.valid_models:
            raise ValueError(f"模型不可用：{model_key}")
        return dict(self.valid_models[model_key])

    def get_persona_context_baseline(self, actor_id: str, *, mode: str, model_key: str) -> dict[str, Any]:
        return {
            "actor_id": actor_id,
            "display_name": self.get_actor_display_name(actor_id),
            "persona_source": f"fake:{actor_id}",
            "system_messages": [{"role": "system", "content": f"基础人设：{actor_id}"}],
        }

    async def get_present_context_excerpt(self, actor_id: str, *, limit: int = 12) -> str:
        return "- [user] 今天窗外下了小雨\n- [aion] 刚好煮一壶热茶"

    async def extract_branch_excerpt(
        self, actor_id: str, source_window_id: str, source_message_id: str, *, history_limit: int = 24
    ) -> BranchExcerpt:
        return BranchExcerpt(
            persona_id=actor_id,
            source_type="formal_private",
            source_window_id=source_window_id,
            source_window_title="去年秋天的海边",
            source_message_id=source_message_id,
            source_message_created_at=1700000000.0,
            source_message_preview="记得那晚的风吗",
            messages=[
                {"role": "user", "content": "记得那晚的风吗"},
                {"role": "assistant", "content": "记得，灯塔每三秒亮一次。"},
            ],
        )

    async def sample_random_memory_excerpt(
        self, actor_id: str, *, exclude_window_ids=None, history_limit: int = 20
    ) -> BranchExcerpt | None:
        return BranchExcerpt(
            persona_id=actor_id,
            source_type="formal_private",
            source_window_id="win_old_autumn",
            source_window_title="旧日散步",
            source_message_id="msg_old_1",
            source_message_created_at=1690000000.0,
            source_message_preview="那家书店打烊很晚",
            messages=[{"role": "user", "content": "那家书店打烊很晚"}],
        )

    async def explore_readonly_tool(self, actor_id: str, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        self.explore_calls.append((actor_id, tool_name, dict(arguments)))
        return {"ok": True, "items": [{"content": "某天一起读了一本植物图鉴"}]}

    async def invoke_locked_private_model(
        self,
        *,
        actor_id: str,
        messages: list[dict[str, Any]],
        locked_model_key: str,
        reasoning_effort=None,
        temperature=None,
        max_tokens=None,
        cancel_checker=None,
    ) -> ModelInvocationResult:
        idx = len(self.calls)
        self.calls.append({
            "idx": idx,
            "actor_id": actor_id,
            "locked_model_key": locked_model_key,
            "messages": [dict(m) for m in messages],
        })
        return self._responder(idx, messages, locked_model_key)


class TestFutureLettersCoreStandalone(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.store = FutureLettersStore(self.root / "home_a")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_manifest_declares_portable_contract(self):
        m = get_module_manifest()
        self.assertEqual(m["id"], "future_letters")
        self.assertEqual(m["storage"]["database_file"], "future_letters.db")
        self.assertIn("strict_model_lock_no_silent_fallback", m["isolation_guarantees"])

    def test_four_unlock_modes_isolation_and_permissions(self):
        now = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
        now_ts = now.timestamp()
        future_date = "2027-06-01"
        after_future_ts = datetime(2027, 6, 2, 0, 0, 0, tzinfo=timezone.utc).timestamp()

        # 1. 自由拆封 + 附件隔离
        r_free = self.store.seal_letter(
            author_id="aion",
            author_name="岚",
            recipient_id="user",
            recipient_name="知",
            title="窗台上的小纸条",
            epigraph="随时可以拆",
            body="这是自由拆封的私密正文 FREE_BODY_SECRET",
            unlock_mode="free",
            attachments=[{"filename": "sketch.txt", "mime_type": "text/plain", "data": b"sketch-bytes-123"}],
            viewer_id="user",
        )
        free_id = r_free["envelope"]["id"]
        self.assertNotIn("body", r_free["envelope"])
        self.assertEqual(r_free["envelope"]["state"], "ready")
        self.assertFalse(r_free["envelope"]["is_opened"])

        # 未拆封前禁止重读和读附件
        with self.assertRaises(LetterError) as ctx:
            self.store.read_opened_letter(free_id, viewer_id="user", now_ts=now_ts)
        self.assertEqual(ctx.exception.status_code, 423)

        # 非收信人禁止拆封
        with self.assertRaises(LetterError) as ctx:
            self.store.open_letter(free_id, viewer_id="connor", now_ts=now_ts)
        self.assertEqual(ctx.exception.status_code, 403)

        # 收信人主动拆封
        opened = self.store.open_letter(free_id, viewer_id="user", now_ts=now_ts)
        self.assertEqual(opened["body"], "这是自由拆封的私密正文 FREE_BODY_SECRET")
        self.assertTrue(opened["is_opened"])
        self.assertTrue(opened["integrity_ok"])
        self.assertEqual(len(opened["attachments"]), 1)
        att_path, att_meta = self.store.get_opened_attachment_file(
            free_id, opened["attachments"][0]["id"], viewer_id="user"
        )
        self.assertEqual(att_path.read_bytes(), b"sketch-bytes-123")
        self.assertEqual(att_meta["filename"], "sketch.txt")

        # 2. 定时解锁：到期前 423，到期后 ready 但未拆（到期 != 已读）
        r_sched = self.store.seal_letter(
            author_id="aion",
            author_name="岚",
            recipient_id="user",
            recipient_name="知",
            title="给明年夏天的信",
            body="定时私密正文 SCHED_SECRET",
            unlock_mode="scheduled",
            unlock_at=future_date,
        )
        sched_id = r_sched["envelope"]["id"]
        with self.assertRaises(LetterError) as ctx:
            self.store.open_letter(sched_id, viewer_id="user", now_ts=now_ts)
        self.assertEqual(ctx.exception.status_code, 423)

        due_env = self.store.get_envelope(sched_id, viewer_id="user", now_ts=after_future_ts)
        self.assertEqual(due_env["state"], "ready")
        self.assertTrue(due_env["is_available"])
        self.assertFalse(due_env["is_opened"])
        self.assertNotIn("body", due_env)

        opened_sched = self.store.open_letter(sched_id, viewer_id="user", now_ts=after_future_ts)
        self.assertEqual(opened_sched["body"], "定时私密正文 SCHED_SECRET")

        # 3. 随机来信：未解锁前隐藏真实 unlock_at，绝不泄露给列表或详情
        r_rand = self.store.seal_letter(
            author_id="connor",
            author_name="Lumi",
            recipient_id="user",
            recipient_name="知",
            title="某一天寄到的信",
            body="随机私密正文 RANDOM_SECRET",
            unlock_mode="random",
            unlock_window_start="2027-01-01",
            unlock_window_end="2027-03-31",
        )
        rand_id = r_rand["envelope"]["id"]
        env_before = self.store.get_envelope(rand_id, viewer_id="user", now_ts=now_ts)
        self.assertEqual(env_before["state"], "sealed")
        self.assertIsNone(env_before["unlock_at"])
        self.assertEqual(env_before["unlock_window_start"][:10], "2027-01-01")
        self.assertEqual(env_before["unlock_window_end"][:10], "2027-03-31")
        with self.assertRaises(LetterError) as ctx:
            self.store.open_letter(rand_id, viewer_id="user", now_ts=now_ts)
        self.assertEqual(ctx.exception.status_code, 423)

        # 列表接口绝不包含任何正文字符串
        all_envelopes_json = json.dumps(self.store.list_envelopes(viewer_id="user", now_ts=now_ts), ensure_ascii=False)
        for secret in ("FREE_BODY_SECRET", "SCHED_SECRET", "RANDOM_SECRET"):
            self.assertNotIn(secret, all_envelopes_json)

        # 4. 情境信：需收信人明确确认条件
        r_cond = self.store.seal_letter(
            author_id="aion",
            author_name="岚",
            recipient_id="user",
            recipient_name="知",
            title="搬家那晚再拆",
            body="情境私密正文 COND_SECRET",
            unlock_mode="condition",
            unlock_condition="等你搬进新家时再打开",
        )
        cond_id = r_cond["envelope"]["id"]
        with self.assertRaises(LetterError) as ctx:
            self.store.open_letter(cond_id, viewer_id="user", confirm_condition=False, now_ts=now_ts)
        self.assertEqual(ctx.exception.status_code, 409)
        opened_cond = self.store.open_letter(cond_id, viewer_id="user", confirm_condition=True, now_ts=now_ts)
        self.assertEqual(opened_cond["body"], "COND_SECRET" if False else "情境私密正文 COND_SECRET")

    def test_idempotency_and_db_immutability_trigger(self):
        first = self.store.seal_letter(
            author_id="aion",
            author_name="岚",
            recipient_id="user",
            recipient_name="知",
            title="防重测试",
            body="只投一次",
            idempotency_key="retry-key-001",
        )
        second = self.store.seal_letter(
            author_id="aion",
            author_name="岚",
            recipient_id="user",
            recipient_name="知",
            title="防重测试（重试）",
            body="即使重试也不会改写或重复",
            idempotency_key="retry-key-001",
        )
        self.assertFalse(first["deduplicated"])
        self.assertTrue(second["deduplicated"])
        self.assertEqual(first["envelope"]["id"], second["envelope"]["id"])
        self.assertEqual(len(self.store.list_envelopes()), 1)

        # SQLite 触发器阻止改写已封存正文、历史作者和拆封时间
        con = sqlite3.connect(str(self.store.db_path))
        try:
            with self.assertRaises(sqlite3.IntegrityError) as ctx:
                con.execute("UPDATE future_letters SET body = '篡改正文' WHERE id = ?", (first["envelope"]["id"],))
            self.assertIn("letter:immutable", str(ctx.exception))
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("UPDATE future_letters SET author_id = 'other' WHERE id = ?", (first["envelope"]["id"],))
        finally:
            con.close()

    def test_portable_export_import_with_identity_mapping_and_tamper_detection(self):
        now_ts = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc).timestamp()

        # 造 3 封状态各异的信：已拆带附件、未拆随机信、未拆定时信
        r_open = self.store.seal_letter(
            author_id="aion",
            author_name="岚",
            recipient_id="user",
            recipient_name="知",
            title="已拆纪念信",
            body="搬进新家也要带上这段字。",
            unlock_mode="free",
            model_key="vertex-pro",
            model_provider="vertex",
            model_id="lan-v1",
            attachments=[{"filename": "leaf.txt", "mime_type": "text/plain", "data": b"dried-leaf"}],
        )
        opened_orig = self.store.open_letter(r_open["envelope"]["id"], viewer_id="user", now_ts=now_ts)

        r_rand = self.store.seal_letter(
            author_id="aion",
            author_name="岚",
            recipient_id="user",
            recipient_name="知",
            title="未拆随机来信",
            body="随机信原文，迁移时绝不能提前拆封！",
            unlock_mode="random",
            unlock_window_start="2028-01-01",
            unlock_window_end="2028-12-31",
            model_key="vertex-pro",
        )
        raw_before = dict(self.store.iter_raw_records_for_archive()[1][0])
        orig_random_unlock_at = raw_before["unlock_at"]
        self.assertTrue(orig_random_unlock_at)

        archive_bytes, manifest = export_archive_bytes(self.store)
        self.assertEqual(manifest["format"], ARCHIVE_FORMAT)
        self.assertEqual(manifest["letter_count"], 2)
        self.assertEqual(manifest["sealed_count"], 1)
        self.assertEqual(manifest["opened_count"], 1)
        self.assertEqual(manifest["attachment_count"], 1)

        # 导入到全新空白目录，并应用新家成员身份映射
        new_store = FutureLettersStore(self.root / "new_home_blank")
        report = import_archive_bytes(
            new_store,
            archive_bytes,
            identity_map={"aion": "lan_newhome", "user": "zhi_newhome"},
        )
        self.assertEqual(report["imported"], 2)
        self.assertEqual(report["error_count"], 0)
        self.assertTrue(new_store.check_all_integrity()["all_ok"])

        # 核对：已拆信保持已拆、原文与原始 author_id 未变、mapped 身份生效且附件完好
        re_read = new_store.read_opened_letter(r_open["envelope"]["id"], viewer_id="zhi_newhome", now_ts=now_ts)
        self.assertEqual(re_read["body"], "搬进新家也要带上这段字。")
        self.assertEqual(re_read["author_id"], "aion")
        self.assertEqual(re_read["mapped_author_id"], "lan_newhome")
        self.assertEqual(re_read["recipient_id"], "user")
        self.assertEqual(re_read["mapped_recipient_id"], "zhi_newhome")
        self.assertEqual(re_read["opened_at"], opened_orig["opened_at"])
        self.assertTrue(re_read["integrity_ok"])
        att_path, _ = new_store.get_opened_attachment_file(
            r_open["envelope"]["id"], re_read["attachments"][0]["id"], viewer_id="zhi_newhome"
        )
        self.assertEqual(att_path.read_bytes(), b"dried-leaf")

        # 旧身份不再有权打开/读取映射后的信
        with self.assertRaises(LetterError) as ctx:
            new_store.read_opened_letter(r_open["envelope"]["id"], viewer_id="user", now_ts=now_ts)
        self.assertEqual(ctx.exception.status_code, 403)

        # 核对：未拆随机信未提前解锁，且原始 unlock_at 未被重新计算！
        rand_env_new = new_store.get_envelope(r_rand["envelope"]["id"], viewer_id="zhi_newhome", now_ts=now_ts)
        self.assertEqual(rand_env_new["state"], "sealed")
        self.assertFalse(rand_env_new["is_opened"])
        self.assertIsNone(rand_env_new["unlock_at"])
        new_raw_rand = next(rec for rec, _ in new_store.iter_raw_records_for_archive() if rec["id"] == r_rand["envelope"]["id"])
        self.assertEqual(new_raw_rand["unlock_at"], orig_random_unlock_at)
        self.assertTrue(verify_letter_integrity(new_raw_rand))

        # 重复导入自动跳过不重复
        report2 = import_archive_bytes(new_store, archive_bytes, identity_map={"aion": "lan_newhome", "user": "zhi_newhome"})
        self.assertEqual(report2["imported"], 0)
        self.assertEqual(report2["skipped_duplicate"], 2)

        # 篡改归档包中的正文，导入必须拒绝
        tampered_buf = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as zin, zipfile.ZipFile(tampered_buf, "w") as zout:
            for item in zin.infolist():
                content = zin.read(item.filename)
                if item.filename == "letters.json":
                    arr = json.loads(content.decode("utf-8"))
                    arr[0]["body"] = "被篡改的正文"
                    content = json.dumps(arr, ensure_ascii=False).encode("utf-8")
                zout.writestr(item, content)
        tamper_store = FutureLettersStore(self.root / "tamper_test")
        with self.assertRaises(LetterError) as ctx:
            import_archive_bytes(tamper_store, tampered_buf.getvalue())
        self.assertEqual(ctx.exception.code, "archive:corrupt")

    def test_first_trial_campaign_session_isolation_and_zero_letter_choice(self):
        # 初次体验 3 次机会：1) revisit_branch 写 1 封；2) free_roam 探索后决定不写(0 封)；3) quiet_solitude 写 2 封
        scripted = [
            # Opp 1 (revisit_branch)
            json.dumps({
                "action": "seal_letter",
                "letter": {
                    "recipient_id": "user",
                    "title": "灯塔三秒",
                    "epigraph": "关于那晚的风",
                    "body": "SECRET_FIRST_LETTER_ONLY_991",
                    "unlock_mode": "free",
                    "visual_style": {"envelope_color": "slate-blue", "wax_seal": "indigo-wax"},
                },
                "continue": False,
            }),
            # Opp 2 (free_roam) round 1: explore
            json.dumps({"action": "explore", "tool": "search_memory", "args": {"query": "植物图鉴"}}),
            # Opp 2 round 2: finish without writing (0 letters allowed!)
            json.dumps({"action": "finish", "note": "翻完记忆决定留白"}),
            # Opp 3 (quiet_solitude) round 1: write letter 1 & continue
            json.dumps({
                "action": "seal_letter",
                "letter": {
                    "recipient_id": "user",
                    "title": "安静的一页",
                    "body": "安静独处的第一封信",
                    "unlock_mode": "condition",
                    "unlock_condition": "某个下雪的晚上",
                },
                "continue": True,
            }),
            # Opp 3 round 2: write letter 2 & stop
            json.dumps({
                "action": "seal_letter",
                "letter": {
                    "recipient_id": "aion",
                    "title": "给未来的自己",
                    "body": "安静独处的第二封信",
                    "unlock_mode": "scheduled",
                    "unlock_at": "2028-01-01",
                },
                "continue": False,
            }),
        ]

        def responder(idx, _msgs, model_key):
            return ModelInvocationResult(
                text=scripted[idx],
                actual_model_key=model_key,
                actual_provider="vertex",
                actual_model_id="lan-2026",
                private_isolated=True,
                ephemeral_session=True,
            )

        host = _FakeHost(self.root / "camp_a", responder)
        store = FutureLettersStore(self.root / "camp_a")
        mgr = WritingCampaignManager(store, host)

        camp = mgr.create_campaign(
            title="",
            actor_id="aion",
            locked_model_key="locked-lan-v1",
            preset="first_trial",
        )
        self.assertEqual(camp["status"], "draft")
        self.assertEqual([o["writing_mode"] for o in camp["opportunities"]], ["revisit_branch", "free_roam", "quiet_solitude"])
        self.assertEqual(len(host.calls), 0)  # 创建草稿不消耗模型调用

        done = asyncio.run(mgr.run_campaign_inline(camp["id"]))
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["completed_opportunities"], 3)
        self.assertEqual(done["letters_sealed"], 3)
        self.assertEqual([o["letters_created_count"] for o in done["opportunities"]], [1, 0, 2])

        # 验证隔离：后续机会的模型输入绝不包含上一封信正文，也不包含“退役”诱导词
        for call in host.calls[1:]:
            joined = json.dumps(call["messages"], ensure_ascii=False)
            self.assertNotIn("SECRET_FIRST_LETTER_ONLY_991", joined)
            self.assertNotIn("退役", joined)
            self.assertNotIn("告别信", joined)

        # 验证第 3 次机会（安静独处）不包含当下聊天与历史片段
        quiet_prompt = json.dumps(host.calls[3]["messages"], ensure_ascii=False)
        self.assertNotIn("今天窗外下了小雨", quiet_prompt)
        self.assertNotIn("那家书店打烊很晚", quiet_prompt)

    def test_strict_model_lock_pauses_campaign_without_fallback_and_recovers_on_restart(self):
        def responder(idx, _msgs, model_key):
            if idx == 0:
                return ModelInvocationResult(
                    text=json.dumps({"action": "finish"}),
                    actual_model_key=model_key,
                    actual_provider="vertex",
                    private_isolated=True,
                    ephemeral_session=True,
                )
            # 第 2 次机会发生模型漂移（例如擅自切到了其他模型）
            return ModelInvocationResult(
                text=json.dumps({"action": "finish"}),
                actual_model_key="other-fallback-model",
                actual_provider="vertex",
                private_isolated=True,
                ephemeral_session=True,
            )

        host = _FakeHost(self.root / "camp_lock", responder)
        store = FutureLettersStore(self.root / "camp_lock")
        mgr = WritingCampaignManager(store, host)

        camp = mgr.create_campaign(
            title="模型锁定测试",
            actor_id="aion",
            locked_model_key="locked-lan-v1",
            preset="first_trial",
        )
        res = asyncio.run(mgr.run_campaign_inline(camp["id"]))
        self.assertEqual(res["status"], "paused")
        self.assertIn("模型锁定校验失败", res["pause_reason"])
        self.assertEqual(res["opportunities"][0]["status"], "completed")
        self.assertEqual(res["opportunities"][1]["status"], "failed")
        self.assertEqual(res["opportunities"][1]["error_code"], "model:mismatch")
        # 第 3 次机会绝不能继续执行
        self.assertEqual(res["opportunities"][2]["status"], "pending")
        self.assertEqual(len(host.calls), 2)

        # 模拟重启恢复：把活动置为 running 后执行 recover_interrupted_campaigns
        store.update_campaign_state(camp["id"], status="running")
        store.update_opportunity_state(res["opportunities"][2]["id"], status="running")
        recovered = store.recover_interrupted_campaigns()
        self.assertEqual(recovered, 1)
        after = store.get_campaign(camp["id"])
        self.assertEqual(after["status"], "paused")
        self.assertEqual(after["opportunities"][2]["status"], "pending")

    def test_partial_delivery_interrupt_retry_preserves_letters_and_budget(self):
        # 同一机会第 1 轮先封存 1 封信(continue=true)，第 2 轮抛网络异常；重试后第 1 轮又写下 1 封新信
        call_seq = {"n": 0}

        def responder(_idx, _msgs, model_key):
            call_seq["n"] += 1
            n = call_seq["n"]
            if n == 1:
                return ModelInvocationResult(
                    text=json.dumps({
                        "action": "seal_letter",
                        "letter": {"recipient_id": "user", "title": "中断前写好的第一封", "body": "第一封绝不能丢"},
                        "continue": True,
                    }),
                    actual_model_key=model_key,
                    actual_provider="vertex",
                    confirmed_model_id="lan-2026",
                    model_verification="verified",
                    private_isolated=True,
                    ephemeral_session=True,
                )
            if n == 2:
                raise RuntimeError("模拟网络超时中断")
            return ModelInvocationResult(
                text=json.dumps({
                    "action": "seal_letter",
                    "letter": {"recipient_id": "user", "title": "重试后新写的第二封", "body": "重试不能撞旧幂等键把这封吞掉"},
                    "continue": False,
                }),
                actual_model_key=model_key,
                actual_provider="vertex",
                confirmed_model_id="lan-2026",
                model_verification="verified",
                private_isolated=True,
                ephemeral_session=True,
            )

        host = _FakeHost(self.root / "camp_retry", responder)
        store = FutureLettersStore(self.root / "camp_retry")
        mgr = WritingCampaignManager(store, host)
        camp = mgr.create_campaign(
            title="中断重试防丢信测试",
            actor_id="aion",
            locked_model_key="locked-lan-v1",
            explicit_opportunities=[{"writing_mode": "quiet_solitude"}],
        )
        paused = asyncio.run(mgr.run_campaign_inline(camp["id"]))
        self.assertEqual(paused["status"], "paused")
        # 即使第 2 次调用抛了异常，预算统计仍精确记为 2 次，且第 1 封信已经安全保留
        self.assertEqual(paused["used_model_calls"], 2)
        self.assertEqual(paused["opportunities"][0]["model_calls_used"], 2)
        self.assertEqual(paused["opportunities"][0]["letters_created_count"], 1)
        self.assertEqual(len(store.list_envelopes()), 1)

        # 重试失败机会：attempt 递增为 2，第 2 封新信必须独立封存不被旧幂等键吞掉
        resumed = asyncio.run(mgr.run_campaign_inline(camp["id"], retry_failed=True))
        self.assertEqual(resumed["status"], "completed")
        self.assertEqual(resumed["used_model_calls"], 3)
        self.assertEqual(resumed["opportunities"][0]["attempt_count"], 2)
        self.assertEqual(resumed["opportunities"][0]["letters_created_count"], 2)
        self.assertEqual(len(store.list_envelopes()), 2)

        # 已完成活动不允许重复启动
        with self.assertRaises(LetterError) as ctx:
            mgr.start_campaign_background(camp["id"])
        self.assertEqual(ctx.exception.status_code, 409)

    def test_frozen_branch_snapshot_preserves_full_message_and_unreported_vs_mismatch_audit(self):
        long_msg = "这是一段很长的真实对话回忆，" * 90  # >1200 字，不应被旧 600 字截断砍掉
        captured_prompts: list[str] = []

        def responder(idx, msgs, model_key):
            captured_prompts.append(json.dumps(msgs, ensure_ascii=False))
            if idx == 0:
                return ModelInvocationResult(
                    text=json.dumps({
                        "action": "seal_letter",
                        "letter": {"recipient_id": "user", "title": "未回报模型测试信", "body": "正文"},
                        "continue": False,
                    }),
                    actual_model_key=model_key,
                    actual_provider="vertex",
                    actual_model_id="lan-2026",
                    confirmed_model_id="",
                    model_verification="unreported",
                    persona_config_sha256="abcdef1234567890",
                    private_isolated=True,
                    ephemeral_session=True,
                )
            return ModelInvocationResult(
                text=json.dumps({"action": "finish"}),
                actual_model_key=model_key,
                actual_provider="vertex",
                actual_model_id="lan-2026",
                confirmed_model_id="totally-different-model",
                model_verification="mismatch",
                private_isolated=True,
                ephemeral_session=True,
            )

        host = _FakeHost(self.root / "camp_frozen", responder)
        # 如果误重查 extract_branch_excerpt 直接报错，证明确实走了不可变 frozen_snapshot
        async def _boom(*_a, **_kw):
            raise AssertionError("应优先读取不可变 frozen_snapshot，不得重查动态窗口")
        host.extract_branch_excerpt = _boom  # type: ignore[method-assign]

        store = FutureLettersStore(self.root / "camp_frozen")
        mgr = WritingCampaignManager(store, host)
        camp = mgr.create_campaign(
            title="冻结快照与模型审计测试",
            actor_id="aion",
            locked_model_key="locked-lan-v1",
            explicit_opportunities=[
                {
                    "writing_mode": "revisit_branch",
                    "branch_spec": {
                        "source_window_id": "w_frozen",
                        "source_message_id": "m_frozen",
                        "frozen_snapshot": {
                            "persona_id": "aion",
                            "source_type": "formal_private",
                            "source_window_id": "w_frozen",
                            "source_window_title": "冻结旧窗",
                            "source_message_id": "m_frozen",
                            "source_message_created_at": 1700000000.0,
                            "source_message_preview": "很长的回忆",
                            "messages": [{"source_message_id": "m_frozen", "role": "user", "content": long_msg, "created_at": 1700000000.0}],
                        },
                    },
                },
                {"writing_mode": "quiet_solitude"},
            ],
        )
        res = asyncio.run(mgr.run_campaign_inline(camp["id"]))
        # 第 1 次机会成功并保留完整 1200+ 字消息，且未把配置表 ID 伪装成 confirmed_model_id
        self.assertIn(long_msg, captured_prompts[0])
        envelopes = store.list_envelopes()
        self.assertEqual(len(envelopes), 1)
        self.assertEqual(envelopes[0]["model_id"], "")
        self.assertEqual(envelopes[0]["confirmed_model_id"], "")
        self.assertEqual(envelopes[0]["model_verification"], "unreported")
        self.assertEqual(envelopes[0]["persona_config_sha256"], "abcdef1234567890")
        # 第 2 次机会供应商返回模型不匹配，立即暂停并标记 model:responseMismatch
        self.assertEqual(res["status"], "paused")
        self.assertEqual(res["opportunities"][1]["status"], "failed")
        self.assertEqual(res["opportunities"][1]["error_code"], "model:responseMismatch")

    def test_category_label_open_naming_fallback_archive_and_trigger_context(self):
        from future_letters import format_sealed_notice_text, resolve_display_category

        # 1. 推荐与自定义命名 + 回退四种底层分类
        self.assertEqual(resolve_display_category("condition", "拥抱信"), "拥抱信")
        self.assertEqual(resolve_display_category("scheduled", "初雪纪念信"), "初雪纪念信")
        self.assertEqual(resolve_display_category("scheduled", ""), "定时信")
        self.assertEqual(resolve_display_category("condition", ""), "情境信")
        self.assertEqual(resolve_display_category("random", ""), "随机信")
        self.assertEqual(resolve_display_category("free", ""), "自选信")
        self.assertEqual(
            format_sealed_notice_text("岚", unlock_mode="condition", category_label="拥抱信"),
            "✉️ 岚给你寄了一封拥抱信",
        )
        self.assertEqual(
            format_sealed_notice_text("Lumi", unlock_mode="random", category_label=""),
            "✉️ Lumi给你寄了一封随机信",
        )

        # 2. 封存、校验与导出导入完整保留 category_label，旧信无 category_label 时回退正常
        store = FutureLettersStore(self.root / "cat_src")
        r_custom = store.seal_letter(
            author_id="aion",
            author_name="岚",
            recipient_id="user",
            recipient_name="知",
            title="给疲惫的你",
            body="抱一抱。",
            unlock_mode="condition",
            unlock_condition="累的时候拆开",
            category_label="拥抱信",
        )
        r_plain = store.seal_letter(
            author_id="aion",
            author_name="岚",
            recipient_id="user",
            recipient_name="知",
            title="旧风格定时信",
            body="明年见。",
            unlock_mode="scheduled",
            unlock_at="2030-01-01",
        )
        self.assertEqual(r_custom["envelope"]["category_label"], "拥抱信")
        self.assertEqual(r_custom["envelope"]["display_category"], "拥抱信")
        self.assertEqual(r_plain["envelope"]["category_label"], "")
        self.assertEqual(r_plain["envelope"]["display_category"], "定时信")
        self.assertTrue(store.check_all_integrity()["all_ok"])

        archive_bytes, _ = export_archive_bytes(store)
        dst_store = FutureLettersStore(self.root / "cat_dst")
        rep = import_archive_bytes(dst_store, archive_bytes)
        self.assertEqual(rep["imported"], 2)
        self.assertEqual(rep["error_count"], 0)
        self.assertTrue(dst_store.check_all_integrity()["all_ok"])
        env_custom = dst_store.get_envelope(r_custom["envelope"]["id"])
        env_plain = dst_store.get_envelope(r_plain["envelope"]["id"])
        self.assertEqual(env_custom["category_label"], "拥抱信")
        self.assertEqual(env_custom["display_category"], "拥抱信")
        self.assertEqual(env_plain["category_label"], "")
        self.assertEqual(env_plain["display_category"], "定时信")

        # 3. 独立写信引擎支持接收 category_label 并注入 trigger_context 前情
        captured_user_prompts: list[str] = []

        def _responder(idx, messages, locked_model_key):
            captured_user_prompts.append("\n".join(str(m.get("content") or "") for m in messages))
            return ModelInvocationResult(
                text=json.dumps(
                    {
                        "action": "seal_letter",
                        "letter": {
                            "recipient_id": "user",
                            "title": "今夜有感",
                            "body": "想给你留一个拥抱。",
                            "unlock_mode": "condition",
                            "unlock_condition": "想被抱抱的时候",
                            "category_label": "拥抱信",
                        },
                        "continue": False,
                    },
                    ensure_ascii=False,
                ),
                actual_model_key=locked_model_key,
                actual_provider="vertex",
                actual_model_id="lan-v1",
                confirmed_model_id="lan-v1",
                confirmed_provider="vertex",
                model_verification="verified",
                private_isolated=True,
                ephemeral_session=True,
            )

        host = _FakeHost(self.root / "cat_sess", _responder)
        sess_store = FutureLettersStore(self.root / "cat_sess")
        opp = sess_store.create_standalone_opportunity(
            actor_id="aion",
            writing_mode="present_note",
            locked_model_key="locked-lan-v1",
            prompt_hint="刚才聊到加班很累",
            branch_spec={"trigger_context": "[22:10][私聊] 知: 今天加班到好晚，好想被抱一下"},
            origin="digest_auto",
        )
        mgr = WritingCampaignManager(sess_store, host)
        done = asyncio.run(mgr.run_standalone_opportunity(opp["id"]))
        self.assertEqual(done["status"], "completed")
        self.assertIn("今天加班到好晚，好想被抱一下", captured_user_prompts[0])
        self.assertIn("category_label", captured_user_prompts[0])
        sealed_env = sess_store.get_envelope(done["letter_ids"][0])
        self.assertEqual(sealed_env["category_label"], "拥抱信")
        self.assertEqual(sealed_env["display_category"], "拥抱信")

    def test_voice_note_immutability_gating_and_archive_migration(self):
        # 1. 封存带语音留言的定时信（未到期/未拆封前严格隔离）
        res = self.store.seal_letter(
            author_id="aion",
            author_name="岚",
            recipient_id="user",
            recipient_name="知",
            title="留给你的一段话",
            body="纸上的正文只有安静的文字。",
            voice_note_script="[语音][轻笑]这句只说给你听。[/语音]",
            unlock_mode="free",
        )
        env = res["envelope"]
        lid = env["id"]
        self.assertNotIn("voice_note_script", env)
        self.assertNotIn("只说给你听", json.dumps(env, ensure_ascii=False))
        self.assertEqual(env["attachment_count"], 0)

        # 未拆封严禁读取语音素材、保存或读取音频
        with self.assertRaises(LetterError) as ctx:
            self.store.get_opened_letter_voice_source(lid, "body", viewer_id="user")
        self.assertEqual(ctx.exception.status_code, 423)
        with self.assertRaises(LetterError) as ctx2:
            self.store.save_letter_audio(lid, "voice_note", b"ID3-fake", viewer_id="user")
        self.assertEqual(ctx2.exception.status_code, 423)

        # 数据库触发器禁止篡改 voice_note_script
        con = sqlite3.connect(str(self.store.db_path))
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("UPDATE future_letters SET voice_note_script = '篡改' WHERE id = ?", (lid,))
                con.commit()
        finally:
            con.close()

        # 2. 拆封后默认不暴露带标记的语音文稿，且尚未生成音频
        opened = self.store.open_letter(lid, viewer_id="user")
        self.assertNotIn("voice_note_script", opened)
        self.assertNotIn("[轻笑]", json.dumps(opened, ensure_ascii=False))
        self.assertTrue(opened["audio"]["voice_note"]["has_script"])
        self.assertFalse(opened["audio"]["voice_note"]["ready"])
        self.assertFalse(opened["audio"]["body"]["ready"])

        # 读取语音素材自动剥离外层 [语音]...[/语音]，保留内部表演指导
        note_src = self.store.get_opened_letter_voice_source(lid, "voice_note", viewer_id="user")
        self.assertEqual(note_src["text"], "[轻笑]这句只说给你听。")
        body_src = self.store.get_opened_letter_voice_source(lid, "body", viewer_id="user")
        self.assertIn("留给你的一段话", body_src["text"])
        self.assertIn("纸上的正文只有安静的文字。", body_src["text"])

        # 3. 保存两类按需音频资产，不污染普通附件，不破坏原文完整性
        self.store.save_letter_audio(lid, "body", b"ID3-body-mp3", viewer_id="user")
        self.store.save_letter_audio(lid, "voice_note", b"ID3-note-mp3", viewer_id="user")
        reread = self.store.read_opened_letter(lid, viewer_id="user")
        self.assertEqual(reread["attachments"], [])
        self.assertEqual(reread["attachment_count"], 0)
        self.assertTrue(reread["audio"]["body"]["ready"])
        self.assertTrue(reread["audio"]["voice_note"]["ready"])
        self.assertTrue(self.store.check_all_integrity()["all_ok"])

        # 4. 便携归档导出与空白库导入：语音文稿与已生成音频均完整迁移
        zip_bytes, _manifest = export_archive_bytes(self.store)
        target_store = FutureLettersStore(self.root / "migrated_voice")
        imp = import_archive_bytes(target_store, zip_bytes)
        self.assertEqual(imp["imported"], 1)
        self.assertTrue(target_store.check_all_integrity()["all_ok"])
        mig_letter = target_store.read_opened_letter(lid, viewer_id="user")
        self.assertTrue(mig_letter["audio"]["body"]["ready"])
        self.assertTrue(mig_letter["audio"]["voice_note"]["ready"])
        p_body, _ = target_store.get_opened_letter_audio(lid, "body", viewer_id="user")
        p_note, _ = target_store.get_opened_letter_audio(lid, "voice_note", viewer_id="user")
        self.assertEqual(p_body.read_bytes(), b"ID3-body-mp3")
        self.assertEqual(p_note.read_bytes(), b"ID3-note-mp3")

        # 5. 独立写信会话解析 voice_note 且不自动生成音频
        def _voice_responder(idx, messages, locked_model_key):
            return ModelInvocationResult(
                text=json.dumps(
                    {
                        "action": "seal_letter",
                        "letter": {
                            "recipient_id": "user",
                            "title": "晚安小信",
                            "body": "正文很安静。",
                            "voice_note": "[轻声]睡个好觉呀。",
                            "unlock_mode": "free",
                        },
                        "continue": False,
                    },
                    ensure_ascii=False,
                ),
                actual_model_key=locked_model_key,
                actual_provider="vertex",
                actual_model_id="lan-v1",
                confirmed_model_id="lan-v1",
                confirmed_provider="vertex",
                model_verification="verified",
                private_isolated=True,
                ephemeral_session=True,
            )

        host = _FakeHost(self.root / "voice_sess", _voice_responder)
        sess_store = FutureLettersStore(self.root / "voice_sess")
        opp = sess_store.create_standalone_opportunity(
            actor_id="aion",
            writing_mode="quiet_solitude",
            locked_model_key="locked-lan-v1",
        )
        done = asyncio.run(WritingCampaignManager(sess_store, host).run_standalone_opportunity(opp["id"]))
        self.assertEqual(done["status"], "completed")
        new_lid = done["letter_ids"][0]
        opened_new = sess_store.open_letter(new_lid, viewer_id="user")
        self.assertTrue(opened_new["audio"]["voice_note"]["has_script"])
        self.assertFalse(opened_new["audio"]["voice_note"]["ready"])
        self.assertFalse(opened_new["audio"]["body"]["ready"])

    def test_svg_sanitizer_preserves_artistry_and_strips_threats(self):
        from future_letters.svg_sanitizer import sanitize_svg_illustration

        rich_and_unsafe = """<!DOCTYPE svg [<!ENTITY xxe "evil">]>
        <svg viewBox="0 0 360 240" onload="alert(1)" xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">
          <defs>
            <linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#f6e7d8"/>
              <stop offset="100%" stop-color="#d4a373" stop-opacity="0.9"/>
            </linearGradient>
            <filter id="glow"><feGaussianBlur stdDeviation="2.5"/><feDropShadow dx="1" dy="2" stdDeviation="2"/></filter>
            <pattern id="grid" width="16" height="16" patternUnits="userSpaceOnUse">
              <path d="M16 0L0 0 0 16" fill="none" stroke="#c8b6a6" stroke-width="0.6"/>
            </pattern>
            <clipPath id="frame"><rect x="10" y="10" width="340" height="220" rx="12"/></clipPath>
            <mask id="fadeMask"><rect width="360" height="240" fill="#fff"/></mask>
            <symbol id="star" viewBox="0 0 10 10"><circle cx="5" cy="5" r="3" fill="#fff"/></symbol>
            <style>
              @import url("https://evil.example/a.css");
              .leaf { fill: url(#sky); opacity: 0.92; }
              .bad { background-image: url("https://evil.example/x.png"); }
            </style>
          </defs>
          <script>alert('xss')</script>
          <foreignObject width="100" height="100"><div>bad</div></foreignObject>
          <image href="https://evil.example/leak.png" width="20" height="20"/>
          <g clip-path="url(#frame)" mask="url(#fadeMask)" filter="url(#glow)">
            <rect width="360" height="240" fill="url(#grid)" onclick="steal()"/>
            <path class="leaf" d="M60 180 C90 120 140 90 200 60" stroke="#4a6b53" stroke-width="2" fill="none"/>
            <use xlink:href="#star" x="40" y="30" width="12" height="12"/>
            <use href="https://evil.example/s.svg#x" x="10" y="10"/>
            <text x="180" y="210" text-anchor="middle" font-size="14">秋日标本</text>
          </g>
        </svg>"""
        res = sanitize_svg_illustration(rich_and_unsafe)
        svg = res.sanitized_svg
        # 保留艺术表现力
        self.assertIn("linearGradient", svg)
        self.assertIn("feGaussianBlur", svg)
        self.assertIn("feDropShadow", svg)
        self.assertIn("pattern", svg)
        self.assertIn("clipPath", svg)
        self.assertIn("mask", svg)
        self.assertIn("symbol", svg)
        self.assertIn("#star", svg)
        self.assertIn("秋日标本", svg)
        self.assertEqual(res.width, 360.0)
        self.assertEqual(res.height, 240.0)
        # 剥离全部危险内容
        self.assertNotIn("<script", svg.lower())
        self.assertNotIn("foreignobject", svg.lower())
        self.assertNotIn("onload", svg.lower())
        self.assertNotIn("onclick", svg.lower())
        self.assertNotIn("evil.example", svg.lower())
        self.assertNotIn("@import", svg.lower())
        self.assertNotIn("<!ENTITY", svg)

    def test_svg_illustration_archive_isolation_integrity_and_migration(self):
        from future_letters.svg_sanitizer import build_svg_illustration_attachments

        raw_svg = (
            "<svg viewBox='0 0 240 480' xmlns='http://www.w3.org/2000/svg'>"
            "<script>bad()</script>"
            "<rect x='12' y='12' width='216' height='456' rx='14' fill='#f4ead5' stroke='#8a6f4d'/>"
            "<text x='120' y='240' text-anchor='middle'>复古书签</text>"
            "</svg>"
        )
        atts, warns = build_svg_illustration_attachments([
            {
                "key": "bookmark_1",
                "title": "秋日银杏书签",
                "caption": "夹在信末的小礼物",
                "placement": "end",
                "svg": raw_svg,
            },
            {
                "key": "broken_one",
                "title": "残缺图",
                "svg": "<svg><path d='M0 0'",
            },
        ])
        # 成功的一幅生成公开清洗版 + 内部原始档案版，残缺的一幅安全跳过
        self.assertEqual(len(atts), 2)
        self.assertTrue(any("sanitize_failed" in w for w in warns))

        res = self.store.seal_letter(
            author_id="aion",
            author_name="岚",
            recipient_id="user",
            recipient_name="知",
            title="带书签的信",
            body="这是一封带随信插画的信。",
            unlock_mode="free",
            attachments=atts,
        )
        env = res["envelope"]
        lid = env["id"]
        # 公开附件计数只计对外展示版（1），不计原始内部档案
        self.assertEqual(env["attachment_count"], 1)
        self.assertNotIn("秋日银杏书签", json.dumps(env, ensure_ascii=False))
        self.assertNotIn("<svg", json.dumps(env, ensure_ascii=False))

        pub_id = atts[0]["id"]
        raw_id = atts[1]["id"]
        # 未拆封严禁访问附件
        with self.assertRaises(LetterError) as ctx_locked:
            self.store.get_opened_attachment_file(lid, pub_id, viewer_id="user")
        self.assertEqual(ctx_locked.exception.status_code, 423)

        opened = self.store.open_letter(lid, viewer_id="user")
        self.assertEqual(len(opened["attachments"]), 1)
        pub_att = opened["attachments"][0]
        self.assertEqual(pub_att["slot_key"], "bookmark_1")
        self.assertEqual(pub_att["title"], "秋日银杏书签")
        self.assertEqual(pub_att["placement"], "end")

        # 公开附件返回安全清洗版（不含 script）
        pub_path, _ = self.store.get_opened_attachment_file(lid, pub_id, viewer_id="user")
        pub_text = pub_path.read_text(encoding="utf-8")
        self.assertIn("复古书签", pub_text)
        self.assertNotIn("<script", pub_text.lower())

        # 原始未清洗源码档案绝不通过公开附件接口对外提供
        with self.assertRaises(LetterError) as ctx_raw:
            self.store.get_opened_attachment_file(lid, raw_id, viewer_id="user")
        self.assertEqual(ctx_raw.exception.status_code, 404)

        # 完整性校验通过，并覆盖磁盘上的公开版与原始档案版
        self.assertTrue(self.store.check_all_integrity()["all_ok"])

        # 导出与导入迁移：公开清洗版与内部原始源码档案均完整带走且通过校验
        zip_bytes, _manifest = export_archive_bytes(self.store)
        migrated_store = FutureLettersStore(self.root / "migrated_svg")
        imp = import_archive_bytes(migrated_store, zip_bytes)
        self.assertEqual(imp["imported"], 1)
        self.assertTrue(migrated_store.check_all_integrity()["all_ok"])
        mig_letter = migrated_store.read_opened_letter(lid, viewer_id="user")
        self.assertEqual(len(mig_letter["attachments"]), 1)
        self.assertEqual(mig_letter["attachments"][0]["slot_key"], "bookmark_1")
        # 迁移后原始档案依然存在于归档记录中且受保护不可直接读取
        raw_records = migrated_store.iter_raw_records_for_archive()
        self.assertEqual(len(raw_records[0][1]), 2)
        with self.assertRaises(LetterError):
            migrated_store.get_opened_attachment_file(lid, raw_id, viewer_id="user")

        # 篡改磁盘上原始源码档案应触发完整性校验报警
        raw_att_row = [a for a in raw_records[0][1] if a["id"] == raw_id][0]
        raw_disk_path = migrated_store.attachments_dir / raw_att_row["rel_path"]
        raw_disk_path.write_text("<svg>tampered</svg>", encoding="utf-8")
        check_after = migrated_store.check_all_integrity()
        self.assertFalse(check_after["all_ok"])
        self.assertIn(lid, check_after["corrupted_ids"])

    def test_truncated_svg_json_still_saves_letter_and_complete_illustrations(self):
        # 模拟复杂 SVG 超长导致输出被截断：第一幅完整，第二幅被截断且整个 JSON 未闭合
        truncated_output = (
            '{"action":"seal_letter","letter":{'
            '"recipient_id":"user",'
            '"title":"窗台上的银杏叶",'
            '"epigraph":"别急，慢慢看",'
            '"body":"第一段文字。\\n\\n[[图:leaf_1]]\\n\\n第二段文字，即使后面画太长截断了也不该丢信。",'
            '"unlock_mode":"free",'
            '"visual_style":{"envelope_color":"sage-mist","paper_style":"botanical-edge","wax_seal":"pine-wax"},'
            '"illustrations":['
            '{"key":"leaf_1","title":"银杏叶","placement":"inline","svg":"<svg viewBox=\'0 0 200 200\' xmlns=\'http://www.w3.org/2000/svg\'><circle cx=\'100\' cy=\'100\' r=\'60\' fill=\'#e6b85c\'/></svg>"},'
            '{"key":"cut_off","title":"画了一半的地图","placement":"end","svg":"<svg viewBox=\'0 0 400 400\'><path d=\'M10 10 L200 200'
        )

        def _truncated_responder(idx, messages, locked_model_key):
            return ModelInvocationResult(
                text=truncated_output,
                actual_model_key=locked_model_key,
                actual_provider="vertex",
                actual_model_id="lan-v1",
                confirmed_model_id="lan-v1",
                confirmed_provider="vertex",
                model_verification="verified",
                private_isolated=True,
                ephemeral_session=True,
            )

        host = _FakeHost(self.root / "trunc_sess", _truncated_responder)
        sess_store = FutureLettersStore(self.root / "trunc_sess")
        opp = sess_store.create_standalone_opportunity(
            actor_id="aion",
            writing_mode="quiet_solitude",
            locked_model_key="locked-lan-v1",
        )
        done = asyncio.run(WritingCampaignManager(sess_store, host).run_standalone_opportunity(opp["id"]))
        self.assertEqual(done["status"], "completed")
        self.assertEqual(len(done["letter_ids"]), 1)
        opened = sess_store.open_letter(done["letter_ids"][0], viewer_id="user")
        self.assertEqual(opened["title"], "窗台上的银杏叶")
        self.assertIn("第二段文字", opened["body"])
        # 完整的第一幅插画被抢救保留，截断的第二幅被安全丢弃
        self.assertEqual(len(opened["attachments"]), 1)
        self.assertEqual(opened["attachments"][0]["slot_key"], "leaf_1")

    def test_prompt_creative_principles_and_all_mode_guidances(self):
        from future_letters.domain import WRITING_MODES, WRITING_MODE_GUIDANCE
        from future_letters.session_runner import _build_session_instructions

        actors = [
            {"id": "user", "display_name": "知"},
            {"id": "aion", "display_name": "岚"},
        ]
        for mode in WRITING_MODES:
            prompt = _build_session_instructions(
                actor_id="aion",
                actor_name="岚",
                actors=actors,
                writing_mode=mode,
                allow_exploration=(mode != "quiet_solitude"),
                river_available=False,
                max_rounds=8,
                prompt_hint="忽然想到一个谜题",
            )
            self.assertIn(WRITING_MODE_GUIDANCE[mode], prompt)
            self.assertIn("模式只是出发点", prompt)
            self.assertIn("不要简单复述或总结聊天内容", prompt)
            self.assertIn("鼓励原创性与意外性", prompt)
            self.assertIn("不必因为这是寄往未来的信，就默认煽情、怀旧或告别", prompt)
            self.assertIn("比起完成我的期待，我更想收到一些我没有想到的东西", prompt)
            self.assertIn("避免标签堆叠或切换过密", prompt)
            self.assertIn("凡是依赖旧梗、某句话、某次争执或具体情境的信，记得给未来的知补足最低限度的前情", prompt)
            self.assertIn('"action":"extend"', prompt)

    def test_flexible_rounds_and_autonomous_extension(self):
        """验证探索轮数突破 10 轮硬限制，且人格可在轮数将尽时通过 extend 或 need_more_rounds 自主续探。"""
        call_count = 0

        def _deep_explorer(idx, messages, locked_model_key):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                payload = {"action": "explore", "tool": "search_memory", "args": {"query": "起点"}, "need_more_rounds": True, "extra_rounds": 4}
            elif call_count == 2:
                payload = {"action": "extend", "extra_rounds": 4, "reason": "还想顺着这条线索继续查原文"}
            elif call_count <= 11:
                payload = {"action": "explore", "tool": "search_memory", "args": {"query": f"线索{call_count}"}}
            else:
                payload = {
                    "action": "seal_letter",
                    "letter": {
                        "recipient_id": "user",
                        "title": "漫游之后",
                        "body": "经过 11 轮探索后的独立创作。",
                        "unlock_mode": "free",
                    },
                    "continue": False,
                }
            return ModelInvocationResult(
                text=json.dumps(payload, ensure_ascii=False),
                actual_model_key=locked_model_key,
                actual_provider="vertex",
                actual_model_id="lan-v1",
                confirmed_model_id="lan-v1",
                confirmed_provider="vertex",
                model_verification="verified",
                private_isolated=True,
                ephemeral_session=True,
            )

        host = _FakeHost(self.root / "deep_sess", _deep_explorer)
        sess_store = FutureLettersStore(self.root / "deep_sess")
        opp = sess_store.create_standalone_opportunity(
            actor_id="aion",
            writing_mode="free_roam",
            locked_model_key="locked-lan-v1",
        )
        done = asyncio.run(
            WritingCampaignManager(sess_store, host).run_standalone_opportunity(
                opp["id"],
                max_exploration_rounds=6,
            )
        )
        self.assertEqual(done["status"], "completed")
        self.assertEqual(call_count, 12)
        self.assertEqual(len(done["letter_ids"]), 1)

    def test_quota_pause_and_checkpoint_resume_without_leak(self):
        """验证额度不足触发暂停并保留私有断点，恢复后从断点续探直到封存，且完成后自动清除断点。"""
        phase = {"step": 0}
        seen_message_counts: list[int] = []

        def _quota_then_resume(idx, messages, locked_model_key):
            phase["step"] += 1
            seen_message_counts.append(len(messages))
            if phase["step"] == 1:
                text = json.dumps({"action": "explore", "tool": "search_memory", "args": {"query": "旧日片段"}}, ensure_ascii=False)
            elif phase["step"] == 2:
                text = "[模型错误] 429 RESOURCE_EXHAUSTED: quota exceeded"
            else:
                # 恢复后应完整保留第 1 轮的探索结果上下文
                joined = "\n".join(str(m.get("content") or "") for m in messages)
                self.assertIn("旧日片段", joined)
                text = json.dumps(
                    {
                        "action": "seal_letter",
                        "letter": {
                            "recipient_id": "user",
                            "title": "断点续写之信",
                            "body": "额度恢复后接着刚才的线索写完了这封信。",
                            "unlock_mode": "free",
                        },
                        "continue": False,
                    },
                    ensure_ascii=False,
                )
            return ModelInvocationResult(
                text=text,
                actual_model_key=locked_model_key,
                actual_provider="vertex",
                actual_model_id="lan-v1",
                confirmed_model_id="lan-v1",
                confirmed_provider="vertex",
                model_verification="verified",
                private_isolated=True,
                ephemeral_session=True,
            )

        host = _FakeHost(self.root / "ckpt_sess", _quota_then_resume)
        sess_store = FutureLettersStore(self.root / "ckpt_sess")
        mgr = WritingCampaignManager(sess_store, host)
        opp = sess_store.create_standalone_opportunity(
            actor_id="aion",
            writing_mode="free_roam",
            locked_model_key="locked-lan-v1",
        )

        # 第一次运行：第 1 轮探索成功，第 2 轮遇 429 额度不足 -> 自动暂停并保存断点
        paused_opp = asyncio.run(mgr.run_standalone_opportunity(opp["id"], max_exploration_rounds=8))
        self.assertEqual(paused_opp["status"], "paused")
        self.assertEqual(paused_opp["error_code"], "quota:exhausted")
        self.assertIsNotNone(sess_store.load_session_checkpoint(opp["id"]))
        # 公开 opportunity 视图绝不泄露私有探索上下文
        self.assertNotIn("旧日片段", json.dumps(paused_opp, ensure_ascii=False))

        # 第二次运行：从断点无缝续跑 -> 封存信件并清除断点
        resumed_opp = asyncio.run(mgr.run_standalone_opportunity(opp["id"], max_exploration_rounds=8))
        self.assertEqual(resumed_opp["status"], "completed")
        self.assertEqual(len(resumed_opp["letter_ids"]), 1)
        self.assertIsNone(sess_store.load_session_checkpoint(opp["id"]))
        # 恢复轮次的消息数应大于首次初始消息数（说明携带了断点历史）
        self.assertGreater(seen_message_counts[-1], seen_message_counts[0])


if __name__ == "__main__":
    unittest.main()
