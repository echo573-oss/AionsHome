"""persona_evolution 的纯函数与时间窗口边界。

这个模块此前没有任何测试，而它决定"什么时候复盘、复盘什么"：
指纹算错会导致重复跑或漏跑，窗口边界算错会把昨天的内容算进今天。
"""
import asyncio
import unittest
from datetime import datetime, timedelta

from persona_evolution import (
    ACTOR_CONNOR,
    ACTOR_MAIN_AI,
    BEIJING_TZ,
    _evolution_input_fingerprint,
    _feedback_fingerprint,
    _json_list,
    _require_actor,
    _safe_short,
    _context_key,
    current_test_window,
    date_window,
    previous_closed_window,
)


def _feedback(source="private", message_id="m1", rating="good", reason="还行", updated=100.0):
    return {
        "source": source,
        "message_id": message_id,
        "rating": rating,
        "reason": reason,
        "feedback_updated_at": updated,
    }


class RequireActorTests(unittest.TestCase):
    def test_empty_falls_back_to_main_ai(self):
        self.assertEqual(_require_actor(""), ACTOR_MAIN_AI)
        self.assertEqual(_require_actor(None), ACTOR_MAIN_AI)
        self.assertEqual(_require_actor("   "), ACTOR_MAIN_AI)

    def test_known_actor_passes_through(self):
        self.assertEqual(_require_actor(ACTOR_MAIN_AI), ACTOR_MAIN_AI)
        self.assertEqual(_require_actor(ACTOR_CONNOR), ACTOR_CONNOR)

    def test_unknown_actor_is_rejected(self):
        with self.assertRaises(ValueError):
            _require_actor("someone_else")


class FeedbackFingerprintTests(unittest.TestCase):
    def test_empty_returns_empty_string(self):
        self.assertEqual(_feedback_fingerprint([]), "")

    def test_order_does_not_matter(self):
        a = _feedback(message_id="m1")
        b = _feedback(message_id="m2")
        self.assertEqual(_feedback_fingerprint([a, b]), _feedback_fingerprint([b, a]))

    def test_rating_change_changes_fingerprint(self):
        a = _feedback(rating="good")
        b = _feedback(rating="bad")
        self.assertNotEqual(_feedback_fingerprint([a]), _feedback_fingerprint([b]))

    def test_reason_change_changes_fingerprint(self):
        a = _feedback(reason="理由一")
        b = _feedback(reason="理由二")
        self.assertNotEqual(_feedback_fingerprint([a]), _feedback_fingerprint([b]))

    def test_feedback_updated_at_change_changes_fingerprint(self):
        """反馈被再次编辑后必须重跑，不能被当成同一份。"""
        a = _feedback(updated=100.0)
        b = _feedback(updated=200.0)
        self.assertNotEqual(_feedback_fingerprint([a]), _feedback_fingerprint([b]))

    def test_identical_input_is_stable(self):
        self.assertEqual(_feedback_fingerprint([_feedback()]), _feedback_fingerprint([_feedback()]))


class EvolutionInputFingerprintTests(unittest.TestCase):
    def test_empty_feedback_returns_empty_string(self):
        self.assertEqual(_evolution_input_fingerprint([], []), "")

    def test_daily_memory_change_changes_fingerprint(self):
        feedback = [_feedback()]
        base = _evolution_input_fingerprint(feedback, [])
        changed = _evolution_input_fingerprint(feedback, [{"id": "d1", "summary": "新的日记摘要"}])
        self.assertNotEqual(base, changed)

    def test_same_input_is_stable(self):
        feedback = [_feedback()]
        summaries = [{"id": "d1", "summary": "摘要", "source_start_ts": 1, "source_end_ts": 2}]
        self.assertEqual(
            _evolution_input_fingerprint(feedback, summaries),
            _evolution_input_fingerprint(feedback, summaries),
        )


class SafeShortTests(unittest.TestCase):
    def test_short_text_untouched(self):
        self.assertEqual(_safe_short("短文本"), "短文本")

    def test_long_text_is_truncated_with_marker(self):
        result = _safe_short("x" * 1000, limit=10)
        self.assertEqual(result, "x" * 10 + "...")

    def test_empty_and_none_are_safe(self):
        self.assertEqual(_safe_short(""), "")
        self.assertEqual(_safe_short(None), "")


class JsonListTests(unittest.TestCase):
    def test_list_passes_through(self):
        self.assertEqual(_json_list([1, 2]), [1, 2])

    def test_json_string_is_parsed(self):
        self.assertEqual(_json_list('["a", "b"]'), ["a", "b"])

    def test_invalid_json_returns_empty(self):
        self.assertEqual(_json_list("{不是 json"), [])

    def test_non_list_json_returns_empty(self):
        self.assertEqual(_json_list('{"a": 1}'), [])

    def test_falsy_returns_empty(self):
        self.assertEqual(_json_list(None), [])
        self.assertEqual(_json_list(""), [])


class ContextKeyTests(unittest.TestCase):
    def test_key_joins_source_and_message_id(self):
        self.assertEqual(_context_key("private", "m-1"), "private:m-1")


class WindowTests(unittest.TestCase):
    def test_current_window_starts_at_1240(self):
        start_ts, end_ts, label = current_test_window()
        start = datetime.fromtimestamp(start_ts, BEIJING_TZ)
        end = datetime.fromtimestamp(end_ts, BEIJING_TZ)
        self.assertEqual((start.hour, start.minute), (12, 40))
        self.assertLessEqual(start_ts, end_ts)
        self.assertIn("~", label)

    def test_previous_closed_window_is_a_full_day(self):
        start_ts, end_ts, _ = previous_closed_window()
        span = datetime.fromtimestamp(end_ts, BEIJING_TZ) - datetime.fromtimestamp(start_ts, BEIJING_TZ)
        self.assertEqual(span, timedelta(days=1))

    def test_previous_window_ends_before_now(self):
        _, end_ts, _ = previous_closed_window()
        self.assertLess(end_ts, datetime.now(BEIJING_TZ).timestamp())

    def test_date_window_starts_at_1240(self):
        start_ts, _, _ = date_window("2026-11-20")
        start = datetime.fromtimestamp(start_ts, BEIJING_TZ)
        self.assertEqual((start.year, start.month, start.day), (2026, 11, 20))
        self.assertEqual((start.hour, start.minute), (12, 40))

    def test_date_window_rejects_bad_format(self):
        with self.assertRaises(ValueError):
            date_window("2026/11/20")
        with self.assertRaises(ValueError):
            date_window("不是日期")

    def test_date_window_rejects_future_date(self):
        future = (datetime.now(BEIJING_TZ) + timedelta(days=3)).strftime("%Y-%m-%d")
        with self.assertRaises(ValueError):
            date_window(future)


class TodayClosedWindowAndReviewTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import chatroom
        import config
        from database import get_db, init_db

        await init_db()
        self._wb_backup = config.WORLDBOOK_PATH.read_text(encoding="utf-8") if config.WORLDBOOK_PATH.exists() else None
        self._cr_backup = chatroom.CHATROOM_CONFIG_PATH.read_text(encoding="utf-8") if chatroom.CHATROOM_CONFIG_PATH.exists() else None
        async with get_db() as db:
            for tbl in (
                "persona_evolution_items",
                "persona_evolution_runs",
                "persona_traits",
                "persona_micro_anchors",
                "persona_micro_anchor_runs",
                "messages",
                "memories",
                "chatroom_messages",
                "chatroom_rooms",
                "chatroom_memories",
            ):
                await db.execute(f"DELETE FROM {tbl}")
            await db.commit()

    async def asyncTearDown(self):
        import chatroom
        import config

        if self._wb_backup is None:
            config.WORLDBOOK_PATH.unlink(missing_ok=True)
        else:
            config.WORLDBOOK_PATH.write_text(self._wb_backup, encoding="utf-8")
        if self._cr_backup is None:
            chatroom.CHATROOM_CONFIG_PATH.unlink(missing_ok=True)
        else:
            chatroom.CHATROOM_CONFIG_PATH.write_text(self._cr_backup, encoding="utf-8")

    async def test_today_closed_window_if_due_respects_1240_boundary(self):
        from persona_evolution import today_closed_window_if_due

        before = datetime(2026, 11, 23, 11, 0, 0, tzinfo=BEIJING_TZ)
        self.assertIsNone(today_closed_window_if_due(before))

        just_after = datetime(2026, 11, 23, 12, 40, 1, tzinfo=BEIJING_TZ)
        due1 = today_closed_window_if_due(just_after)
        self.assertIsNotNone(due1)
        s1 = datetime.fromtimestamp(due1[0], BEIJING_TZ)
        e1 = datetime.fromtimestamp(due1[1], BEIJING_TZ)
        self.assertEqual((s1.day, s1.hour, s1.minute), (22, 12, 40))
        self.assertEqual((e1.day, e1.hour, e1.minute), (23, 12, 40))

        afternoon = datetime(2026, 11, 23, 13, 30, 0, tzinfo=BEIJING_TZ)
        due2 = today_closed_window_if_due(afternoon)
        self.assertEqual(due1[:2], due2[:2])

    async def test_late_boot_catchup_runs_once_and_respects_independent_switches(self):
        import json
        from unittest.mock import AsyncMock, patch
        import chatroom
        import config
        from database import get_db
        from persona_evolution import run_due_scheduled_reviews

        now = datetime(2026, 11, 23, 13, 30, 0, tzinfo=BEIJING_TZ)
        msg_ts = datetime(2026, 11, 23, 10, 0, 0, tzinfo=BEIJING_TZ).timestamp()
        async with get_db() as db:
            await db.execute("INSERT OR IGNORE INTO conversations(id, title, model, created_at, updated_at) VALUES ('c1','私聊','m1',?,?)", (msg_ts, msg_ts))
            await db.execute(
                "INSERT INTO messages(id, conv_id, role, content, created_at, ai_feedback_rating, ai_feedback_reason, ai_feedback_updated_at) "
                "VALUES ('m1','c1','assistant','好呀',?,?,?,?)",
                (msg_ts, "like", "熟人感刚好", msg_ts + 5),
            )
            await db.execute(
                "INSERT INTO memories(id, content, type, created_at, source_start_ts, source_end_ts) VALUES ('mem1','今天聊了早茶','digest',?,?,?)",
                (msg_ts, msg_ts - 60, msg_ts),
            )
            await db.commit()

        # 只开微锚点、关闭正式习惯进化
        wb = config.load_worldbook()
        wb["persona_evolution_enabled"] = False
        wb["persona_micro_anchor_enabled"] = True
        config.save_worldbook(wb)

        mock_call = AsyncMock(return_value=json.dumps({
            "should_update": True,
            "content": "我和她不用客套，说话松弛自然。",
            "reason": "今天状态很顺",
        }, ensure_ascii=False))

        with patch("persona_evolution._call_actor_model", new=mock_call):
            first = await run_due_scheduled_reviews(ACTOR_MAIN_AI, now=now)
            second = await run_due_scheduled_reviews(ACTOR_MAIN_AI, now=now)

        self.assertTrue(first["due"])
        self.assertNotIn("traits", first)
        self.assertEqual(first["micro_anchor"]["status"], "applied")
        self.assertEqual(second["micro_anchor"]["status"], "duplicate")
        self.assertEqual(mock_call.await_count, 1)

        # Connor 开关也独立工作
        cfg = chatroom.load_chatroom_config()
        cfg["connor_persona_evolution_enabled"] = False
        cfg["connor_persona_micro_anchor_enabled"] = False
        chatroom.save_chatroom_config(cfg)
        connor_res = await run_due_scheduled_reviews(ACTOR_CONNOR, now=now)
        self.assertTrue(connor_res["due"])
        self.assertNotIn("traits", connor_res)
        self.assertNotIn("micro_anchor", connor_res)

    async def test_traits_observation_promotion_cap_merge_expire_and_rollback(self):
        import time
        from database import get_db
        from persona_traits import (
            MAX_CONFIRMED_TRAITS,
            OBSERVING_EXPIRE_SECONDS,
            apply_trait_operations,
            build_confirmed_traits_prompt,
            create_manual_trait,
            expire_stale_observing_traits,
            list_actor_traits,
            restore_actor_traits_snapshot,
        )

        # 1. 第 1 次 observe 只进观察区，不进 prompt
        before1, after1, diffs1 = await apply_trait_operations(
            ACTOR_MAIN_AI,
            [{"op": "observe", "category": "boundary", "text": "吐槽时不列建议清单", "reason": "第1次踩"}],
            feedback_date="2026-11-22",
        )
        self.assertEqual(len(before1), 0)
        self.assertEqual(diffs1[0]["action"], "observed")
        self.assertEqual(await build_confirmed_traits_prompt("aion"), "")

        # 2. 第 2 次 reinforce 自动转正并注入 prompt
        trait_id = after1[0]["id"]
        before2, after2, diffs2 = await apply_trait_operations(
            ACTOR_MAIN_AI,
            [{"op": "reinforce", "trait_id": trait_id, "reason": "第2次印证"}],
            feedback_date="2026-11-23",
        )
        self.assertEqual(diffs2[0]["action"], "promoted")
        prompt_text = await build_confirmed_traits_prompt("aion")
        self.assertIn("吐槽时不列建议清单", prompt_text)

        # 回退到 reinforce 前应退回观察区
        await restore_actor_traits_snapshot(ACTOR_MAIN_AI, before2)
        self.assertEqual(await build_confirmed_traits_prompt("aion"), "")
        restored = await list_actor_traits(ACTOR_MAIN_AI)
        self.assertEqual(len(restored["observing"]), 1)

        # 3. 填满 10 条已转正后，第 11 条不能直接转正，但 merge 后可腾位转正
        for idx in range(MAX_CONFIRMED_TRAITS):
            await create_manual_trait(ACTOR_MAIN_AI, f"长期习惯{idx}", status="confirmed")
        obs_id = restored["observing"][0]["id"]
        _, _, diffs_capped = await apply_trait_operations(
            ACTOR_MAIN_AI,
            [{"op": "reinforce", "trait_id": obs_id, "reason": "满了还不能直接转正"}],
        )
        self.assertEqual(diffs_capped[0]["action"], "reinforced")
        current = await list_actor_traits(ACTOR_MAIN_AI)
        self.assertEqual(len(current["confirmed"]), MAX_CONFIRMED_TRAITS)

        merge_ids = [current["confirmed"][0]["id"], current["confirmed"][1]["id"]]
        _, _, diffs_merge = await apply_trait_operations(
            ACTOR_MAIN_AI,
            [
                {"op": "merge", "source_ids": merge_ids, "text": "合并习惯0与1", "reason": "同类合并"},
                {"op": "reinforce", "trait_id": obs_id, "reason": "腾出名额后转正"},
            ],
        )
        self.assertEqual([d["action"] for d in diffs_merge], ["merged", "promoted"])
        self.assertEqual(len((await list_actor_traits(ACTOR_MAIN_AI))["confirmed"]), MAX_CONFIRMED_TRAITS)

        # 4. 超过 30 天未触发的观察区条目自动淡出
        stale_obs = await create_manual_trait(ACTOR_MAIN_AI, "很久以前的一次观察", status="observing")
        old_ts = time.time() - OBSERVING_EXPIRE_SECONDS - 60
        async with get_db() as db:
            await db.execute("UPDATE persona_traits SET last_seen_at=? WHERE id=?", (old_ts, stale_obs["id"]))
            expired = await expire_stale_observing_traits(db, ACTOR_MAIN_AI)
            await db.commit()
        self.assertGreaterEqual(expired, 1)
        self.assertFalse(any(t["id"] == stale_obs["id"] for t in (await list_actor_traits(ACTOR_MAIN_AI))["observing"]))

    async def test_micro_anchor_180_limit_review_and_rollback(self):
        import json
        from unittest.mock import AsyncMock, patch
        from database import get_db
        from persona_micro_anchor import (
            MICRO_ANCHOR_MAX_CHARS,
            build_micro_anchor_prompt,
            get_micro_anchor,
            list_micro_anchor_runs,
            normalize_micro_anchor,
            rollback_micro_anchor_run,
            run_micro_anchor_review,
            save_manual_micro_anchor,
        )

        long_text = "```\n[此刻自己的感觉]\n" + ("我和她早已熟到不用客套，说话自然松弛，不端着也不套路。" * 8) + "\n```"
        normalized = normalize_micro_anchor(long_text)
        self.assertLessEqual(len(normalized), MICRO_ANCHOR_MAX_CHARS)
        self.assertNotIn("[此刻自己的感觉]", normalized)
        self.assertNotIn("```", normalized)

        await save_manual_micro_anchor(ACTOR_MAIN_AI, "旧卡片：先听她把话说完，不急着总结。")
        await save_manual_micro_anchor(ACTOR_MAIN_AI, "新卡片：今天更松弛一点，斗嘴也可以接住。")
        runs = await list_micro_anchor_runs(ACTOR_MAIN_AI)
        self.assertGreaterEqual(len(runs), 1)
        rb = await rollback_micro_anchor_run(ACTOR_MAIN_AI, runs[0]["id"])
        self.assertTrue(rb["ok"])
        self.assertEqual((await get_micro_anchor(ACTOR_MAIN_AI))["content"], "旧卡片：先听她把话说完，不急着总结。")

        # 定时且无摘要/无反馈应直接跳过
        skipped = await run_micro_anchor_review(ACTOR_MAIN_AI, trigger="scheduled")
        self.assertEqual(skipped["status"], "skipped")

        # 有聊天摘要 + 反馈时回顾更新，且 prompt 中带入反馈
        now_ts = datetime.now(BEIJING_TZ).timestamp()
        async with get_db() as db:
            await db.execute("INSERT OR IGNORE INTO conversations(id, title, model, created_at, updated_at) VALUES ('c2','私聊','m1',?,?)", (now_ts, now_ts))
            await db.execute(
                "INSERT INTO memories(id, content, type, created_at, source_start_ts, source_end_ts) VALUES ('m_ma','一起散步聊天','digest',?,?,?)",
                (now_ts, now_ts - 120, now_ts),
            )
            await db.execute(
                "INSERT INTO messages(id, conv_id, role, content, created_at, ai_feedback_rating, ai_feedback_reason, ai_feedback_updated_at) "
                "VALUES ('msg_ma','c2','assistant','散步挺好',?,?,?,?)",
                (now_ts, "dislike", "结尾不要又顺手总结升华", now_ts),
            )
            await db.commit()

        captured_prompts = []

        async def fake_call(actor, messages, model_key):
            captured_prompts.append(messages)
            return json.dumps({
                "should_update": True,
                "content": "我和她熟得不用客套，聊完天自然停住就行，不用硬总结收尾。",
                "reason": "吸收了不要总结升华的感受",
            }, ensure_ascii=False)

        with patch("persona_evolution._call_actor_model", side_effect=fake_call):
            res = await run_micro_anchor_review(ACTOR_MAIN_AI, trigger="manual")

        self.assertEqual(res["status"], "applied")
        self.assertIn("不要又顺手总结升华", captured_prompts[0][1]["content"])
        prompt_block = await build_micro_anchor_prompt("aion")
        self.assertTrue(prompt_block.startswith("[此刻自己的感觉]\n"))
        self.assertIn("不用硬总结收尾", prompt_block)

        # should_update=false 时落库 unchanged 且内容保持不变
        async def fake_unchanged(actor, messages, model_key):
            return json.dumps({
                "should_update": False,
                "content": "不应该覆写",
                "reason": "当下手感很贴切",
            }, ensure_ascii=False)

        with patch("persona_evolution._call_actor_model", side_effect=fake_unchanged):
            unchanged_res = await run_micro_anchor_review(ACTOR_MAIN_AI, trigger="manual")
        self.assertEqual(unchanged_res["status"], "unchanged")
        self.assertIn("不用硬总结收尾", (await get_micro_anchor(ACTOR_MAIN_AI))["content"])

    async def test_evolution_preserves_handwritten_persona_passes_context_and_supports_rollback_and_routes(self):
        import json
        from unittest.mock import patch
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import config
        from database import get_db
        from persona_evolution import (
            EVOLUTION_RUN_RETENTION_SECONDS,
            cleanup_old_evolution_runs,
            list_evolution_runs,
            rollback_evolution_run,
            run_persona_evolution,
        )
        from routes.persona_evolution import router as pe_router

        self.assertEqual(EVOLUTION_RUN_RETENTION_SECONDS, 30 * 24 * 60 * 60)

        wb = config.load_worldbook()
        wb["ai_persona"] = "[核心身份]\n手写原始人设"
        wb["ai_persona_sections"] = {"identity_core": "手写原始人设"}
        config.save_worldbook(wb)

        now_ts = datetime.now(BEIJING_TZ).timestamp()
        async with get_db() as db:
            await db.execute("INSERT OR IGNORE INTO conversations(id, title, model, created_at, updated_at) VALUES ('c3','私聊','m1',?,?)", (now_ts, now_ts))
            await db.execute(
                "INSERT INTO messages(id, conv_id, role, content, created_at, ai_feedback_rating, ai_feedback_reason, ai_feedback_updated_at) "
                "VALUES ('m_evo','c3','assistant','好啦去睡吧',?,?,?,?)",
                (now_ts, "like", "敢轻轻反驳我一句很像活人", now_ts),
            )
            # 插入一条 10 天前的旧记录（不应被 30 天清理删掉）和一条 31 天前的记录（应被清理）
            await db.execute(
                "INSERT INTO persona_evolution_runs("
                "id, actor, trigger, status, window_start_ts, window_end_ts, window_label, summary, run_kind, created_at, updated_at"
                ") VALUES ('old_10d', ?, 'manual', 'reviewed', ?, ?, '10d_win', '十天前的复盘脉络', 'traits', ?, ?)",
                (ACTOR_MAIN_AI, now_ts - 864000, now_ts - 863000, now_ts - 864000, now_ts - 864000),
            )
            await db.execute(
                "INSERT INTO persona_evolution_runs("
                "id, actor, trigger, status, window_start_ts, window_end_ts, window_label, summary, run_kind, created_at, updated_at"
                ") VALUES ('old_31d', ?, 'manual', 'reviewed', ?, ?, '31d_win', '超期记录', 'traits', ?, ?)",
                (ACTOR_MAIN_AI, now_ts - 31 * 86400, now_ts - 30 * 86400, now_ts - 31 * 86400, now_ts - 31 * 86400),
            )
            await db.commit()

        seen_payloads = []

        async def fake_evo_call(actor, messages, model_key):
            seen_payloads.append(messages[1]["content"])
            return json.dumps({
                "summary": "记录观察区偏好",
                "should_update": True,
                "user_message": "记下了，我会保留自己的想法。",
                "trait_ops": [
                    {
                        "op": "observe",
                        "category": "stance",
                        "text": "有不同看法时直接轻声说出来，不一味顺着哄",
                        "reason": "用户点赞这种有立场的回应",
                    }
                ],
            }, ensure_ascii=False)

        with patch("persona_evolution._call_actor_model", side_effect=fake_evo_call):
            result = await run_persona_evolution(ACTOR_MAIN_AI, trigger="manual")

        self.assertEqual(result["status"], "applied")
        self.assertEqual(result["run_kind"], "traits")
        # 底层手写人设未被覆写
        self.assertEqual(config.load_worldbook()["ai_persona_sections"]["identity_core"], "手写原始人设")
        # 带上了近期脉络且超 30 天记录已清理、10 天前记录仍在
        self.assertIn("十天前的复盘脉络", seen_payloads[0])
        runs = await list_evolution_runs(ACTOR_MAIN_AI, limit=20)
        run_ids = [r["id"] for r in runs]
        self.assertIn("old_10d", run_ids)
        self.assertNotIn("old_31d", run_ids)

        # API 路由集成检查（main-ai + connor）
        app = FastAPI()
        app.include_router(pe_router)
        client = TestClient(app)

        self.assertEqual(client.get("/api/persona-evolution/main-ai/traits").json()["observing"][0]["text"], "有不同看法时直接轻声说出来，不一味顺着哄")
        rb_resp = client.post(f"/api/persona-evolution/main-ai/runs/{result['run_id']}/rollback").json()
        self.assertTrue(rb_resp["ok"])
        self.assertEqual(client.get("/api/persona-evolution/main-ai/traits").json()["observing"], [])

        # 测试手动添加、编辑、转正、微锚点与 Connor 配置
        cfg_res = client.put("/api/persona-evolution/connor/config", json={"enabled": True, "micro_anchor_enabled": True}).json()
        self.assertTrue(cfg_res["enabled"])
        self.assertTrue(cfg_res["micro_anchor_enabled"])

        created = client.post("/api/persona-evolution/connor/traits", json={"text": "先接情绪再聊别的", "category": "habit", "status": "observing"}).json()
        tid = created["trait"]["id"]
        promoted = client.post(f"/api/persona-evolution/connor/traits/{tid}/promote").json()
        self.assertEqual(promoted["trait"]["status"], "confirmed")

        ma_put = client.put("/api/persona-evolution/connor/micro-anchor", json={"content": "Lumi 随身锚点测试"}).json()
        self.assertEqual(ma_put["micro_anchor"]["content"], "Lumi 随身锚点测试")

        # 兼容回退旧版 sections 记录
        async with get_db() as db:
            await db.execute(
                "INSERT INTO persona_evolution_runs("
                "id, actor, trigger, status, window_start_ts, window_end_ts, window_label, before_json, after_json, run_kind, created_at, updated_at"
                ") VALUES ('legacy_sec', ?, 'manual', 'applied', 1, 2, 'legacy', ?, ?, 'sections', ?, ?)",
                (
                    ACTOR_MAIN_AI,
                    json.dumps({"identity_core": "更早的手写人设"}, ensure_ascii=False),
                    json.dumps({"identity_core": "被改坏的人设"}, ensure_ascii=False),
                    now_ts - 100,
                    now_ts - 100,
                ),
            )
            await db.commit()
        legacy_rb = await rollback_evolution_run(ACTOR_MAIN_AI, "legacy_sec")
        self.assertTrue(legacy_rb["ok"])
        self.assertEqual(config.load_worldbook()["ai_persona_sections"]["identity_core"], "更早的手写人设")

        # 再次显式确认 cleanup 返回 0
        self.assertEqual(await cleanup_old_evolution_runs(ACTOR_MAIN_AI), 0)

    async def test_rollback_preserves_later_manual_traits_and_rejects_conflicting_edits(self):
        import json
        from unittest.mock import patch
        from database import get_db
        from persona_evolution import list_evolution_runs, rollback_evolution_run, run_persona_evolution
        from persona_traits import create_manual_trait, list_actor_traits, update_manual_trait

        now_ts = datetime.now(BEIJING_TZ).timestamp()
        async with get_db() as db:
            await db.execute("INSERT OR IGNORE INTO conversations(id, title, model, created_at, updated_at) VALUES ('c_rb','私聊','m1',?,?)", (now_ts, now_ts))
            await db.execute(
                "INSERT INTO messages(id, conv_id, role, content, created_at, ai_feedback_rating, ai_feedback_reason, ai_feedback_updated_at) "
                "VALUES ('m_rb1','c_rb','assistant','回复内容',?,?,?,?)",
                (now_ts, "like", "自然不端着", now_ts),
            )
            await db.commit()

        async def fake_model(actor, messages, model_key):
            return json.dumps({
                "summary": "加入观察条目",
                "should_update": True,
                "trait_ops": [
                    {"op": "observe", "category": "habit", "text": "回应前先接住情绪", "reason": "点赞反馈"},
                ],
            }, ensure_ascii=False)

        with patch("persona_evolution._call_actor_model", side_effect=fake_model):
            res = await run_persona_evolution(ACTOR_MAIN_AI, trigger="manual")
        self.assertEqual(res["status"], "applied")
        auto_trait_id = res["traits"]["observing"][0]["id"]

        # 在这次复盘之后，用户手工添加一条已转正习惯
        manual_trait = await create_manual_trait(ACTOR_MAIN_AI, "深夜聊天保持轻声陪伴", status="confirmed")
        rb = await rollback_evolution_run(ACTOR_MAIN_AI, res["run_id"])
        self.assertTrue(rb["ok"])

        after_rb = await list_actor_traits(ACTOR_MAIN_AI)
        self.assertEqual(after_rb["observing"], [])
        self.assertEqual([t["id"] for t in after_rb["confirmed"]], [manual_trait["id"]])
        self.assertEqual(after_rb["confirmed"][0]["text"], "深夜聊天保持轻声陪伴")

        # 若复盘涉及的条目随后被手工编辑过，再回退应拒绝冲突而不损坏最新手改
        async with get_db() as db:
            await db.execute(
                "INSERT INTO messages(id, conv_id, role, content, created_at, ai_feedback_rating, ai_feedback_reason, ai_feedback_updated_at) "
                "VALUES ('m_rb2','c_rb','assistant','回复2',?,?,?,?)",
                (now_ts + 10, "like", "补充反馈", now_ts + 10),
            )
            await db.commit()

        async def fake_model2(actor, messages, model_key):
            return json.dumps({
                "summary": "加入第二条观察条目",
                "should_update": True,
                "trait_ops": [
                    {"op": "observe", "category": "stance", "text": "有观点直接说", "reason": "第二次反馈"},
                ],
            }, ensure_ascii=False)

        with patch("persona_evolution._call_actor_model", side_effect=fake_model2):
            res2 = await run_persona_evolution(ACTOR_MAIN_AI, trigger="manual")
        self.assertEqual(res2["status"], "applied")
        auto2_id = next(t["id"] for t in res2["traits"]["observing"] if t["id"] != auto_trait_id)
        await update_manual_trait(ACTOR_MAIN_AI, auto2_id, text="有自己判断时温柔但明确地说")

        conflict_rb = await rollback_evolution_run(ACTOR_MAIN_AI, res2["run_id"])
        self.assertFalse(conflict_rb["ok"])
        self.assertEqual(conflict_rb["status"], "conflict")
        latest = await list_actor_traits(ACTOR_MAIN_AI)
        self.assertEqual(latest["observing"][0]["text"], "有自己判断时温柔但明确地说")
        self.assertEqual(latest["confirmed"][0]["id"], manual_trait["id"])
        run_row = next(r for r in await list_evolution_runs(ACTOR_MAIN_AI, limit=10) if r["id"] == res2["run_id"])
        self.assertIsNone(run_row["rolled_back_at"])

    async def test_micro_anchor_conflict_preserves_manual_edit_saved_while_waiting(self):
        import json
        from unittest.mock import patch
        from database import get_db
        from persona_micro_anchor import (
            get_micro_anchor,
            list_micro_anchor_runs,
            rollback_micro_anchor_run,
            run_micro_anchor_review,
            save_manual_micro_anchor,
        )

        await save_manual_micro_anchor(ACTOR_MAIN_AI, "初始微锚点：慢慢聊就好。")
        now_ts = datetime.now(BEIJING_TZ).timestamp()
        async with get_db() as db:
            await db.execute("INSERT OR IGNORE INTO conversations(id, title, model, created_at, updated_at) VALUES ('c_ma','私聊','m1',?,?)", (now_ts, now_ts))
            await db.execute(
                "INSERT INTO messages(id, conv_id, role, content, created_at, ai_feedback_rating, ai_feedback_reason, ai_feedback_updated_at) "
                "VALUES ('msg_ma_cf','c_ma','assistant','还行',?,?,?,?)",
                (now_ts, "like", "自然点很好", now_ts),
            )
            await db.commit()

        entered = asyncio.Event()
        release = asyncio.Event()

        async def gated_model(actor, messages, model_key):
            entered.set()
            await release.wait()
            return json.dumps({
                "should_update": True,
                "content": "晚到的模型候选稿：不应该覆盖用户手改。",
                "reason": "模型微调建议",
            }, ensure_ascii=False)

        with patch("persona_evolution._call_actor_model", side_effect=gated_model):
            task = asyncio.create_task(run_micro_anchor_review(ACTOR_MAIN_AI, trigger="manual"))
            await asyncio.wait_for(entered.wait(), timeout=2.0)
            await save_manual_micro_anchor(ACTOR_MAIN_AI, "等待期间保存的新手改微锚点。")
            release.set()
            res = await asyncio.wait_for(task, timeout=2.0)

        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "conflict")
        self.assertEqual((await get_micro_anchor(ACTOR_MAIN_AI))["content"], "等待期间保存的新手改微锚点。")
        runs = await list_micro_anchor_runs(ACTOR_MAIN_AI, limit=10)
        self.assertEqual(runs[0]["status"], "conflict")
        self.assertEqual(runs[0]["before_content"], "等待期间保存的新手改微锚点。")
        self.assertEqual(runs[0]["after_content"], "晚到的模型候选稿：不应该覆盖用户手改。")

        # 不允许把更早或 conflict 记录直接盲目回退盖掉手改
        conflict_rb = await rollback_micro_anchor_run(ACTOR_MAIN_AI, runs[0]["id"])
        self.assertFalse(conflict_rb["ok"])
        self.assertEqual((await get_micro_anchor(ACTOR_MAIN_AI))["content"], "等待期间保存的新手改微锚点。")

    async def test_micro_anchor_rollback_rejects_aba_stale_run_and_unversioned_legacy_run(self):
        from database import get_db
        from persona_micro_anchor import (
            get_micro_anchor,
            list_micro_anchor_runs,
            rollback_micro_anchor_run,
            save_manual_micro_anchor,
        )

        # ABA 场景：A(v1) -> B(v2, run_ab) -> C(v3) -> 再次手工保存 B(v4)
        await save_manual_micro_anchor(ACTOR_MAIN_AI, "微锚点 A")
        await save_manual_micro_anchor(ACTOR_MAIN_AI, "微锚点 B")
        runs_after_b1 = await list_micro_anchor_runs(ACTOR_MAIN_AI, limit=10)
        run_ab = next(r for r in runs_after_b1 if r["after_content"] == "微锚点 B")
        self.assertEqual(run_ab["after_version"], 2)

        await save_manual_micro_anchor(ACTOR_MAIN_AI, "微锚点 C")
        await save_manual_micro_anchor(ACTOR_MAIN_AI, "微锚点 B")
        latest = await get_micro_anchor(ACTOR_MAIN_AI)
        self.assertEqual(latest["version"], 4)
        self.assertEqual(latest["content"], "微锚点 B")

        # 回退第一条 A->B：尽管当前文本恰好也是 B，但当前 version=4 != 2，必须报冲突且现值保持 B(v4)
        rb_aba = await rollback_micro_anchor_run(ACTOR_MAIN_AI, run_ab["id"])
        self.assertFalse(rb_aba["ok"])
        self.assertTrue(rb_aba.get("conflict"))
        self.assertEqual(rb_aba.get("status"), "conflict")
        after_aba = await get_micro_anchor(ACTOR_MAIN_AI)
        self.assertEqual(after_aba["content"], "微锚点 B")
        self.assertEqual(after_aba["version"], 4)

        # 回退最新一条 C->B（after_version=4）可正常成功并原子标记 rolled_back_at
        runs_latest = await list_micro_anchor_runs(ACTOR_MAIN_AI, limit=10)
        run_cb = runs_latest[0]
        rb_ok = await rollback_micro_anchor_run(ACTOR_MAIN_AI, run_cb["id"])
        self.assertTrue(rb_ok["ok"])
        self.assertEqual((await get_micro_anchor(ACTOR_MAIN_AI))["content"], "微锚点 C")

        # 缺失 after_version 的旧历史记录不得仅凭文本相同就放行回退
        await save_manual_micro_anchor(ACTOR_MAIN_AI, "旧版本兼容内容")
        runs_now = await list_micro_anchor_runs(ACTOR_MAIN_AI, limit=10)
        legacy_run_id = runs_now[0]["id"]
        async with get_db() as db:
            await db.execute(
                "UPDATE persona_micro_anchor_runs SET after_version=NULL WHERE actor=? AND id=?",
                (ACTOR_MAIN_AI, legacy_run_id),
            )
            await db.commit()
        rb_legacy = await rollback_micro_anchor_run(ACTOR_MAIN_AI, legacy_run_id)
        self.assertFalse(rb_legacy["ok"])
        self.assertTrue(rb_legacy.get("conflict"))
        self.assertEqual((await get_micro_anchor(ACTOR_MAIN_AI))["content"], "旧版本兼容内容")

    async def test_concurrent_manual_and_scheduled_reviews_do_not_double_apply(self):
        import json
        from unittest.mock import patch
        from database import get_db
        from persona_evolution import (
            list_evolution_runs,
            normalize_evolution_fingerprints,
            run_persona_evolution,
        )
        from persona_traits import create_manual_trait, list_actor_traits

        obs = await create_manual_trait(ACTOR_MAIN_AI, "多听少说教", status="observing")
        win = (1000.0, 2000.0, "conc_win")
        async with get_db() as db:
            await db.execute("INSERT OR IGNORE INTO conversations(id, title, model, created_at, updated_at) VALUES ('c_conc','私聊','m1',1000,1000)")
            await db.execute(
                "INSERT INTO messages(id, conv_id, role, content, created_at, ai_feedback_rating, ai_feedback_reason, ai_feedback_updated_at) "
                "VALUES ('m_conc','c_conc','assistant','好',1500,?,?,1500)",
                ("like", "确实没说教", ),
            )
            await db.commit()

        calls = 0
        first_entered = asyncio.Event()
        release = asyncio.Event()

        async def slow_model(actor, messages, model_key):
            nonlocal calls
            calls += 1
            first_entered.set()
            await release.wait()
            return json.dumps({
                "summary": "强化一条",
                "should_update": True,
                "trait_ops": [{"op": "reinforce", "trait_id": obs["id"], "reason": "单次反馈"}],
            }, ensure_ascii=False)

        with patch("persona_evolution._call_actor_model", side_effect=slow_model):
            t1 = asyncio.create_task(run_persona_evolution(ACTOR_MAIN_AI, trigger="manual", _window_override=win))
            await asyncio.wait_for(first_entered.wait(), timeout=2.0)
            t2 = asyncio.create_task(run_persona_evolution(ACTOR_MAIN_AI, trigger="scheduled", _window_override=win))
            await asyncio.sleep(0.05)
            release.set()
            r1, r2 = await asyncio.gather(t1, t2)

        self.assertEqual(calls, 1)
        self.assertEqual(sorted([r1["status"], r2["status"]]), ["applied", "duplicate"])
        traits = await list_actor_traits(ACTOR_MAIN_AI)
        # evidence_count 只从 1 -> 2，绝对不能 1 -> 3
        self.assertEqual(len(traits["confirmed"]), 1)
        self.assertEqual(traits["confirmed"][0]["evidence_count"], 2)

        # normalize_evolution_fingerprints 绝不能删除任何 applied 记录
        now_ts = datetime.now(BEIJING_TZ).timestamp()
        async with get_db() as db:
            await db.execute(
                "INSERT INTO persona_evolution_runs(id, actor, trigger, status, window_start_ts, window_end_ts, "
                "window_label, feedback_fingerprint, auto_applied, run_kind, created_at, updated_at) "
                "VALUES ('dup_applied', ?, 'manual', 'applied', 1000, 2000, 'dup', ?, 1, 'traits', ?, ?)",
                (ACTOR_MAIN_AI, "fp_keep", now_ts - 20, now_ts - 20),
            )
            await db.execute(
                "INSERT INTO persona_evolution_runs(id, actor, trigger, status, window_start_ts, window_end_ts, "
                "window_label, feedback_fingerprint, auto_applied, run_kind, created_at, updated_at) "
                "VALUES ('dup_applied_newer', ?, 'manual', 'applied', 1000, 2000, 'dup', ?, 1, 'traits', ?, ?)",
                (ACTOR_MAIN_AI, "fp_keep", now_ts - 10, now_ts - 10),
            )
            await db.commit()
        await normalize_evolution_fingerprints(ACTOR_MAIN_AI)
        run_ids = [r["id"] for r in await list_evolution_runs(ACTOR_MAIN_AI, limit=20)]
        self.assertIn("dup_applied", run_ids)
        self.assertIn("dup_applied_newer", run_ids)

    async def test_trait_mutation_rolls_back_when_history_store_fails(self):
        import json
        from unittest.mock import patch
        import persona_evolution
        from database import get_db
        from persona_traits import list_actor_traits

        now_ts = datetime.now(BEIJING_TZ).timestamp()
        async with get_db() as db:
            await db.execute("INSERT OR IGNORE INTO conversations(id, title, model, created_at, updated_at) VALUES ('c_tx','私聊','m1',?,?)", (now_ts, now_ts))
            await db.execute(
                "INSERT INTO messages(id, conv_id, role, content, created_at, ai_feedback_rating, ai_feedback_reason, ai_feedback_updated_at) "
                "VALUES ('m_tx','c_tx','assistant','内容',?,?,?,?)",
                (now_ts, "like", "反馈原因", now_ts),
            )
            await db.commit()

        real_store_run = persona_evolution._store_run

        async def flaky_store_run(**kwargs):
            if kwargs.get("status") == "applied":
                raise OSError("模拟历史落盘磁盘错误")
            return await real_store_run(**kwargs)

        async def ok_model(actor, messages, model_key):
            return json.dumps({
                "summary": "新增特质",
                "should_update": True,
                "trait_ops": [{"op": "observe", "category": "habit", "text": "不应该提交的特质", "reason": "测试"}],
            }, ensure_ascii=False)

        with (
            patch("persona_evolution._call_actor_model", side_effect=ok_model),
            patch("persona_evolution._store_run", side_effect=flaky_store_run),
        ):
            res = await persona_evolution.run_persona_evolution(ACTOR_MAIN_AI, trigger="manual")

        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "failed")
        traits = await list_actor_traits(ACTOR_MAIN_AI)
        self.assertEqual(traits["confirmed"], [])
        self.assertEqual(traits["observing"], [])

    async def test_scheduled_reviews_retry_transient_failures_with_backoff_and_cap(self):
        import json
        import time as _time
        from unittest.mock import patch
        from database import get_db
        from persona_evolution import SCHEDULED_MAX_RETRY_ATTEMPTS, run_persona_evolution
        from persona_micro_anchor import get_micro_anchor, run_micro_anchor_review

        now_ts = _time.time()
        win = (now_ts - 3600.0, now_ts - 60.0, "retry_win")
        msg_ts = now_ts - 600.0
        async with get_db() as db:
            await db.execute("INSERT OR IGNORE INTO conversations(id, title, model, created_at, updated_at) VALUES ('c_rt','私聊','m1',?,?)", (msg_ts, msg_ts))
            await db.execute(
                "INSERT INTO messages(id, conv_id, role, content, created_at, ai_feedback_rating, ai_feedback_reason, ai_feedback_updated_at) "
                "VALUES ('m_rt','c_rt','assistant','回复',?,?,?,?)",
                (msg_ts, "like", "需要重试", msg_ts),
            )
            await db.commit()

        # 1. 第 1 次定时失败 -> 立刻重试被退避拦下（retry_pending），而不是当成 duplicate
        with patch("persona_evolution._call_actor_model", side_effect=TimeoutError("temporary timeout")):
            fail1 = await run_persona_evolution(ACTOR_MAIN_AI, trigger="scheduled", _window_override=win)
            fail_ma1 = await run_micro_anchor_review(ACTOR_MAIN_AI, trigger="scheduled", _window_override=win)
        self.assertEqual(fail1["status"], "failed")
        self.assertEqual(fail_ma1["status"], "failed")

        pending = await run_persona_evolution(ACTOR_MAIN_AI, trigger="scheduled", _window_override=win)
        pending_ma = await run_micro_anchor_review(ACTOR_MAIN_AI, trigger="scheduled", _window_override=win)
        self.assertEqual(pending["status"], "retry_pending")
        self.assertEqual(pending_ma["status"], "retry_pending")

        # 退避期过后自动重试并成功 -> 再次触发返回 duplicate
        async with get_db() as db:
            await db.execute("UPDATE persona_evolution_runs SET created_at = created_at - 400 WHERE actor=?", (ACTOR_MAIN_AI,))
            await db.execute("UPDATE persona_micro_anchor_runs SET created_at = created_at - 400 WHERE actor=?", (ACTOR_MAIN_AI,))
            await db.commit()

        async def succeed_traits(actor, messages, model_key):
            return json.dumps({
                "summary": "重试成功",
                "should_update": True,
                "trait_ops": [{"op": "observe", "category": "habit", "text": "退避重跑后写入的习惯", "reason": "重试"}],
            }, ensure_ascii=False)

        async def succeed_ma(actor, messages, model_key):
            return json.dumps({
                "should_update": True,
                "content": "退避重跑后写入的微锚点。",
                "reason": "重试成功",
            }, ensure_ascii=False)

        with patch("persona_evolution._call_actor_model", side_effect=succeed_traits):
            retry_ok = await run_persona_evolution(ACTOR_MAIN_AI, trigger="scheduled", _window_override=win)
        with patch("persona_evolution._call_actor_model", side_effect=succeed_ma):
            retry_ma_ok = await run_micro_anchor_review(ACTOR_MAIN_AI, trigger="scheduled", _window_override=win)
        self.assertEqual(retry_ok["status"], "applied")
        self.assertEqual(retry_ma_ok["status"], "applied")
        self.assertEqual((await get_micro_anchor(ACTOR_MAIN_AI))["content"], "退避重跑后写入的微锚点。")

        dup_after = await run_persona_evolution(ACTOR_MAIN_AI, trigger="scheduled", _window_override=win)
        dup_ma_after = await run_micro_anchor_review(ACTOR_MAIN_AI, trigger="scheduled", _window_override=win)
        self.assertEqual(dup_after["status"], "duplicate")
        self.assertEqual(dup_ma_after["status"], "duplicate")

        # 2. 新窗口连续失败达到重试上限后 scheduled 停试，但 manual 仍可触发
        win2 = (now_ts - 7200.0, now_ts - 3600.0, "retry_cap_win")
        async with get_db() as db:
            await db.execute(
                "INSERT INTO messages(id, conv_id, role, content, created_at, ai_feedback_rating, ai_feedback_reason, ai_feedback_updated_at) "
                "VALUES ('m_rt2','c_rt','assistant','回复2',?,?,?,?)",
                (now_ts - 5000.0, "like", "验证上限", now_ts - 5000.0),
            )
            await db.commit()

        for attempt in range(SCHEDULED_MAX_RETRY_ATTEMPTS):
            if attempt > 0:
                async with get_db() as db:
                    await db.execute("UPDATE persona_evolution_runs SET created_at = created_at - 2000 WHERE window_label='retry_cap_win'")
                    await db.commit()
            with patch("persona_evolution._call_actor_model", side_effect=TimeoutError("still timing out")):
                res_fail = await run_persona_evolution(ACTOR_MAIN_AI, trigger="scheduled", _window_override=win2)
                self.assertEqual(res_fail["status"], "failed")

        exhausted = await run_persona_evolution(ACTOR_MAIN_AI, trigger="scheduled", _window_override=win2)
        self.assertEqual(exhausted["status"], "retry_exhausted")

        async def manual_override(actor, messages, model_key):
            return json.dumps({"summary": "手动补跑不受自动退避限制", "should_update": False, "trait_ops": []}, ensure_ascii=False)

        with patch("persona_evolution._call_actor_model", side_effect=manual_override):
            manual_res = await run_persona_evolution(ACTOR_MAIN_AI, trigger="manual", _window_override=win2)
        self.assertEqual(manual_res["status"], "reviewed")

    async def test_concurrent_first_reads_on_legacy_micro_anchor_schema_succeed(self):
        from pathlib import Path
        import tempfile
        from unittest.mock import patch
        import aiosqlite
        import database
        from database import connect_db
        from persona_micro_anchor import get_micro_anchor, list_micro_anchor_runs

        legacy_runs_ddl = """
            CREATE TABLE persona_micro_anchor_runs (
                id TEXT PRIMARY KEY,
                actor TEXT NOT NULL,
                trigger TEXT NOT NULL DEFAULT 'manual',
                status TEXT NOT NULL DEFAULT 'reviewed',
                model TEXT NOT NULL DEFAULT '',
                window_start_ts REAL NOT NULL,
                window_end_ts REAL NOT NULL,
                window_label TEXT NOT NULL DEFAULT '',
                summary_count INTEGER NOT NULL DEFAULT 0,
                feedback_count INTEGER NOT NULL DEFAULT 0,
                before_content TEXT NOT NULL DEFAULT '',
                after_content TEXT NOT NULL DEFAULT '',
                reason TEXT NOT NULL DEFAULT '',
                user_message TEXT NOT NULL DEFAULT '',
                raw_response TEXT NOT NULL DEFAULT '',
                error TEXT NOT NULL DEFAULT '',
                input_fingerprint TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                rolled_back_at REAL
            )
        """

        with tempfile.TemporaryDirectory() as tmp:
            legacy_db = Path(tmp) / "legacy_anchor.db"
            # 1. 验证 database.init_db 在单独旧库启动时直接补齐版本列
            async with connect_db(legacy_db) as db:
                await db.execute("""
                    CREATE TABLE persona_micro_anchors (
                        actor TEXT PRIMARY KEY,
                        content TEXT NOT NULL DEFAULT '',
                        updated_by TEXT NOT NULL DEFAULT 'manual',
                        last_reason TEXT NOT NULL DEFAULT '',
                        updated_at REAL NOT NULL,
                        version INTEGER NOT NULL DEFAULT 0
                    )
                """)
                await db.execute(legacy_runs_ddl)
                await db.commit()

            with patch.object(database, "DB_PATH", legacy_db):
                await database.init_db()
                async with database.get_db() as db:
                    cur = await db.execute("PRAGMA table_info(persona_micro_anchor_runs)")
                    cols_after_init = {row[1] for row in await cur.fetchall()}
                self.assertIn("before_version", cols_after_init)
                self.assertIn("after_version", cols_after_init)

                # 2. 退回旧表结构（缺 before_version / after_version）后，双连接并发首访必须零错误通过
                async with database.get_db() as db:
                    await db.execute("DROP TABLE IF EXISTS persona_micro_anchor_runs")
                    await db.execute(legacy_runs_ddl)
                    await db.commit()

                real_execute = aiosqlite.Connection.execute
                both_checked = asyncio.Event()
                barrier_hits: list[set[str]] = []

                async def gated_execute(self, sql, *args, **kwargs):
                    cur = await real_execute(self, sql, *args, **kwargs)
                    if sql == "PRAGMA table_info(persona_micro_anchor_runs)" and len(barrier_hits) < 2:
                        orig_fetchall = cur.fetchall

                        async def barrier_fetchall():
                            rows = await orig_fetchall()
                            if len(barrier_hits) < 2:
                                barrier_hits.append({row[1] for row in rows})
                                if len(barrier_hits) == 2:
                                    both_checked.set()
                                await asyncio.wait_for(both_checked.wait(), timeout=2.0)
                            return rows

                        cur.fetchall = barrier_fetchall
                    return cur

                with patch.object(aiosqlite.Connection, "execute", gated_execute):
                    anchor_res, runs_res = await asyncio.gather(
                        get_micro_anchor(ACTOR_MAIN_AI),
                        list_micro_anchor_runs(ACTOR_MAIN_AI),
                    )

                self.assertEqual(2, len(barrier_hits))
                self.assertFalse(any("before_version" in cols for cols in barrier_hits))
                self.assertEqual(ACTOR_MAIN_AI, anchor_res["actor"])
                self.assertEqual([], runs_res)


if __name__ == "__main__":
    unittest.main()
