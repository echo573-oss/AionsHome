"""Small offline checks for the portable novel and chat exports, using invented prose and images."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile
from xml.etree import ElementTree as ET

from PIL import Image
import theater_export as export


class NovelExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        Image.new('RGB', (240, 360), 'lightblue').save(self.root/'scene.webp')
        self.chapters = [
            dict(id='two', number=2, title='星光', status='draft', content='尚未完成的故事', images=[]),
            dict(id='one', number=1, title='初遇', status='ready', content='月光落在窗前。\n\n我们一起出门。',
                 images=[dict(status='ready', after=8, url='/uploads/album/scene.webp', prompt='不应出现在导出里的生图提示词')]),
        ]
        self.roots = {'/uploads/album/':self.root, '/uploads/':self.root/'other'}

    def test_txt_defaults_to_finished_prose_and_explicitly_includes_drafts(self):
        data = export.build_export('月下故事', self.chapters, 'txt', False, self.roots)
        text = data.decode('utf-8-sig')
        self.assertIn('第1章 初遇', text)
        self.assertIn('月光落在窗前。\n\n我们一起出门。', text)
        self.assertNotIn('尚未完成', text)
        self.assertNotIn('生图提示词', text)
        all_text = export.build_export('月下故事', self.chapters, 'txt', True, self.roots).decode('utf-8-sig')
        self.assertLess(all_text.index('初遇'), all_text.index('星光'))
        self.assertIn('未完成', all_text)

    def test_docx_embeds_webp_as_portable_image_between_paragraphs(self):
        data = export.build_export('月下故事', self.chapters, 'docx', False, self.roots)
        with ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual(len([n for n in archive.namelist() if n.startswith('word/media/')]), 1)
            xml = archive.read('word/document.xml')
            root = ET.fromstring(xml)
            ns = {'w':'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
            blocks = root.findall('w:body/w:p', ns)
            content = [(''.join(p.itertext()), bool(p.findall('.//w:drawing', ns))) for p in blocks]
            first = next(i for i,(s,_) in enumerate(content) if '月光落在窗前' in s)
            image = next(i for i,(_,pic) in enumerate(content) if pic)
            second = next(i for i,(s,_) in enumerate(content) if '我们一起出门' in s)
            self.assertLess(first, image)
            self.assertLess(image, second)
            self.assertNotIn('生图提示词', xml.decode())
            self.assertNotIn('TargetMode="External"', archive.read('word/_rels/document.xml.rels').decode())

    def test_missing_or_outside_image_is_reported_and_txt_remains_available(self):
        for url in ['/uploads/album/missing.png', '/uploads/album/../outside.png', 'https://example.com/image.png']:
            self.chapters[1]['images'][0]['url'] = url
            with self.assertRaisesRegex(export.ExportError, '插画'):
                export.build_export('故事', self.chapters, 'docx', False, self.roots)
            self.assertTrue(export.build_export('故事', self.chapters, 'txt', False, self.roots))
        with self.assertRaisesRegex(export.ExportError, '完成'):
            export.build_export('故事', [self.chapters[0]], 'txt', False, self.roots)


class NovelExportRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from test_theater_studio import StudioTests
        await StudioTests.asyncSetUp(self)

    async def asyncTearDown(self):
        from test_theater_studio import StudioTests
        await StudioTests.asyncTearDown(self)

    async def test_route_returns_a_download_without_mutating_the_story(self):
        import theater_studio as studio
        from urllib.parse import unquote
        await studio.change('chapter', content='可分享的正文', status='ready')
        before = await studio.rows('book')
        response = await studio.export_novel('book', 'txt', False)
        self.assertEqual(response.status_code, 200)
        self.assertIn('可分享的正文', response.body.decode('utf-8-sig'))
        self.assertIn('attachment;', response.headers['content-disposition'])
        self.assertIn('Test.txt', unquote(response.headers['content-disposition']))
        self.assertEqual(await studio.rows('book'), before)
        word = await studio.export_novel('book', 'docx', False)
        self.assertTrue(word.body.startswith(b'PK'))


class ChatExportTests(unittest.TestCase):
    def setUp(self):
        variants = [
            {'content': '第一版回复', 'reasoning_content': '第一版思考', 'created_at': 1700000010.0},
            {'content': '第二版回复（旧）', 'reasoning_content': '第二版思考', 'created_at': 1700000020.0},
        ]
        self.messages = [
            {'role': 'system', 'content': '内部系统提示不应导出', 'created_at': 1700000000.0},
            {'role': 'user', 'content': '你好，Raymond。', 'created_at': 1700000005.0},
            {
                'role': 'assistant',
                'content': '第二版回复（已微调）',
                'reasoning_content': '最终思考内容',
                'created_at': 1700000015.0,
                'variants': json.dumps(variants, ensure_ascii=False),
                'variant_index': 1,
            },
        ]

    def test_jsonl_has_no_bom_and_preserves_swipes_and_names(self):
        raw = export.build_chat_export(
            '雨夜会谈',
            self.messages,
            'jsonl',
            character_name='Raymond',
            user_name='小知',
            created_at=1700000000.0,
            include_swipes=True,
            include_reasoning=False,
        )
        self.assertFalse(raw.startswith(b'\xef\xbb\xbf'))
        lines = [json.loads(line) for line in raw.decode('utf-8').splitlines() if line.strip()]
        self.assertEqual(len(lines), 3)
        header, user_msg, ai_msg = lines
        self.assertEqual(header['user_name'], '小知')
        self.assertEqual(header['character_name'], 'Raymond')
        self.assertEqual(header['chat_metadata'], {})
        self.assertTrue(header['create_date'].endswith('Z'))

        self.assertEqual(user_msg['name'], '小知')
        self.assertTrue(user_msg['is_user'])
        self.assertFalse(user_msg['is_system'])
        self.assertEqual(user_msg['mes'], '你好，Raymond。')

        self.assertEqual(ai_msg['name'], 'Raymond')
        self.assertFalse(ai_msg['is_user'])
        self.assertFalse(ai_msg['is_system'])
        self.assertEqual(ai_msg['mes'], '第二版回复（已微调）')
        self.assertEqual(ai_msg['swipe_id'], 1)
        self.assertEqual(ai_msg['swipes'], ['第一版回复', '第二版回复（已微调）'])
        self.assertEqual(len(ai_msg['swipe_info']), 2)
        self.assertNotIn('reasoning', ai_msg['extra'])

    def test_jsonl_options_for_swipes_and_reasoning(self):
        raw_no_swipes = export.build_chat_export(
            '雨夜会谈',
            self.messages,
            'jsonl',
            character_name='Raymond',
            user_name='小知',
            include_swipes=False,
            include_reasoning=True,
        )
        lines = [json.loads(line) for line in raw_no_swipes.decode('utf-8').splitlines() if line.strip()]
        ai_msg = lines[2]
        self.assertNotIn('swipes', ai_msg)
        self.assertNotIn('swipe_id', ai_msg)
        self.assertEqual(ai_msg['extra']['reasoning'], '最终思考内容')
        self.assertEqual(ai_msg['extra']['reasoning_type'], 'model')

        raw_both = export.build_chat_export(
            '雨夜会谈',
            self.messages,
            'jsonl',
            character_name='Raymond',
            user_name='小知',
            include_swipes=True,
            include_reasoning=True,
        )
        ai_both = [json.loads(line) for line in raw_both.decode('utf-8').splitlines() if line.strip()][2]
        self.assertEqual(ai_both['swipe_info'][0]['extra']['reasoning'], '第一版思考')
        self.assertEqual(ai_both['swipe_info'][1]['extra']['reasoning'], '最终思考内容')

    def test_txt_export_and_error_cases(self):
        txt = export.build_chat_export(
            '雨夜会谈',
            self.messages,
            'txt',
            character_name='Raymond',
            user_name='小知',
        ).decode('utf-8-sig')
        self.assertIn('雨夜会谈', txt)
        self.assertIn('小知：\n你好，Raymond。', txt)
        self.assertIn('Raymond：\n第二版回复（已微调）', txt)
        self.assertNotIn('内部系统提示', txt)

        with self.assertRaises(export.ExportError):
            export.build_chat_export('空对话', [], 'jsonl')
        with self.assertRaises(export.ExportError):
            export.build_chat_export('格式错误', self.messages, 'docx')


class ChatExportRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import config
        import database
        from routes import theater as route

        self.config = config
        self.database = database
        self.route = route
        self.td = tempfile.TemporaryDirectory()
        root = Path(self.td.name).resolve()
        self.old_paths = (config.DATA_DIR, config.DB_PATH, database.DB_PATH, route.DATA_DIR)
        config.DATA_DIR = root
        config.DB_PATH = root / 'chat.db'
        database.DB_PATH = config.DB_PATH
        route.DATA_DIR = root
        self.assertTrue(config.DATA_DIR.resolve().is_relative_to(root))
        self.assertTrue(config.DB_PATH.resolve().is_relative_to(root))
        self.assertTrue(database.DB_PATH.resolve().is_relative_to(root))
        await database.init_db()

        async with database.get_db() as db:
            await db.execute(
                "INSERT INTO theater_conversations (id, title, persona_id, model, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?)",
                ('tc_exp_1', '晚宴之后', 'p_old', 'gemini-3-flash', 1700000000.0, 1700000020.0),
            )
            await db.execute(
                "INSERT INTO theater_messages (id, conv_id, role, content, created_at) VALUES (?,?,?,?,?)",
                ('m_u1', 'tc_exp_1', 'user', '今晚月色不错。', 1700000005.0),
            )
            variants = [
                {'content': '确实。', 'reasoning_content': '', 'created_at': 1700000010.0},
                {'content': '别靠窗边太近。', 'reasoning_content': '', 'created_at': 1700000015.0},
            ]
            await db.execute(
                "INSERT INTO theater_messages (id, conv_id, role, content, created_at, variants, variant_index) "
                "VALUES (?,?,?,?,?,?,?)",
                ('m_a1', 'tc_exp_1', 'assistant', '别靠窗边太近。', 1700000015.0,
                 json.dumps(variants, ensure_ascii=False), 1),
            )
            await db.execute(
                "INSERT INTO theater_conversations (id, title, persona_id, model, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?)",
                ('tc_empty', '空剧场', '', 'gemini-3-flash', 1700000000.0, 1700000000.0),
            )
            await db.commit()

        self.patches = [
            patch.object(route, '_load_personas', return_value=[{'id': 'p_old', 'name': '默认角色'}]),
            patch.object(route, 'load_worldbook', return_value={'user_name': '测试玩家'}),
        ]
        for p in self.patches:
            p.start()

    async def asyncTearDown(self):
        for p in self.patches:
            p.stop()
        self.config.DATA_DIR, self.config.DB_PATH, self.database.DB_PATH, self.route.DATA_DIR = self.old_paths
        self.td.cleanup()

    async def test_route_exports_jsonl_with_character_override_without_mutating_db(self):
        from urllib.parse import unquote

        async with self.database.get_db() as db:
            cur = await db.execute("SELECT id, content FROM theater_messages WHERE conv_id='tc_exp_1' ORDER BY created_at")
            before = await cur.fetchall()

        resp = await self.route.export_conversation('tc_exp_1', format='jsonl', character_name='Raymond')
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.body.startswith(b'\xef\xbb\xbf'))
        disp = unquote(resp.headers['content-disposition'])
        self.assertIn('Raymond - 晚宴之后.jsonl', disp)
        lines = [json.loads(line) for line in resp.body.decode('utf-8').splitlines() if line.strip()]
        self.assertEqual(lines[0]['character_name'], 'Raymond')
        self.assertEqual(lines[0]['user_name'], '测试玩家')
        self.assertEqual(lines[1]['mes'], '今晚月色不错。')
        self.assertEqual(lines[2]['name'], 'Raymond')
        self.assertEqual(lines[2]['swipes'], ['确实。', '别靠窗边太近。'])

        async with self.database.get_db() as db:
            cur = await db.execute("SELECT id, content FROM theater_messages WHERE conv_id='tc_exp_1' ORDER BY created_at")
            after = await cur.fetchall()
        self.assertEqual(before, after)

    async def test_route_errors_on_missing_or_empty_conversation(self):
        from fastapi import HTTPException

        with self.assertRaises(HTTPException) as ctx_missing:
            await self.route.export_conversation('not_exist', format='jsonl')
        self.assertEqual(ctx_missing.exception.status_code, 404)

        with self.assertRaises(HTTPException) as ctx_empty:
            await self.route.export_conversation('tc_empty', format='jsonl')
        self.assertEqual(ctx_empty.exception.status_code, 409)


if __name__ == '__main__':
    unittest.main()
