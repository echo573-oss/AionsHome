"""私聊同步架构演进压力测试与专项边界验收。

定位：专项深度验证（不放进 -Profile fast），用于验证本轮设计对后续演进的支撑度：
1. 下一阶段（生成生命周期 CAS 门禁 + 独立事件消费者）的事务组合能力；
2. 可插拔器物附件透传与写入口“只减不增”防回退基线；
3. 第 3 人格接入（身份、语音路由、记忆覆盖隔离）与核心无外围循环依赖验收标准。
"""
import ast
import importlib
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config
import database
import expressive_voice
import memory_coverage
import private_messages
from routes import sync as sync_routes


# 第一阶段审定基线：允许存量直接写 messages SQL 的非测试文件集合（只减不增）。
_AUDITED_PHASE1_MESSAGES_SQL_FILES = frozenset({
    "autonomy_state.py",
    "billiards/reports.py",
    "camera.py",
    "cancelled_reply.py",
    "compositions.py",
    "date_theater.py",
    "expressive_voice.py",
    "game_invites.py",
    "homecoming/return_importer.py",
    "kitchen.py",
    "kitchen_sentinel.py",
    "location.py",
    "lounge_visit_status.py",
    "monthly_chat_archive.py",
    "private_messages.py",
    "proactive_companionship.py",
    "routes/chat.py",
    "routes/files.py",
    "routes/web_cards.py",
    "rps.py",
    "svakom_ai.py",
    "taobao_notifications.py",
    "wish_pool.py",
})

# 独立卫星库也存在同名 messages 表，不计入主库私聊消息表。
_SATELLITE_MESSAGES_TABLES = frozenset({
    "eval_memory_ruler.py",
    "qq_social/store.py",
    "repair_store.py",
})

_STATIC_MESSAGES_SQL = re.compile(
    r"(?i)\b(?:insert(?:\s+or\s+\w+)?|replace)\s+into\s+messages\b"
    r"|\bupdate\s+messages\b|\bdelete\s+from\s+messages\b"
)
_DYNAMIC_SQL_PREFIX = re.compile(
    r"(?i)\b(?:insert(?:\s+or\s+\w+)?|replace)\s+into\s+$|\bupdate\s+$|\bdelete\s+from\s+$"
)


def _find_direct_messages_sql_files(root: Path) -> set[str]:
    found = set()
    for path in sorted(root.rglob("*.py")):
        if "_ondemand_tts_backup" in path.parts or path.name.startswith("test_"):
            continue
        rel = path.relative_to(root).as_posix()
        if rel in _SATELLITE_MESSAGES_TABLES:
            continue
        tree = ast.parse(path.read_text("utf-8"))
        constants = [
            node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        ]
        if any(_STATIC_MESSAGES_SQL.search(text) for text in constants):
            found.add(rel)
            continue
        # 仅当同一函数内同时选择 messages / chatroom_messages 表名且拼装动态写 SQL 时计入。
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            fn_strs = {
                node.value for node in ast.walk(fn)
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
            }
            if not ({"messages", "chatroom_messages"} <= fn_strs):
                continue
            for node in ast.walk(fn):
                if isinstance(node, ast.JoinedStr):
                    for idx, part in enumerate(node.values):
                        if not (isinstance(part, ast.Constant) and isinstance(part.value, str)):
                            continue
                        if not _DYNAMIC_SQL_PREFIX.search(part.value):
                            continue
                        # 跳过明确的 FTS 索引表变量（如 {fts_table}），只拦截指向主消息表的动态写。
                        nxt = node.values[idx + 1] if idx + 1 < len(node.values) else None
                        if isinstance(nxt, ast.FormattedValue) and isinstance(nxt.value, ast.Name):
                            if nxt.value.id == "fts_table":
                                continue
                        found.add(rel)
                        break
    return found


class PrivateSyncEvolutionStressTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp_root = Path(tmp.name).resolve()
        self.db_path = self.tmp_root / "evolution.db"
        for item in (
            patch.object(config, "DB_PATH", self.db_path),
            patch.object(database, "DB_PATH", self.db_path),
        ):
            item.start()
            self.addCleanup(item.stop)
        assert Path(config.DB_PATH).resolve().is_relative_to(self.tmp_root)
        await database.init_db()

    def connect(self):
        return database.connect_db(self.db_path)

    async def test_cas_generation_guard_shares_write_transaction(self):
        """Phase 2 演进验证：过期/已中止晚到回复在同事务 CAS 被拒写，零幽灵同步事件。"""
        async with self.connect() as db:
            await db.execute("INSERT INTO conversations (id, title, created_at, updated_at) VALUES ('c1','t',1,1)")
            await db.execute(
                "CREATE TABLE generation_leases ("
                "scope TEXT PRIMARY KEY, active_generation_id TEXT NOT NULL, status TEXT NOT NULL)"
            )
            await db.execute("INSERT INTO generation_leases VALUES ('private:c1', 'gen_active', 'running')")
            await db.commit()

        async def commit_with_cas(conv_id: str, gen_id: str, msg: dict):
            async with self.connect() as db:
                await db.execute("BEGIN IMMEDIATE")
                row = await (await db.execute(
                    "SELECT active_generation_id, status FROM generation_leases WHERE scope=?",
                    (f"private:{conv_id}",),
                )).fetchone()
                if not row or row[0] != gen_id or row[1] != "running":
                    await db.rollback()
                    return False, None
                event = await private_messages.insert_private_message(db, msg)
                await db.commit()
                return True, event

        ok_stale, ev_stale = await commit_with_cas("c1", "gen_stale", {
            "id": "m_stale", "conv_id": "c1", "role": "assistant",
            "content": "late stale reply", "created_at": 10.0, "attachments": [],
        })
        ok_fresh, ev_fresh = await commit_with_cas("c1", "gen_active", {
            "id": "m_fresh", "conv_id": "c1", "role": "assistant",
            "content": "fresh reply", "created_at": 11.0, "attachments": [],
        })

        self.assertFalse(ok_stale)
        self.assertIsNone(ev_stale)
        self.assertTrue(ok_fresh)
        self.assertEqual(ev_fresh["sync_seq"], 1)

        page = await sync_routes.sync_changes(after=0, limit=10)
        self.assertEqual([e["data"]["id"] for e in page["events"]], ["m_fresh"])

    async def test_pluggable_artifact_attachment_round_trips_db_and_replay(self):
        """器物可插拔验证：未知第三方器物卡片无需修改 private_messages 即可原样落库并补读。"""
        async with self.connect() as db:
            await db.execute("INSERT INTO conversations (id, title, created_at, updated_at) VALUES ('c1','t',1,1)")
            card = {"type": "windowsill_plant_state", "plant_id": "fern_1", "moisture": 0.72}
            event = await private_messages.insert_private_message(db, {
                "id": "m_plant", "conv_id": "c1", "role": "assistant",
                "content": "给蕨类浇过水了", "created_at": 20.0, "attachments": [card],
            })
            await db.commit()

        async with self.connect() as db:
            raw_atts = (await (await db.execute("SELECT attachments FROM messages WHERE id='m_plant'")).fetchone())[0]
        replay = (await sync_routes.sync_changes(after=0, limit=10))["events"][0]
        self.assertIn(card, json.loads(raw_atts))
        self.assertEqual(replay["data"]["attachments"], event["data"]["attachments"])
        self.assertIn(card, replay["data"]["attachments"])

    async def test_third_persona_identity_voice_and_memory_not_hardcoded_to_aion(self):
        """多人格演进验收：第 3 人格接入时，身份、语音路由与记忆覆盖不得被强制覆写为 Aion/main。"""
        async with self.connect() as db:
            await db.execute(
                "INSERT INTO conversations (id, title, created_at, updated_at) VALUES ('conv_lumina','Lumina',1,1)"
            )
            await db.commit()

        raw_msg = {
            "id": "m_lumina_1", "conv_id": "conv_lumina", "role": "assistant",
            "sender": "lumina", "sender_name": "露米娜",
            "content": "晚安呀 [语音|方向=轻声|内容=晚安呀] [NEXT_CHAT:15]",
            "created_at": 100.0, "attachments": [],
        }

        with patch("config.load_worldbook", return_value={"ai_name": "Aion"}), \
             patch.object(expressive_voice, "enabled", return_value=True), \
             patch.object(expressive_voice, "ready", return_value=True) as ready_mock:
            try:
                private_reply = importlib.import_module("private_reply")
                prepared, next_chat = private_reply.prepare_private_reply(raw_msg)
            except ModuleNotFoundError:
                prepared, next_chat = raw_msg, None

            async with self.connect() as db:
                event = await private_messages.insert_private_message(db, prepared)
                refs = ["private:m_lumina_1"]
                covered = await memory_coverage.mark_covered(
                    db, "resident:lumina", refs, memory_id="mem_lumina_1", now=100.0,
                )
                await db.commit()
                main_cov = await memory_coverage.covered_message_ids(db, memory_coverage.OWNER_MAIN, refs)
                lumina_cov = await memory_coverage.covered_message_ids(db, "resident:lumina", refs)

        self.assertEqual(event["data"]["sender"], "lumina")
        self.assertEqual(event["data"]["sender_name"], "露米娜")
        self.assertIsNone(next_chat)
        ready_mock.assert_called_once_with("lumina")
        self.assertEqual(covered, 1)
        self.assertEqual(main_cov, set())
        self.assertEqual(lumina_cov, {"private:m_lumina_1"})


class PrivateSyncArchitectureBoundaries(unittest.TestCase):
    def test_direct_messages_writers_shrink_only_baseline(self):
        """防回退红线：全仓直接写 messages 表的业务文件只允许减少，禁止新增绕过入口。"""
        root = Path(__file__).resolve().parent
        current = _find_direct_messages_sql_files(root)
        added = sorted(current - _AUDITED_PHASE1_MESSAGES_SQL_FILES)
        self.assertEqual(
            added,
            [],
            f"新增了绕过统一边界直接写 messages 表的文件：{added}",
        )

    def test_private_messages_decoupled_from_periphery_and_no_cycle(self):
        """解耦验收标准：核心写入边界不反向依赖外围业务，且无 private_messages ↔ expressive_voice 循环依赖。"""
        root = Path(__file__).resolve().parent
        source = (root / "private_messages.py").read_text("utf-8")
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        periphery = {"expressive_voice", "proactive_companionship", "autonomy_state", "memory", "memory_coverage"}
        self.assertEqual(imported & periphery, set())
        self.assertNotIn("_next_chat_minutes", source)


if __name__ == "__main__":
    unittest.main()
