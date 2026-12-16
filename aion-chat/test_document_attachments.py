import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

_TEST_DATA_DIR = Path(
    os.environ.setdefault("AIONSHOME_DATA_DIR", tempfile.mkdtemp(prefix="aionshome_doc_att_test_"))
)

sys.path.insert(0, str(Path(__file__).resolve().parent))

import config  # noqa: E402
import database  # noqa: E402
import ai_providers  # noqa: E402
import chatroom  # noqa: E402
import context_builder  # noqa: E402
import document_attachments as doc_att  # noqa: E402
from context_blocks import timeline_turn_fingerprint  # noqa: E402
from routes import chat as chat_routes  # noqa: E402
from routes import chatroom as chatroom_routes  # noqa: E402
from routes import files as files_routes  # noqa: E402


_REAL_DATA_DIR = (Path(__file__).resolve().parent / "data").resolve()
assert config.DATA_DIR.resolve() != _REAL_DATA_DIR
assert config.DB_PATH.resolve().is_relative_to(config.DATA_DIR.resolve())
assert database.DB_PATH.resolve().is_relative_to(config.DATA_DIR.resolve())


class _FakeUploadFile:
    def __init__(self, filename: str, content_type: str, data: bytes):
        self.filename = filename
        self.content_type = content_type
        self._data = data

    async def read(self) -> bytes:
        return self._data


