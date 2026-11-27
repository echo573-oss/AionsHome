# AionsHome 长期优化待办清单

记录排查过但属于中长期架构演进、或依赖特定前置条件（例如先换完壁纸、先积累满 90 天数据）再动手的优化项目，避免在 [AGENTS.md](../AGENTS.md) 里混入需求池占用工程规则篇幅。除非用户明确点名开工，编码 Agent 不要顺手执行本清单里的项目。

---

## 待规划 / 长期优化项目

### 1. 图片 / 壁纸 / 静态资源加载体系（等你换完背景后开工）
- **现状**：`public/` 约 85.8 MB、`aion-chat/static/` 约 10.0 MB，PC 与 Android WebView 均需拉取。
- **规划方向**：
  - 优先做成随上传/换图自动生效的机制（例如后台或上传时自动生成缩略图 / WebP 版本，列表与背景先用轻量版、原图按需加载），避免每次手动换图都要重复压一遍。
  - 先用真机/本地实测 Android 端冷启动与二次打开各自实际下载了哪些资源，再决定是否要调整资源打包或服务端缓存边界（改动前禁止直接破坏现有的 `/static/*` 与 `test_asset_manifest.py` 校验机制）。
- **关联位置**：[aion-chat/static/](../aion-chat/static/)、[aion-chat/asset_manifest.py](../aion-chat/asset_manifest.py)、[aion-chat/test_asset_manifest.py](../aion-chat/test_asset_manifest.py)、[public/](../public/)。

### 2. 长会话前端“虚拟列表 / DOM 回收”
- **现状**：私聊流式吐字已有逐帧合批，但单一会话往上翻加载上百上千条历史消息（含图片、Markdown 拆段气泡、语音与卡片）后，页面 DOM 节点持续累积，手机 WebView 滚动与重绘仍会逐渐变沉。
- **规划方向**：给私聊与聊天室列表引入可视区外消息折叠 / 轻量虚拟滚动回收，保持千条级会话的滚动与切换轻快。
- **关联位置**：[aion-chat/static/chat.js](../aion-chat/static/chat.js)、[aion-chat/static/chatroom.js](../aion-chat/static/chatroom.js)。

### 3. SQLite 并发模式评估（WAL）与状态锚点收拢
- **现状**：[aion-chat/db_connection.py](../aion-chat/db_connection.py) 当前保持 `journal_mode=delete`（靠 15 秒 `busy_timeout` 排队写入），同时 [aion-chat/main.py](../aion-chat/main.py) 常驻 10+ 后台循环；主私聊总结锚点仍在独立 JSON 文件 `digest_anchor.json`（非原子写与备份成对约束见 [aion-chat/backup_service.py](../aion-chat/backup_service.py)）。
- **前置门禁**：切 WAL 前必须在 `chat.db` 副本上完成并发读写压力测试、在线 `Connection.backup()` 快照校验与进程强杀恢复验证；未充分验证前禁止直接改生产日志模式。同时评估把主私聊锚点迁入 SQLite 事务、逐步由 [aion-chat/database.py](../aion-chat/database.py) 的 `SCHEMA_VERSION` 管理表迁移。

### 4. AGY CLI 前后台物理隔离（真正并发）
- **现状**：[aion-chat/antigravity_cli.py](../aion-chat/antigravity_cli.py) 已支持前台聊天高优先级插队，但服务进程内仍通过 `_requests` 保持单路串行；若自主行动进心树跑 Opus（最多可达 20 轮），当前正在执行的那一轮完成前，聊天室 Lumi 仍需要等待。
- **规划方向**：若后续实际使用中频繁感到被心树或后台任务拖慢，再评估拆出独立的后台 AGY 工作区与进程池，从根本上消除前后台相互等待。

### 5. 核心大文件渐进式拆分与旧备份清理
- **现状**：前端 [chatroom.js](../aion-chat/static/chatroom.js)（约 357 KB）、[chat.js](../aion-chat/static/chat.js)（约 302 KB），后端 [routes/chatroom.py](../aion-chat/routes/chatroom.py)（约 241 KB）、[routes/chat.py](../aion-chat/routes/chat.py)（约 235 KB），以及 [window_toc.py](../aion-chat/window_toc.py)、[autonomy.py](../aion-chat/autonomy.py)、[ai_providers.py](../aion-chat/ai_providers.py)、[memory.py](../aion-chat/memory.py) 均在 100 KB 以上；同时仓库中仍残留 `aion-chat/_ondemand_tts_backup/` 旧版本备份。
- **规划方向**：不一次推倒重来，按清晰边界渐进拆分（例如抽离私聊/聊天室共用的流式渲染、SSE 消费者与系统日志渲染逻辑，注意兼顾测试切片边界），并确认无引用后清理 `_ondemand_tts_backup/`。

