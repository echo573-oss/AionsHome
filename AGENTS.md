# AGENTS.md — AionsHome 工程协作说明

面向在本仓库改代码的 Agent，人也可以读。

## 这份文件的边界

- 只讲**工程约定**：怎么跑、怎么改、哪里别动、已知坑点与架构边界。
- `aion-chat/GEMINI.md` 是给 Gemini CLI 的人设与行为规则（保持角色扮演），**不是**给编码 Agent 的工程指令。做代码改动时不要切换到角色扮演。
- 用户可见的功能用法见 `aion-chat/README.md` 与 `aion-chat/docs/`。
- 长期/后期优化待办清单见 [docs/optimization-backlog.md](docs/optimization-backlog.md)，不在本文件堆叠需求池；除非用户明确要求，不要擅自开工远期项目。

## 项目地图

| 位置 | 作用 |
| --- | --- |
| `aion-chat/` | 主服务：FastAPI + SQLite + WebSocket，端口 8080 |
| `aion-chat/routes/` | HTTP / WS 路由（约 70 个模块） |
| `aion-chat/static/` | 前端页面，原生 JS，无框架、无打包步骤 |
| `AionApp/` | Android WebView 外壳（Java） |
| `AionsHome-Visitor-Lounge/` | 独立的访客会客厅服务，有自己的 `pyproject.toml` 与 `tests/` |
| `AionPet/` | 桌宠素材与 manifest |
| `public/` | 公共静态素材，约 86 MB |
| `vendor/` | 离线安装用的 wheel 包，离线安装脚本依赖它 |
| `scripts/` | 运维脚本 |

## 环境与启停

- Python 3.11，虚拟环境在 `.venv/`（**不在仓库内**，需先跑 `一键安装环境.bat`）。
- 启动：`一键启动.bat`；停止：`一键关闭AionsHome.bat` 或 `scripts/stop-aionshome.ps1`；地址：`http://localhost:8080`。
- **⚠️ 改完代码要用 `重启小家与QQ.bat` 才会真正换进程**：`一键启动.bat` 走 `restart-home-qq.ps1 -StartOnly`，8080 已在监听时**既不杀旧进程也不启新进程**（症状：新能力开关报 `unknown capability`，新路由 404）。换完进程后核对 `GET /api/capabilities` 与进程 `CreationDate`。
- 不要直接在终端跑 `restart-home-qq.ps1`（`Start-Process -RedirectStandardOutput` 会让父进程挂住不退出），用 `.bat` 走正常路径。

## 测试

### 施工策略：默认增量，跑全量前先跟用户确认

- **改哪里就只跑哪里**：优先跑被改模块自己的单测 + 直接相关的回归测试（`-Name test_xxx` 最快；跨模块改动要跑遍直接 `import` 它的模块测试）。
- **发现问题再扩范围**：定位到问题后再扩大到受影响的上游 / 下游。
- **默认不跑全量，跑前先向用户确认**：全量（unittest 约 9 分钟 + pytest + JS）耗时且占着全局串行的 AGY CLI 通道。**"要提交了"不算理由**，提交前验收指的是核对 diff 与文件名，不是重跑测试。
- **每个功能只测一次，写完即测，之后不再重复跑**：一轮改动的增量测试全绿即视为已验证；只有代码又发生新改动时才重跑受影响部分。
- **多 Agent 并行期间避开全量测试**：主工作区会被其它会话 / 工作树同时写入，前端断言容易受别人未提交改动干扰。排查失败先在干净 worktree 上对比 `HEAD` 复现归因。

