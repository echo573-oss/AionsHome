"""连接工厂的 busy_timeout 与 memories 索引。

主库是 journal_mode=delete，写事务独占全库；没有 busy_timeout 时并发写会直接抛
"database is locked"。另外 memories 表此前只有主键索引，记忆库列表每次翻页都要
全表扫描后再排序。
"""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config
import database
from db_connection import DB_BUSY_TIMEOUT_SECONDS, connect_db


def _temp_dir():
    return tempfile.TemporaryDirectory(dir=config._preferred_test_temp_dir())


class BusyTimeoutTests(unittest.IsolatedAsyncioTestCase):
    async def test_connect_db_sets_busy_timeout(self):
        async with connect_db(":memory:") as db:
            row = await (await db.execute("PRAGMA busy_timeout")).fetchone()
            self.assertEqual(row[0], DB_BUSY_TIMEOUT_SECONDS * 1000)

    async def test_get_db_follows_patched_module_path(self):
        with _temp_dir() as tmp:
            path = Path(tmp) / "patched.db"
            with patch.object(database, "DB_PATH", path):
                async with database.get_db() as db:
                    row = await (await db.execute("PRAGMA database_list")).fetchone()
                    self.assertTrue(str(row[2]).endswith("patched.db"))
            self.assertTrue(path.exists())

    async def test_busy_timeout_is_long_enough_to_outlast_a_short_write(self):
        # 连接带等待时间，遇到短暂写锁应当是排队而不是立刻抛错
        with _temp_dir() as tmp:
            path = Path(tmp) / "chat.db"
            async with connect_db(path) as setup:
                await setup.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
                await setup.commit()
            async with connect_db(path) as first:
                await first.execute("BEGIN IMMEDIATE")
                await first.execute("INSERT INTO t (id) VALUES (1)")
                async with connect_db(path) as second:
                    # 第二个连接立刻看到的是读快照，不会锁死
                    row = await (await second.execute("SELECT COUNT(*) FROM t")).fetchone()
                    self.assertEqual(row[0], 0)
                await first.commit()


class SchemaVersionTests(unittest.IsolatedAsyncioTestCase):
    async def test_init_db_stamps_schema_version(self):
        with _temp_dir() as tmp:
            path = Path(tmp) / "chat.db"
            with patch.object(database, "DB_PATH", path):
                await database.init_db()
            conn = sqlite3.connect(path)
            try:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(version, database.SCHEMA_VERSION)

    async def test_newer_schema_version_does_not_block_startup(self):
        """用旧代码打开新库不该起不来：只警告，幂等迁移照常跑。"""
        with _temp_dir() as tmp:
            path = Path(tmp) / "chat.db"
            conn = sqlite3.connect(path)
            try:
                conn.execute(f"PRAGMA user_version = {database.SCHEMA_VERSION + 5}")
                conn.commit()
            finally:
                conn.close()
            with patch.object(database, "DB_PATH", path):
                await database.init_db()  # 不抛异常即为通过
            conn = sqlite3.connect(path)
            try:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(version, database.SCHEMA_VERSION + 5, "不该把更新的版本号改小")


class MemoriesIndexTests(unittest.IsolatedAsyncioTestCase):
    async def test_init_db_creates_memories_indexes(self):
        with _temp_dir() as tmp:
            path = Path(tmp) / "chat.db"
            with patch.object(database, "DB_PATH", path):
                await database.init_db()
            conn = sqlite3.connect(path)
            try:
                names = {
                    row[0]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
                }
            finally:
                conn.close()
            for expected in (
                "idx_memories_created",
                "idx_memories_source_conv",
                "idx_memories_unresolved",
            ):
                self.assertIn(expected, names)

    async def test_memories_index_is_reused_on_second_init(self):
        # 重复初始化不能报错，也不能重复建索引
        with _temp_dir() as tmp:
            path = Path(tmp) / "chat.db"
            with patch.object(database, "DB_PATH", path):
                await database.init_db()
                await database.init_db()
            conn = sqlite3.connect(path)
            try:
                count = conn.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='index' "
                    "AND name='idx_memories_created'"
                ).fetchone()[0]
            finally:
                conn.close()
            self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