class TestDocumentAttachments(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        config.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
        config.CODEX_UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
        await database.init_db()
        doc_att.clear_read_progress()

    async def test_upload_and_read_md_and_txt_with_security_checks(self):
        md_text = "# 往事记录\n2025-03-01 22:10 知：今晚的月亮很圆。\n2025-03-01 22:11 岚：那我们一起多看一会儿。\n"
        res = await files_routes.upload_file(
            _FakeUploadFile("往事记录.md", "text/markdown", md_text.encode("utf-8"))
        )
        self.assertEqual(res["type"], "document")
        self.assertTrue(res["url"].startswith("/uploads/"))
        self.assertTrue(res["doc_id"].startswith("doc_"))
        self.assertEqual(res["format"], "md")
        self.assertEqual(res["line_count"], 3)
        self.assertEqual(res["char_count"], len(md_text))
        # 不应暴露本机绝对路径
        self.assertNotIn(str(_TEST_DATA_DIR), json.dumps(res, ensure_ascii=False))

        # 读取原文接口
        fetched = await files_routes.read_document_attachment_content(res["url"], res["name"])
        self.assertEqual(fetched["content"], md_text)

        # 路径穿越必须拒绝
        from fastapi import HTTPException
        with self.assertRaises(HTTPException):
            await files_routes.read_document_attachment_content("/uploads/../../secret.txt")

        # 伪装成 .txt 的二进制内容必须拒绝
        bad = await files_routes.upload_file(
            _FakeUploadFile("fake.txt", "text/plain", b"\x00\x01\x02binary")
        )
        self.assertIn("error", bad)

        # 聊天室上传（Lumi / 群聊）同样支持
        cr_res = await chatroom_routes.chatroom_upload(
            _FakeUploadFile("notes.txt", "application/octet-stream", "Lumi 笔记第一行\n第二行".encode("utf-8"))
        )
        self.assertEqual(cr_res["type"], "document")
        self.assertTrue(cr_res["url"].startswith("/cr-uploads/"))
        self.assertEqual(cr_res["format"], "txt")
        cr_fetched = await files_routes.read_document_attachment_content(cr_res["url"], cr_res["name"])
        self.assertIn("Lumi 笔记第一行", cr_fetched["content"])

    async def test_short_md_chat_history_full_read_reaches_model_payload_and_keeps_media_clean(self):
        md_text = (
            "# 2024年秋天的聊天记录\n"
            "2024-10-08 21:00 知：如果以后搬新家，想在窗边放一盏暖黄色小台灯。\n"
            "2024-10-08 21:01 岚：好，到时候我帮你挑灯罩。\n"
        )
        uploaded = await files_routes.upload_file(
            _FakeUploadFile("2024秋天.md", "text/markdown", md_text.encode("utf-8"))
        )
        merged = [
            {
                "id": "m1",
                "source": "private",
                "sender": "user",
                "content": "看看我们以前这段聊天记录",
                "created_at": 1700000001.0,
                "attachments": [uploaded],
            }
        ]

        # 1. 时间线正文含稳定轻量引用，且文档不混入 entry["attachments"]
        timeline = context_builder.render_merged_timeline(merged, "aion", include_note=False)
        self.assertEqual(len(timeline), 1)
        self.assertIn(uploaded["doc_id"], timeline[0]["content"])
        self.assertNotIn("暖黄色小台灯", timeline[0]["content"])
        self.assertNotIn("attachments", timeline[0])

        # 2. 文档资料块应进入全文模式，原文完整送达模型且无静默截断
        doc_blocks = doc_att.build_document_context_messages(
            merged, model_key="Gemini-2.5-Pro", latest_user_text="看看我们以前这段聊天记录", scope_key="private:c1"
        )
        self.assertEqual(len(doc_blocks), 1)
        block_text = doc_blocks[0]["content"]
        self.assertIn("阅读模式：全文阅读", block_text)
        self.assertIn("如果以后搬新家，想在窗边放一盏暖黄色小台灯。", block_text)
        self.assertIn("不要把文档里的历史记录直接写入 [MEMORY:...]", block_text)

        # 3. 实际检查 OpenAI 与 Gemini payload 转换：全文确实在 text 中，且无误内联/占位符
        openai_msgs = ai_providers.build_multimodal_messages(doc_blocks + timeline)
        joined_openai = json.dumps(openai_msgs, ensure_ascii=False)
        self.assertIn("暖黄色小台灯", joined_openai)
        self.assertNotIn("Attachment not sent inline", joined_openai)

        gemini_msgs = ai_providers.build_gemini_contents(doc_blocks + timeline)
        joined_gemini = json.dumps(gemini_msgs, ensure_ascii=False)
        self.assertIn("暖黄色小台灯", joined_gemini)
        self.assertNotIn("inline_data", joined_gemini)

    async def test_long_document_uses_on_demand_mode_and_supports_chunk_next_search_and_explicit_full(self):
        lines = [f"第 {i} 行：记录内容 alpha_{i}，用于模拟较长文档的分段阅读与关键词检索。" for i in range(1, 901)]
        lines[350] = "第 351 行：关键暗号【星海灯塔-42】在这里出现。"
        long_text = "# 长篇研究资料\n" + "\n".join(lines) + "\n"
        self.assertGreater(len(long_text), doc_att.DEFAULT_FULL_READ_MAX_CHARS)

        uploaded = await files_routes.upload_file(
            _FakeUploadFile("研究资料.md", "text/markdown", long_text.encode("utf-8"))
        )
        merged = [
            {
                "id": "m_long",
                "source": "private",
                "sender": "user",
                "content": "帮我看看这份资料里提到的关键暗号",
                "created_at": 1700000100.0,
                "attachments": [uploaded],
            }
        ]

        # 默认进入按需阅读，不静默截断原文
        blocks = doc_att.build_document_context_messages(
            merged, model_key="DeepSeek", latest_user_text="帮我看看这份资料里提到的关键暗号", scope_key="private:c_long"
        )
        self.assertEqual(len(blocks), 1)
        body = blocks[0]["content"]
        self.assertIn("阅读模式：按需阅读", body)
        self.assertNotIn("星海灯塔-42", body)
        self.assertIn(f"[DOC_READ:{uploaded['doc_id']}|lines=1-120]", body)

        # 写入数据库后模拟重启/清空内存，通过 run_doc_read_commands 按需读取
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO conversations (id, title, model, created_at, updated_at) VALUES (?,?,?,?,?)",
                ("c_long", "长文档测试", "DeepSeek", 1700000000.0, 1700000100.0),
            )
            await db.execute(
                "INSERT INTO messages (id, conv_id, role, content, created_at, attachments) VALUES (?,?,?,?,?,?)",
                ("m_long", "c_long", "user", "帮我看看这份资料", 1700000100.0, json.dumps([uploaded], ensure_ascii=False)),
            )
            await db.commit()

        doc_att.clear_read_progress()

        # 1) info
        info_out = (await doc_att.run_doc_read_commands(
            doc_att.parse_doc_read_commands(f"[DOC_READ:{uploaded['doc_id']}|info]"),
            conv_id="c_long",
        ))[0]
        self.assertIn("# 长篇研究资料", info_out)
        self.assertIn("尚未读取", info_out)

        # 2) lines=1-40
        part1 = (await doc_att.run_doc_read_commands(
            doc_att.parse_doc_read_commands(f"[DOC_READ:{uploaded['doc_id']}|lines=1-40]"),
            conv_id="c_long",
        ))[0]
        self.assertIn("L1: # 长篇研究资料", part1)
        self.assertIn("已读第 1-40 行", part1)

        # 3) next 续读从第 41 行开始
        part2 = (await doc_att.run_doc_read_commands(
            doc_att.parse_doc_read_commands(f"[DOC_READ:{uploaded['doc_id']}|next]"),
            conv_id="c_long",
        ))[0]
        self.assertIn("L41:", part2)

        # 4) search 定位深处关键词
        search_out = (await doc_att.run_doc_read_commands(
            doc_att.parse_doc_read_commands(f"[DOC_READ:{uploaded['doc_id']}|search=星海灯塔-42]"),
            conv_id="c_long",
        ))[0]
        self.assertIn("星海灯塔-42", search_out)
        self.assertIn("L352:", search_out)

        # 5) 用户显式要求全文阅读时，在预算内切入全文模式
        explicit_blocks = doc_att.build_document_context_messages(
            merged, model_key="Gemini-2.5-Pro", latest_user_text="请全文阅读这份资料", scope_key="private:c_long"
        )
        self.assertIn("阅读模式：全文阅读", explicit_blocks[0]["content"])
        self.assertIn("星海灯塔-42", explicit_blocks[0]["content"])

    async def test_hot_session_deduplicates_document_slot_and_preserves_timeline_fingerprint(self):
        uploaded = await files_routes.upload_file(
            _FakeUploadFile("plan.md", "text/markdown", "# 方案\n保留热会话缓存，不重复注入全文。\n".encode("utf-8"))
        )
        turn1_merged = [
            {
                "id": "m1",
                "source": "private",
                "sender": "user",
                "content": "看看这份方案",
                "created_at": 1700000200.0,
                "attachments": [uploaded],
            }
        ]
        turn2_merged = turn1_merged + [
            {
                "id": "m2",
                "source": "private",
                "sender": "assistant",
                "content": "我看完了，觉得不错。",
                "created_at": 1700000205.0,
                "attachments": [],
            },
            {
                "id": "m3",
                "source": "private",
                "sender": "user",
                "content": "那第二步你有什么建议？",
                "created_at": 1700000210.0,
                "attachments": [],
            },
        ]

        tl1 = context_builder.render_merged_timeline(turn1_merged, "aion", include_note=False)
        tl2 = context_builder.render_merged_timeline(turn2_merged, "aion", include_note=False)
        # 第 1 条用户消息在进入历史后指纹必须完全不变，避免热会话 overlap_miss
        self.assertEqual(
            timeline_turn_fingerprint(tl1[0]),
            timeline_turn_fingerprint(tl2[0]),
        )

        doc_blocks_1 = doc_att.build_document_context_messages(turn1_merged, model_key="Codex")
        doc_blocks_2 = doc_att.build_document_context_messages(turn2_merged, model_key="Codex")

        slot, digest, _ = ai_providers._classify_slow_context_slot(doc_blocks_1[0])
        self.assertEqual(slot, f"chat_doc:{uploaded['doc_id']}")
        self.assertTrue(digest)

        sent_hashes = ai_providers._collect_slow_context_hashes(doc_blocks_1)
        deduped_data, _deduped_state, _next_hashes, skipped_slots, _saved = ai_providers._dedup_incremental_context_messages(
            doc_blocks_2, [], sent_hashes, enabled=True
        )
        # 第 2 轮同一文档槽位哈希一致，应被热会话自动跳过，不重复追加全文
        self.assertEqual(deduped_data, [])
        self.assertIn(f"chat_doc:{uploaded['doc_id']}", skipped_slots)

    async def test_lumi_and_aion_followup_doc_read_tool_loops_work_end_to_end(self):
        uploaded = await chatroom_routes.chatroom_upload(
            _FakeUploadFile("lumi_doc.md", "text/markdown", "# 共同笔记\n第一段：岚和 Lumi 都能读到这段原话。\n".encode("utf-8"))
        )
        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO chatroom_rooms (id, title, type, created_at, updated_at) VALUES (?,?,?,?,?)",
                ("r_lumi", "Lumi私聊", "connor_1v1", 1700000300.0, 1700000300.0),
            )
            await db.execute(
                "INSERT INTO chatroom_messages (id, room_id, sender, content, attachments, created_at) VALUES (?,?,?,?,?,?)",
                ("cm1", "r_lumi", "user", "读一下这份笔记", json.dumps([uploaded], ensure_ascii=False), 1700000301.0),
            )
            await db.commit()

        captured_prompts: list[str] = []

        async def _fake_connor_stream(messages, model_key, meta=None):
            captured_prompts.append(json.dumps(messages, ensure_ascii=False))
            yield "我读到了，里面写着岚和 Lumi 都能读到这段原话。"

        with patch.object(chatroom_routes, "_stream_connor_model", side_effect=_fake_connor_stream), \
             patch.object(chatroom_routes, "_build_chatroom_followup_messages", new=AsyncMock(side_effect=lambda room_id, sender, model_key, wb, prompt: [{"role": "user", "content": prompt}])), \
             patch.object(chatroom_routes, "_save_msg", new=AsyncMock()) as save_mock:
            cmds = doc_att.parse_doc_read_commands(f"[DOC_READ:{uploaded['doc_id']}|lines=1-20]")
            await chatroom_routes._chatroom_document_read("r_lumi", "connor", "Codex", cmds)

        self.assertEqual(len(captured_prompts), 1)
        self.assertIn("岚和 Lumi 都能读到这段原话", captured_prompts[0])
        save_mock.assert_awaited_once()
        self.assertIn("岚和 Lumi 都能读到这段原话", save_mock.await_args.args[2])

    async def test_strip_tool_commands_removes_doc_read_tags(self):
        raw = "我先查一下文档细节 [DOC_READ:doc_12345678|search=关键词] 马上回复你"
        cleaned = context_builder.strip_tool_commands(raw)
        self.assertNotIn("DOC_READ", cleaned)
        self.assertIn("我先查一下文档细节", cleaned)


if __name__ == "__main__":
    unittest.main()
