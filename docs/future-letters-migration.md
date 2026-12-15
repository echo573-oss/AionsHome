# 「寄往以后」模块迁移与可拆卸说明

「寄往以后」按独立、可拆卸的业务模块设计，核心逻辑与持久化完全不依赖现役 AionsHome 的 `chat.db`、人格测试表（`persona_lab_*`）、维修室或 Windows 专属路径。未来迁入新小家（包括 NAS / Linux VPS）时，只需按本文档搬走模块代码与数据并替换薄适配层即可。

## 一、需要搬走的代码、数据与资产

| 类别 | 路径 | 说明 |
| --- | --- | --- |
| 核心业务包（零宿主依赖） | `aion-chat/future_letters/__init__.py`<br>`aion-chat/future_letters/manifest.py`<br>`aion-chat/future_letters/domain.py`<br>`aion-chat/future_letters/store.py`<br>`aion-chat/future_letters/transfer.py`<br>`aion-chat/future_letters/session_runner.py`<br>`aion-chat/future_letters/campaign.py` | 纯 Python 标准库实现：领域状态机、独立 SQLite 持久化、不可变封存触发器、便携 ZIP 导出/导入、隔离写信会话与写信日调度。 |
| 独立数据文件 | `aion-chat/data/future_letters.db`<br>`aion-chat/data/future_letters_attachments/` | 也可直接通过页面「带走与校验 → 导出便携归档包（`.zip`）」迁移，推荐优先使用归档包导入（自动做 SHA-256 完整性校验并支持成员身份映射）。 |
| 前端页面（可复用或重写） | `aion-chat/static/future-letters.html`<br>`aion-chat/static/future-letters.css`<br>`aion-chat/static/future-letters.js` | 原生 HTML/CSS/JS，仅依赖标准 REST 接口 `/api/future-letters/*`。 |
| 核心独立回归测试 | `aion-chat/test_future_letters_core.py` | 零宿主依赖，搬入新仓库后可直接独立运行验证。 |

## 二、需要重新接入的宿主能力（替换 `aionshome_adapter.py`）

现役小家的所有宿主绑定全部收口在 `aion-chat/future_letters/aionshome_adapter.py` 与 `aion-chat/routes/future_letters.py`。迁入新小家时，按 `future_letters/manifest.py` 中的 `FutureLettersHostAdapter` 协议实现以下 5 项宿主端口即可：

1. **`get_data_dir()`**：返回新小家的数据目录（跨平台 `Path`）。
2. **`list_actors()` / `get_actor_display_name()` / `get_persona_context_baseline()`**：提供家庭成员列表与对应人格的基础人设、世界背景。
3. **`validate_locked_model()` / `invoke_locked_private_model()`**：提供私密、一次性、严格锁定模型的调用入口（要求：不落入共享系统日志、不复用主聊天热会话、失败不静默切模型）。
4. **`get_present_context_excerpt()` / `extract_branch_excerpt()` / `sample_random_memory_excerpt()`**：提供只读的近期片段、历史聊天分支与跨时期随机回忆抽样。
5. **`explore_readonly_tool()`**：按角色权限接入只读记忆、日记、共读等探索能力。

若新小家成员 ID 发生变化，在导入便携归档包时传入 `identity_map`（如 `{"aion": "lan_v2"}`）：系统仅更新映射后的读写路由身份，**绝不改写信件原文、历史作者、原始解锁时刻、随机解锁日期或已拆状态**，且原始 `integrity_sha256` 继续校验通过。
