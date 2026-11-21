"""统一的 SQLite 连接工厂。

当前主库是 journal_mode=delete，写事务会独占全库；没有 busy_timeout 的连接，
并发写会直接抛 "database is locked"。这里统一给足等待时间，让写请求排队而不是失败。

单独成模块是为了只依赖 aiosqlite 与 config，任何业务模块都能安全引入，
不会和 database.py 形成循环导入。
"""
import aiosqlite

# 并发写等待上限（秒）
DB_BUSY_TIMEOUT_SECONDS = 15


def connect_db(path=None, **kwargs):
    """返回一条带 busy_timeout 的数据库连接。

    path 省略时使用主库 DB_PATH；其它独立子库可显式传自己的路径。
    调用方应尽量显式传自己的模块级 DB_PATH，测试里改模块变量才会生效。
    """
    if path is None:
        # 运行时再取，避免 import 期就固定住当时的路径
        from config import DB_PATH
        path = DB_PATH
    return aiosqlite.connect(str(path), timeout=DB_BUSY_TIMEOUT_SECONDS, **kwargs)