常用命令：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run-tests.ps1
```

| 用法 | 说明 |
| --- | --- |
| 默认 | 只跑 Python（stdlib `unittest`） |
| `-Suite pytest` | 只跑依赖 pytest 的模块（扫描 `import pytest`） |
| `-Suite js` | 只跑 JavaScript（Node 24 内置 `node:test`） |
| `-Suite all` | unittest + pytest + JavaScript |
| `-Name test_reply_timing` / `-Filter "test_theater*"` | 单个模块 / 按前缀子集 |
| `-Quiet` / `-FailFast` | 只出摘要 / 首个失败即停 |

- **pytest 现状**：`pytest`（9.2.0）已装进 `.venv` 但**不在 `vendor/`**（新机器离线安装后需联网补装）。像 `test_asset_manifest.py` 这类仅用夹具、没写 `import pytest` 的文件不会被 `-Suite pytest` 扫到，需直接跑 `$env:TEMP='D:\Temp'; $env:TMP='D:\Temp'; D:\AionsHome\.venv\Scripts\python.exe -m pytest aion-chat/test_asset_manifest.py -v`。
- **规模与基线**：当前约 283 个 `test_*.py` + 113 个 `test_*.js`。历史有一小批随页面演进产生漂移的既有失败用例，排查时对照 `HEAD` 区分是否本次引入。
- **手工脚本勿改名**：`simulate_home.py` / `simulate_outside.py` 带 `__main__` 守卫只能手动执行，不要改回 `test_` 前缀。
- **测试数据与临时目录完全隔离**：`config._is_test_process()` 与 `run-tests.ps1` 的 `AIONSHOME_DATA_DIR` 会把 `DATA_DIR` 重定向到临时目录，优先使用非系统盘 `D:\Temp`（C 盘空间紧张；手动跑测试脚本也请先设 `$env:TEMP='D:\Temp'; $env:TMP='D:\Temp'`）。
- **勿裸连 `sqlite3.connect(config.DB_PATH)`**：测试进程里的临时库还没有 schema，需先 `await init_db()` 并走 `database.get_db()`。
- **图片合并测试窗口**：测试窗口已放宽到 2.0s，避免慢机器假失败。

## 数据安全（最重要）

- `aion-chat/data/` 是本机**真实聊天记录、记忆与照片**。严禁重置、清空、迁移或顺手整理；实验先复制到临时目录。
- `aion-chat/data/chat.db` 改动任何 schema 前先备份，并在副本上验证。
- 严禁把 `data/` 内容、附件缓存（如 `.codex-attachments/`）、日志、`.env`、证书或凭据提交进 git。

## 改代码的约定

- 注释与用户可见文案用中文，代码标识符用英文。
- 页面保持 HTML / CSS / JS 分离；共享样式与工具放 `common.css` / `common.js`。
- 新接口放 `routes/`，不要继续往 `main.py` 堆。
- 改业务行为默认配测试。
- **改了 `static/` 下的 js / css，要顺手 bump 引用处的 `?v=` 版本号**（`YYYYMMDD-<sha256[:6]>`，可参考 `scripts/bump-static-versions.py`）：不 bump 会导致浏览器与 Android WebView 继续吃旧缓存。Android 端仅 `common.js` / `common.css` / `video-call.js` 有本地副本，`chat.js` / `chatroom.js` 等走服务端，bump `?v=` 即可生效。
- **巨型核心文件渐进式拆分与整合**：`static/chatroom.js`（~357 KB）、`static/chat.js`（~302 KB）、`routes/chatroom.py`（~241 KB）、`routes/chat.py`（~235 KB）以及超过 100 KB 的 `window_toc.py`、`autonomy.py`、`ai_providers.py`、`memory.py` 严禁做冒险的“一次性整文件重写”，但在日常改功能或修 bug 时应顺带观察是否触及清晰可复用的模块边界（如私聊/聊天室共用逻辑、纯算法/存储/索引核与路由/WS 壳分离）；若正好涉及，优先把对应职责渐进抽离或整合到独立小模块，并在原模块保留向后兼容导出，避免继续往大文件堆代码。同时注意 `aion-chat/_ondemand_tts_backup/` 为旧版本备份副本，排查和搜索时勿误改。
- **汇报用大白话**：每次更新完向用户汇报时简短说明「改了什么效果、需不需要重启/怎么用、测试结果」，少堆冗长术语。

## 已知结构陷阱（动手前先确认路径）

1. **29 对同名模块**：`aion-chat/X.py` 与 `aion-chat/routes/X.py` 并存（如 `chatroom`、`kitchen`、`schedule`、`voice`、`xhs_lite`），通常业务逻辑在根目录、路由在 `routes/`。
2. **巨型核心文件勿做整文件重写**：`routes/chat.py`、`routes/chatroom.py`、`static/chat.js`、`static/chatroom.js` 及百 KB 级核心文件应保持局部修改或按清晰边界渐进拆分，勿为了美化代码一次性推倒重写；行数与 `innerHTML` 计数也不应单独作为重构依据。`aion-chat/_ondemand_tts_backup/` 为旧版备份目录，勿误当现行代码修改或纳入索引。
3. **并行会话写入主工作区（严禁 `git add -A`）**：仓库同时存在设计与其它会话工作树，主工作区常有他人未提交产物。提交前必须 `git status` 逐文件核对，**按路径显式 `git add`**；推送前用 `git add -A --dry-run` 核对。

## 当前不要做的三件事

1. **不要把 `vendor/` 移出 git**：离线安装依赖它；需先有替代方案并在干净 Windows 断网环境完成验证。
2. **不要改 SQLite 日志模式或 `synchronous`**：目前 `db_connection.py` 为 `journal_mode=delete`，切 WAL 前须先在 `chat.db` 副本上完整验证并发读写、在线备份与强杀恢复。
3. **不要改 `/static/*` 缓存策略**：Android 侧已有 SHA-256 清单校验与本地缓存，需先实测冷启动和二次打开下载量再决策。

## 运行约定与架构边界

### 按需开关与启停隔离
- **自主醒来监控与上下文开关**：`autonomy_actor_configs.monitor_enabled`（默认 1）与 `device_context_enabled`（默认 1）走 `PUT /api/idle-autonomy/{actor}/config`。此路径**不查 `cam_check` 能力开关**；关掉 `monitor_enabled` 时不得再插入监控卡片，且**严禁广播 `monitor_alert`**（否则会触发假提醒和响铃）。桌面截图另受 `cam_config.json` 的 `capture_desktop_when_screen_off`（默认 0，依赖 `pc_display_tracker.should_capture_screen()`）控制。
- **QQ 与 SIWC 按需启动**：`settings.json` 的 `qq_social_autostart` 与 `siwc_autostart`（默认均 1）；关闭 `qq_social_autostart` 不影响在页面手动点击连接，`restart-home-qq.ps1` 不再碰 QQ 端口（18788/8788）。

### 上下文通道、CLI 线路与会话缓存
- **统一上下文三通道（`context_blocks.py`）**：分指令（system）、状态（`CTX_RUNTIME` 等 user + 状态标注）、资料（`CTX_MEMORY` / `CTX_EXTERNAL` 等 user + 资料标注）。新增或接入线路一律复用 `context_blocks.py` 与 `build_persona_prefix()`，禁止再拼 `"user(配置)+assistant(收到)"` 伪对话。娱乐室直连界面需用 `routes/playground._sanitize_messages()` 剥掉 `_ctx` / `_timeline_sender` 等内部键。
- **【铁律】`CTX_TRANSCRIPT` 只属唯一一条读法说明**：具体历史消息**绝对不要**设 `_ctx=CTX_TRANSCRIPT`，否则 `_build_cli_prompt()` 只留最后一条 `transcript_note` 并丢掉整段对话历史！历史消息说话人只写 `_timeline_sender`。读法说明必须紧跟对话段第一块（`render_transcript_note()`），不能退回指令区。
- **`_timeline_sender` 口径**：真人固定 `"user"`，AI 侧 `"assistant"` / `"aion"` / `"connor"` 并存，读取方统一用 `== "user"` 判真人；`context_blocks._normalize_timeline_sender()` 已将 `"assistant"` 归一化为 `"aion"`，保证指纹一致。
- **CLI 热会话隔离（`ai_providers._should_use_persistent_cli_session()`）**：只让带 `_conv_id` / `_room_log` / `_room_id` 的主聊天复用 CLI 持久化进程与慢变去重（`session_context_dedup`）；自主醒来（`_ephemeral_session: True`）、匿名后台与带 `_parent_log_id` 的工具二次回复走一次性干净进程，避免通过 `instructions_changed` / `overlap_miss` 顶掉主聊天缓存。纯标签轮次后的新落库二次回复在热会话续写时会完整保留进增量。
- **主私聊 vs 聊天室关键差异与坑**：
  - CLI 单次 stdin 注入需连续同角色合并；AGY 图片提示必须像自然对话，不能用 `[图片附件]` 机械前缀否则必触发冗余思考，且 Windows 路径须转正斜杠；AGY 的 agent 禁用了真实工具，仅能用文本协议指令；Gemini 安全过滤报错会进上下文占篇幅，Codex 无此环；
  - `with_current_device_context(..., existing_context=state)` 调用时必须传入已有通道去重，否则聊天室会注入两遍设备状态；
  - `routes/chatroom.py::_resolve_connor_model()` 顺序为：请求参数 → `chatroom_config.json::connor_model` → 首个 `codex_cli` 模型（共用 `config.MODELS` 池）；
  - `agy.exe` 推理不走 `HTTP(S)_PROXY`，遇到地区不支持需开 Clash Verge **TUN（服务模式）**；进程内所有 AGY 调用共用 `_requests` 串行队列（支持前台高优先级插队），心树一次跑满 Opus 多轮期间聊天室 Lumi 仍需等当前轮收尾。

### 记忆、日记与压缩链路
- **双 digest 锚点**：主私聊在 `data/digest_anchor.json`（JSON 非原子写，读取失败若返回 `0.0` 会导致全量 messages 重总结；备份必须与 `chat.db` 成对），聊天室在 `chatroom_digest_anchors` 表。
- **记忆四写入路径与覆盖去重**：自动 digest（私聊 `main._auto_digest_loop` / 聊天室 `chatroom._connor_1v1_auto_digest_loop` 门槛 ≥40 条）、手动总结（`manual_digest` 无门槛 vs `digest_chatroom` 硬编码 ≥40）、显式 `[MEMORY:...]`（`memory_write_policy.py` 分类）。跨通道防重用 `memory_coverage.py` 按来源消息 ID 整轮登记与过滤（不要用向量相似度判重，实测不可分）；`homecoming_summary_coverage` 表仅在归巢回传后才创建，此前 fail-open。
- **日历三级压缩与 Seeky 封存**：使用 `memory_compression.py`（stage0→日→周→月，旧原料标 `archive_state='cold'` 保留溯源）。**Seeky「记忆整理」（`static/seeky.html` 禁用按钮及 `routes/seeky.py` 旧逻辑）口径不匹配且会硬删数据，继续保持封存不动**。
- **记忆治理模块化拆分、过期替代与离线标尺**：记忆检索核已从 `memory.py` 渐进拆分出 `memory_vectors.py`（模型指纹、基于 SQLite 触发器代际的向量矩阵缓存、缺失待补表与有界补算）、`memory_ranking.py`（RRF 融合、超时词法降级、时间意图加权、FTS 寒暄防噪与去重）及 `memory_fts.py`（零依赖 CJK bigram FTS5 与分块后台预热）；长期记忆替代关系（`superseded_by`）直接复用 `archive_state='cold'`，命中已替代冷记忆时由 `active_memory_search.py` 沿替代链标注「已过期旧事实」并附最新替代事实；零 LLM 离线评测标尺见 `aion-chat/eval_memory_ruler.py`，综合回归见 `aion-chat/test_memory_governance.py`。
- **生活日记（`life_diary.py` / `life_diary_format.py`）**：能力开关 `life_diary` 默认关，写入 `D:\obvault\DiaryInbox\YYYY-MM\YYYY-MM-DD.md`。定位与 `post_sentinel` 互补，**禁止合并**；写文件只改允许的 frontmatter 白名单，其余章节和手写内容原样保留并原子替换；测试严禁碰真实 `D:\obvault`（用 `AIONSHOME_LIFE_DIARY_ROOT` 指向临时目录）。

### 安全限制、前端共享契约与独立功能
- **本机 HTTP 校验（`local_http.py::require_local_request`）**：浏览器接管、MCP 审批、表单保险库、playground 工具执行、系统日志长期归档等接口只允许本机回环请求；写操作强校验 `Origin == scheme://Host` 且拒绝缺 Origin 的 POST 与 `cross-site` / `same-site`（不信任 `X-Forwarded-For`）。用 `TestClient` 测试须设 `base_url='http://localhost:8080', client=('127.0.0.1', 50000)` 并带 `Origin`。
- **前端共有契约**：私聊与聊天室共用 `chatroom-markdown.js::splitUserBubbleParts()`（单换行也拆段），改动时须同时跑 `test_private_chat_markdown_messages.js`、`test_chatroom_markdown_messages.js`、`test_inner_monologue_bracket_fallback.js`；系统日志收起/复制按钮类分开绑定；一次跳转参数通过 `consumeLaunchQueryParams()` 消费后立即清地址栏；`test_system_logs.js` 直接用源码字符边界切 `vm` 沙盒跑测试（私聊 `// ── 系统日志 ──`..`// ── 星标消息 ──`，聊天室 `function crHandleDebug(`..`async function fetchChatroomModels()`），扩展日志代码不能越界依赖未注入全局变量。
- **共读室与棋盘室**：`spicy_board` 通过外部 sidecar 运行（不 vendor）；`/reading` 现为共读室入口，本机局域网/公网地址只放在 `data/coread_door.json` 或环境变量，**严禁写进仓库**；两模块均按「路由装好才向 `asset_manifest` 登记资源（`enable_*_assets()`）」接入。
- **心树 `hearttree`（`/hearttree` & `/api/hearttree`）**：前端复用重写后的 `static/seeky.*`，数据使用三张独立表（`hearttree_threads`、`hearttree_messages`、`hearttree_configs`，与 `memories` 彻底隔离）。HTTP 读/聊接口服务端写死 `owner='user'`，岚/Lumi 仅由服务端内部 `hearttree_visit()` 写入；入口「上次摘要卡」与「未完结清单」（`unfinished_threads(..., exclude_thread_id=...)`）各自独立且常驻 `previous_thread` 回上一棵树。知主动出口是「选中预填、本人改写后永远新建另存」（`private_note`→`private`/`diary`/`locked`，知非 private 笔记须显式传 `readers`，缺暗号 422）；AI 自主每次最多 20 轮、自挑 0–3 篇房间笔记后自己转写注入（不含暗号页），收尾可返回 `takeaway` 数组支持多出口（含 `private_chat`、`locked` 缺暗号兜底退回私人页），自改调子提示词受 `prompt_updated_at` 3 天冷却与局部合并约束，回归见 `test_hearttree.py`。

## Review 协作协议

- 多 Agent 互相 Review 统一用单一 JSON 台账 `reviews/<date>-<scope>.issues.json`、模板 [reviews/BRIEF-TEMPLATE.md](reviews/BRIEF-TEMPLATE.md) 与标准库脚本 [scripts/review_ledger.py](scripts/review_ledger.py)（`list` / `todo` / `seal` / `check` / `stats`）。
- **四角色严格边界**：Review 方只登记/复现/交付前 `seal`；复核方只核实/升级 `verified`/更新证据（高危与声称已修项必须亲自复现）；修复方只改代码并推 `status`→`fixed`、填 `commit`/`fix_note`（严禁改描述字段、`_locked_snapshot`/`locked_digest` 或顺手重构）；裁决方由用户处理 `needs-human`。
- **取码与隔离**：已提交改用 `git show <hash>:<path>` 取码；测试/核验脚本开头在 import 业务模块前设 `AIONSHOME_DATA_DIR` 到临时目录，并**同时断言 `config.DATA_DIR`、`config.DB_PATH`、`database.DB_PATH` 均在临时目录内**。

## Git 提交、推送与回滚

- **一个独立功能或修复配一次提交**：`"<type>: <中文一句话>"`（`feat` / `fix` / `refactor` / `docs` / `test` / `chore`），方便单笔精确回滚。
- **按路径显式 `git add`**：严禁 `git add -A`。提交前逐文件核对 `git status`，绝不裹进别人的在制品或私人/大文件。
- **只提交，不自动推送**：仅在用户明确要求时执行 `git push`。
- **推送前必须排查私人信息**：核对 `git diff origin/main..HEAD`，严禁包含公网/内网穿透或组网地址端口、真实聊天/记忆/日记原文、本机私人路径、照片、`.env`/凭据。
- **回滚优先 `git revert <hash>`**：不要 `git reset --hard`。若回滚涉及 `database.py` 表结构先备份 `chat.db`；回滚后提醒运行 `重启小家与QQ.bat` 并留意前端 `?v=` 版本号。