### 6. 全链路“小家体检 / 耗时观测”轻量面板
- **现状**：系统日志弹窗目前已展示 CLI 会话复用率、缓存 token 命中率、累计节省字数与工具执行耗时，`/api/system-logs/cache-stats` 可读实时汇总。
- **规划方向**：扩展记录每轮完整耗时拆解（上下文加载耗时 / 排队等待耗时 / 模型首字 TTFT / 流式总耗时）、各后台任务最近运行状态与耗时、向量召回延迟和 `chat.db` 体积变化，方便快速定位卡顿源头。
- **关联位置**：[aion-chat/reply_timing.py](../aion-chat/reply_timing.py)、[aion-chat/system_logs.py](../aion-chat/system_logs.py)。

### 7. 测试基线分层提速与漂移修复
- **现状**：目前已有约 283 个 Python 测试与 113 个 JS 测试，全量运行约 9 分钟；另有个别历史用例随前端初始化调整产生漂移（例如 [aion-chat/test_chat_initial_conversation.js](../aion-chat/test_chat_initial_conversation.js) 的 VM 桩缺 `window.addEventListener`），且 [aion-chat/test_asset_manifest.py](../aion-chat/test_asset_manifest.py) 因未显式 `import pytest` 不会被 [scripts/run-tests.ps1](../scripts/run-tests.ps1) 的 `-Suite pytest` 自动扫出。
- **规划方向**：修回漂移旧基线、完善 pytest 收集扫描，并将测试分层为“快单测”与“慢集成测”以缩短日常回归耗时。

### 8. 长期记忆周 / 月压缩实战调优（数据满 90 天后）
- **现状**：[aion-chat/memory_compression.py](../aion-chat/memory_compression.py) 的日历三级阶梯已上线运行，日记忆压缩已开始累积产物，但最早数据尚未跨过 90 天 / 365 天门槛，周压缩与月压缩尚未进入实战验证期。
- **规划方向**：待首批周压缩（90 天）实际触发并产出后，抽查压缩质量与后续向量召回准确度，再微调提示词、重要性衰减与冷热分层权重。

### 9. 主题记忆整理、个人思想发展史与 Obsidian 笔记接入
- **定稿设计**：已完成与 Codex 双盲对审后的完整蓝图（共享适配底座 `memory_store.py` + 5 张独立共享新表 + 日历压缩顺手分流留锚点 + 历史旧卡只读回溯 + 个人思想脉络与自然召回），详见 [memory-topics-and-thought-graph-design.md](memory-topics-and-thought-graph-design.md)。
- **Obsidian 后续待办**：第一阶段暂不接 Obsidian 笔记同步，待小家内主题与思想脉络跑稳后再按 [obsidian-thought-graph-backlog.md](obsidian-thought-graph-backlog.md) 分两期接入（手选段落导出/导入 → 白名单只读增量索引 + 可选收件箱导出），绝不改写已有手写笔记。

---

## 最近已完成的一批性能与稳定性基线（2026-11 归档记录）

以下项目已完成并提交至本地 `main`，不再列入待办：
- `83ab2da` — AGY CLI 串行队列增加前台聊天高优先级插队调度
- `de1a4de` — 高频 HTTP 模型与语音请求复用共享连接池
- `74a8bde` — NumPy 向量化加速记忆余弦召回与主动搜索
- `1e27b89` — 向量查询增加短时内存缓存与并发请求合并
- `da9f227` — WebSocket 并发广播超时隔离与断连清理
- `f391f0b` — 流式模型多模态附件编码移出主事件循环
- `629b962` — 定位、基金与 MCP 配置文件统一改为原子替换写入
- `3513d08` — 每轮聊天上下文片段并行加载与 `recent_thoughts` 热路径只读化
- `fab60dc` — 私聊流式输出与 `scrollBottom()` 逐帧 `requestAnimationFrame` 合批
- `f52ea19` — 隔离后台自主思考与工具二次调用保护 CLI 热会话，并将位置与健康信息纳入慢变去重
- `a088660` — 新增 `/api/system-logs/cache-stats` 并在私聊/聊天室系统日志展示复用率与缓存命中百分比
