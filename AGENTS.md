# AGENTS.md — AionsHome 工程协作说明

面向在本仓库改代码的 Agent，人也可以读。

## 这份文件的边界

- 只讲**工程约定**：怎么跑、怎么改、哪里别动。
- `aion-chat/GEMINI.md` 是给 Gemini CLI 的人设与行为规则（保持角色扮演），**不是**给编码 Agent 的工程指令。做代码改动时不要因为读到它就切换到角色扮演。
- 用户可见的功能用法在 `aion-chat/README.md` 与 `aion-chat/docs/`，本文件不重复。

## 项目地图

| 位置 | 作用 |
| --- | --- |
| `aion-chat/` | 主服务：FastAPI + SQLite + WebSocket，端口 8080 |
| `aion-chat/routes/` | HTTP / WS 路由，59 个模块、约 508 个端点 |
| `aion-chat/static/` | 前端页面，原生 JS，无框架、无打包步骤 |
| `AionApp/` | Android WebView 外壳（Java） |
| `AionsHome-Visitor-Lounge/` | 独立的访客会客厅服务，有自己的 `pyproject.toml` 与 `tests/` |
| `AionPet/` | 桌宠素材与 manifest |
| `public/` | 公共静态素材，约 108 MB |
| `vendor/` | 离线安装用的 wheel 包，离线安装脚本依赖它 |
| `scripts/` | 运维脚本 |

## 环境与启停

- Python 3.11，虚拟环境在 `.venv/`（**不在仓库内**，需先跑 `一键安装环境.bat`）。
- 启动：`一键启动.bat`（内部调用 `aion-chat/restart-home-qq.ps1`）。
- 停止：`一键关闭AionsHome.bat` 或 `scripts/stop-aionshome.ps1`。
- 服务地址：`http://localhost:8080`。
- **⚠️ 改完代码要用 `重启小家与QQ.bat` 才会真正换进程**：`一键启动.bat` 走的是
  `restart-home-qq.ps1 -StartOnly`，该模式下**既不杀旧进程也不启新进程**——
  8080 已经在监听时它只做一次健康检查就返回，看起来"重启完了"其实代码没生效
  （症状：新加的能力开关报 `unknown capability`，新路由 404）。
  换完进程后先核对：`GET /api/capabilities` 里有没有新能力、进程 `CreationDate` 是不是刚更新。
- 直接在终端跑 `restart-home-qq.ps1` 会**挂住不退出**（`Start-Process -RedirectStandardOutput`
  会让父进程一直等子进程），用 `.bat` 走正常路径；重启完看进程启动时间即可，别等它返回。

## 测试

### 施工策略：默认增量，跑全量前先跟用户确认

- **改哪里就只跑哪里**：优先运行被改模块自己的单元测试 + 直接相关的回归测试
  （`-Name test_xxx` 单模块最快；再用 `-Filter "test_相关*"` 带上前缀）。
- **发现问题再扩范围**：定位到问题后，才把测试面扩大到受影响的上游 / 下游模块。
- **默认不要跑全量测试，需要跑之前先跟用户确认**：全量（unittest 约 9 分钟 + pytest + JS）耗时且占用通道，
  除非用户已明确要求，否则不要自行跑全量；即使改了公共层 / 共享层或合并前认为需要跑全量，也必须**先向用户说明原因并得到确认**后再执行。
  **"要提交了"不算理由**——提交本身不改变代码，不需要重新验证。
- **每个功能只测一次，写完即测，之后不再重复跑**：
  - 一轮改动的验证 = **该改动对应的增量测试**，跑过并通过就视为已验证；
    后面不管是收尾、换方案、加功能、还是准备提交，**都不要把同一批再跑一遍**。
  - "提交前验收"指的是**核对提交内容**（逐文件看 diff、确认没裹进别人的在制品、
    确认没夹带大文件），**不是**再跑一遍全量或增量测试。
  - 只有当**代码又发生了新的改动**时，才重跑受影响的那部分；
    如果只是提交、或者只是复盘，就不要再触发测试。
  - 同一批用例已经全绿过，就不要为了"更放心"再跑一次——重复跑既慢又占着通道
    （AGY CLI 是全局串行的，测试期间会挡住真实聊天）。
- **多 Agent 并行施工期间，避开全量测试**：本仓库主工作区会被其它会话 / 工作树同时写入，
  全量测试里的前端断言（CSS / JS 契约）容易被**别人的未提交改动**干扰，产出无法归因的假失败。
  这类情况下只跑自己相关的模块；要归因某个失败，先在干净 worktree 上复现。
- 增量测试同样要跑够：改动跨了模块边界（例如改了 `context_blocks` 这种公共层），
  就把**所有直接 import 它的模块**的测试都跑一遍，而不是只跑改动文件所在的那一个。

一条命令：

```
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run-tests.ps1
```

| 用法 | 说明 |
| --- | --- |
| 默认 | 只跑 Python（stdlib unittest） |
| `-Suite pytest` | 只跑依赖 pytest 的那批模块 |
| `-Suite js` | 只跑 JavaScript |
| `-Suite all` | unittest + pytest + JavaScript |
| `-Name test_reply_timing` | 单个模块，最快的循环 |
| `-Filter "test_theater*"` | 按文件名子集 |
| `-Quiet` / `-FailFast` | 只出摘要 / 首个失败即停 |

- Python 侧主体是 **unittest**；但有一批模块用 `@pytest.fixture` / 参数化，**必须由 pytest 收集才会执行**，unittest 只会把它们报成导入错误。`-Suite pytest` 会自动挑出这些模块（扫描 `import pytest`），不依赖写死的清单。
- **pytest 已装进 `.venv`（9.2.0），但不在 `vendor/` 里**，所以新机器离线安装后需要联网补装一次，否则 `-Suite pytest` 无输出、unittest 侧继续报 9 个导入错误。
- JavaScript 侧用 **node:test**（Node 24 内置 runner），不是 jest / vitest。
- 规模：221 个 `test_*.py` + 92 个 `test_*.js`。
  - unittest 全量约 1751 个用例、9 分钟
  - pytest 那批实测收集 **138 个用例**，约 12 秒，138 passed（全绿）
  - JavaScript（`node:test`）共 **329 个用例**，约 44 秒，329 passed（全绿）
- **基线已全绿（2026-11-07）**。历史漂移的缓存版本号断言、CSS/DOM 契约断言、Playwright 硬编码路径、以及 `lounge_visit.py` 的超时判定均已清理完毕，unittest / pytest / JavaScript 三套测试均可作为回归基线。
- **两个手工模拟工具原先叫 `test_simulate_home.py` / `test_simulate_outside.py`**，因文件名被 discover 收集、导入即发真实心跳。现已改名为 `simulate_home.py` / `simulate_outside.py` 并加 `__main__` 守卫，**只能手动执行**，不要再改回 `test_` 前缀。
- **测试数据目录已完全隔离**：`config.py` 的 `_is_test_process()` 与 `scripts/run-tests.ps1` 的 `AIONSHOME_DATA_DIR` 会把整个 `DATA_DIR`（包括 `chat.db`、`location_*.json`、`uploads/`、`settings.json` 等）重定向到临时目录，即使服务在线运行也可安全跑测试。
- **测试临时目录默认走 D 盘（`D:\Temp`，不占用 C 盘）**：`scripts/run-tests.ps1` 会自动把 `$env:TEMP` / `$env:TMP` 与 `AIONSHOME_DATA_DIR` 重定向到仓库所在非系统盘的 `Temp` 目录（本机为 `D:\Temp`），`config._preferred_test_temp_dir()` 在直接跑 `unittest` / `pytest` 时也会优先使用 `D:\Temp`。不要把测试或实验临时文件硬编码写到 C 盘 `%TEMP%`；若绕过 `run-tests.ps1` 手动跑含临时文件的脚本，也请先切 `$env:TEMP='D:\Temp'; $env:TMP='D:\Temp'`（本机 C 盘空间紧张）。
- **不要在测试里直接用 `sqlite3` 连 `config.DB_PATH`**：测试进程里 `DB_PATH` 已指向临时目录，但 schema 不存在，要先 `await init_db()`。用 `database.get_db()` 而不是 `sqlite3.connect()`。
- **图片合并类测试的时间窗口**：生产 `image_wait_seconds` 是 60–90 秒，测试里曾用 0.04–0.08 秒，那比一次同步 SQLite 写入还短，机器一忙就假失败。已放宽到 2.0 秒（回复由文本触发 `ready.set()` 立即释放，不增加耗时）。
- **测试进程自动隔离**：通过 `config._is_test_process()` 自动检测 `unittest` / `pytest` 并创建独立临时 `DATA_DIR`。

## 数据安全（最重要）

- `aion-chat/data/` 是这台机器上**真实的聊天记录、记忆与照片**。不要重置、清空、迁移，也不要"顺手整理"。
- `aion-chat/data/chat.db` 是真实用户数据。任何 schema 改动先备份，并在副本上验证。
- 不要把 `data/` 内容、日志、`.env`、证书或凭据提交进 git。
- 要跑会写数据的实验，先复制到临时目录，不要在真实库上试。

## 改代码的约定

- 注释与用户可见文案用中文，代码标识符用英文。
- 页面保持 HTML / CSS / JS 分离；共享样式与工具在 `common.css` / `common.js`。
- 新接口放 `routes/`，不要往 `main.py` 里继续堆。
- 改业务行为默认配测试。
- **提交信息**：`<type>: <中文一句话>`，type 用 `feat` / `fix` / `refactor` / `docs` / `test` / `chore`。
  一个独立功能或修复配一次提交（详见文末「Git 提交、推送与回滚」）。
- **改了 `static/` 下的 js / css，要顺手 bump 引用处的 `?v=` 版本号**（`<script src="/static/chat.js?v=...">`）：
  不 bump 的话浏览器和 Android WebView 会继续吃缓存里的旧文件，用户看不到改动。
  这不是改缓存策略——缓存策略本身别动（见下方"当前不要做的三件事"）。
  Android 端只有 `common.js` / `common.css` / `video-call.js` 有本地副本，
  `chat.js` / `chatroom.js` 等一律走服务端，bump 版本号即可让 App 拉到新版本。
- **汇报用大白话简单说清楚**：每次功能更新或修改完成后向用户汇报时，用大白话简短说明「改了什么效果、需不需要重启/怎么用、测试结果」，少堆技术术语和冗长细节。

## 已知结构陷阱（动手前先确认路径）

1. **29 对同名模块**：`aion-chat/X.py` 与 `aion-chat/routes/X.py` 同时存在，例如 `chatroom`、`kitchen`、`schedule`、`voice`、`xhs_lite`。业务逻辑多半在根目录那份，路由在 `routes/`。改之前先确认打开的是哪一个。
2. **两个巨型文件**：`routes/chat.py`（约 186 KB、24 个端点）与 `routes/chatroom.py`（约 196 KB、42 个端点）。改动尽量局部化，不要顺手整文件重构。
3. **行数与 `innerHTML` 计数不是重构依据**：它们只适合用来找审查重点，不能单独决定重构范围。

4. **主工作区会被并行会话写入**：仓库同时存在设计工作树（`D:\AionsHome-design`）与 Codex 工作树，
   前端改版曾直接写进主工作区的 `aion-chat/static/` 与 `public/`。
   提交前务必 `git status` 逐文件核对并**按路径显式 `git add`**，不要用 `git add -A`——
   否则会把别人还没完工的在制品裹进你的提交。推送前用 `git add -A --dry-run` 看清楚将要入暂存区的每个文件。

## 当前不要做的三件事

1. **不要把 `vendor/` 移出 git**。离线安装依赖它；要先有替代离线包，并在干净的 Windows 环境完成一次断网安装验证。
2. **不要改 SQLite 日志模式或 `synchronous`**。属于需单独决定的事：先在数据库副本上对比并发读写与恢复流程。
3. **不要改 `/static/*` 的缓存策略**。Android 侧已有 SHA-256 资源清单与本地缓存，先测清楚冷启动和二次打开各下载了什么再决定改哪一层。

## 当前状态（2026-11-16）

- **自主醒来的监控画面有独立开关（2026-11-17）**：`autonomy_actor_configs.monitor_enabled`
  （默认 1 = 醒来会抓摄像头画面；0 = 不碰摄像头，只给电脑桌面 / 手机截屏这类设备上下文）。
  读取在 `autonomy_state.get_actor_config()`，写入走 `update_actor_config(monitor_enabled=...)`，
  API 是 `PUT /api/idle-autonomy/{actor}/config`，UI 在「家庭动态」页每个角色的配置里。
  生效点在 `autonomy.IdleAutonomyManager.run_actor_once()` → `_capture_autonomy_monitor_context(camera_enabled=...)`
  → `camera.acquire_prompt_monitor_context(camera_enabled=...)`。
  **注意**：这条路径**不查 `cam_check` 能力开关**（那个只管模型在聊天里主动发 `[CAM_CHECK]`）；
  自主醒来是服务端主动取帧。关掉 `monitor_enabled` 后 `_ask_actor_json` 的提示会换成
  「本次自主醒来按设置不拍摄摄像头画面」，且没有摄像头画面时不再插「查看了监控」的卡片。
  **同时必须不广播 `monitor_alert`**（`camera.acquire_prompt_monitor_context()` 里广播写在
  `if camera_enabled:` 内）——否则桌面会播 `AionMonitoralart.mp3`、手机端会弹高优先级通知，
  提示还写着「自主醒来查看实时情况」，属于关不掉的假提醒。
- **设备上下文的桌面截图也归显示状态管（2026-11-17）**：`cam_config.json` 的
  `capture_desktop_when_screen_off`（默认 0 = 屏幕关闭 / 息屏时不截电脑桌面）。
  判定走 `camera._should_capture_device_desktop()` → `activity.pc_display_tracker.should_capture_screen()`
  （物理关 / state off / 状态未知且空闲 ≥10 分钟 → 不截）。
  UI 在「监控摄像头」页「包含电脑桌面」下面那行，接口 `PUT /api/cam/config` 的同名字段。
- **自主醒来的设备上下文也能彻底关掉（2026-11-17）**：`autonomy_actor_configs.device_context_enabled`
  （默认 1 = 醒来会给电脑桌面 / 手机截屏这类设备上下文；0 = 一点画面都不给）。
  读取在 `autonomy_state.get_actor_config()`，写入走 `update_actor_config(device_context_enabled=...)`，
  API 是 `PUT /api/idle-autonomy/{actor}/config` 的同名字段。
  生效点同 `monitor_enabled`：`autonomy.IdleAutonomyManager.run_actor_once()` →
  `_capture_autonomy_monitor_context(device_context_enabled=...)` → `camera.acquire_prompt_monitor_context()`。
  两个开关都关 = 自主醒来不截摄像头、不截桌面、不截手机截屏，提示语变成
  「本次自主醒来没有取得任何画面（未启用截图）」，且不广播 `monitor_alert`。
- **QQ 群聊改成按需启动（2026-11-17）**：设置项 `settings.json` 的 `qq_social_autostart`
  （默认 1 = 随小家自动拉起 QQ worker；0 = 不拉起也不保活）。
  读取在 `config.qq_social_autostart_enabled()`，`main.py` 的 lifespan 里据此决定要不要
  `asyncio.create_task(supervise_qq_social())`。
  **关闭后不影响手动连接**：QQ 页面点连接走 `routes/qq_social.py` 的 `connect_saved_credentials()`，
  那里会 `reset_retries()` + `ensure_started()`，仍能按需启动 worker。
  重启脚本 `restart-home-qq.ps1` 也不再碰 QQ 端口（18788/8788）和 `/api/qq-social/status`。
- **SIWC sidecar 改成按需启动（2026-11-17）**：设置项 `settings.json` 的 `siwc_autostart`
  （默认 1 = 随小家重启拉起；0 = 不拉起，主线走 Codex app server 时用不上）。
  读取在 `config.siwc_autostart_enabled()`，实际拉起方是 `scripts/start-siwc-sidecar.ps1`，
  由 `aion-chat/restart-home-qq.ps1` 按开关调用（sidecar 本身在 `D:\AionsHome-siwc-sidecar`，
  端口 18765）。
  **功能保留**：想用时把 `siwc_autostart` 改回 true 再重启，或手动跑
  `scripts/start-siwc-sidecar.ps1`；设置页的「ChatGPT 计划用量（SIWC）」卡片也还在。
- 测试隔离、同秒翻页与记忆库跳转修复、AGY CLI 代理环境变量传递、以及历史漂移测试清理均已提交入库。
- **上下文构建已统一**：`context_blocks.py` 定义统一上下文结构（人设与规则 / 能力 / 运行时状态 / 记忆 / 外部资料 / 真实对话），
  分三条通道：**指令**（system 角色）、**状态**（时间 / 日程 / 位置 / 设备等当下事实，user 角色 + 状态标注，
  不自动拿系统指令优先级）、**资料**（记忆 / 外部资料，user 角色 + 资料标注）。
  主私聊、聊天室、娱乐室以及相机 / 基金 / 位置 / 日程 / 动态 / 剧场 / 约会 / 自主行动 / 访客会客厅
  都已迁移，不再用 "user(配置) + assistant(收到，我会…)" 的伪对话注入；
  CLI 线路（Gemini / Codex / Antigravity）统一渲染成 `[System Instruction]` / `[Current State]` / `[Reference Data]` 三段。
  新增上下文或新模型线路请复用 `context_blocks.py`，不要再造伪对话对。
  人设前缀统一走 `context_blocks.build_persona_prefix()`；时间线读法说明走 `context_builder.render_transcript_note()`
  —— 它走 `CTX_TRANSCRIPT` 通道并**并进对话段的第一块**，不要退回指令通道：
  放指令区会隔着状态与资料两整块内容（实测 CLI prompt 里相隔 2005 字符），模型很难把说明和记录对上。
  说明里也必须写明「历史消息里包含你自己之前说过的内容」——历史消息统一渲染成 user 角色
  （`context_builder.py` 的 `render_merged_timeline`），只靠说话人区分 AI 自己和用户。
- **【铁律】`CTX_TRANSCRIPT` 只能给「唯一一条读法说明」用**：具体的历史对话消息**绝对不要**设
  `_ctx: CTX_TRANSCRIPT`，只能用 `_timeline_sender` 标记说话人。
  踩过两次，都是同一个坑：
  1. `routes/chat.py` 的私聊工具二次回复曾给**每条**历史行打 `_ctx=CTX_TRANSCRIPT`，
     而 `ai_providers.py::_build_cli_prompt()` 把**任何** `CTX_TRANSCRIPT` 消息当成读法说明赋给
     `transcript_note`（后写覆盖先写，只剩最后一条）且**不放进对话段** → 私聊在
     `codex_cli` / `gemini_cli` / `antigravity_cli` 三条 CLI 线路上**丢掉用户原话和整段历史**
     （实测最终 prompt 只剩 74 字符，聊天室对照组 250）。
  2. 读法说明本身只有一条，多给几条同样只留一条——**多打标记不会更保险，只会丢历史**；`context_blocks.py` 的通道分段与缓存排布同样默认 `CTX_TRANSCRIPT` 仅属于读法说明。
  → 新增历史消息时：说话人放 `_timeline_sender`，`_ctx` 一律不放。
- **`_timeline_sender` 取值现状（2026-11-16 实测，三套并存，暂不改业务代码）**：
  - **真人一律写 `"user"`**（系统事件历史行如 `render_merged_timeline` 中 `sender="system"` 不走真人分支）；
  - AI 侧目前是：历史主私聊 `"assistant"`（`context_builder.py` 的 `render_merged_timeline`）、
    聊天室与私聊二次回复 `"aion"` / `"connor"`（`routes/chatroom.py`、`routes/chat.py`）；
  - **读取方统一用 `== "user"` 判断是不是真人**，不要硬编码只认 `"assistant"` 或 `"aion"`；
  - 现状的已知代价：`context_blocks.timeline_turn_fingerprint()` 把 sender 拼进指纹，
    主私聊与私聊二次回复对**同一条消息**算出不同指纹 → Codex 增量续写
    （`ai_providers._find_codex_thread_overlap`）和 `context_blocks` 阶梯滑窗锚点
    在私聊工具二次回复与正常私聊混比时对不上，每轮重发全量上下文。这是已知代价、不是回归，真要统一取值再单独提一次改动。
- **发往供应商前先剥内部元数据**：娱乐室直连 OpenAI 兼容接口，不经过 `build_multimodal_messages` 重建，
  需要自己用 `routes/playground._sanitize_messages()` 过滤 `_ctx` / `_timeline_sender` 这类内部键。
- **两条线路的技术路线不同（主私聊 vs 聊天室）**，改任一侧前先确认自己在改哪条：

  | | 主私聊（Aion） | 聊天室（Gemini / Connor） |
  | --- | --- | --- |
  | 当前模型 | `Codex-5.6-Sol`（会话级可切 `ChatGPT-5.6-Sol`） | `AGY · Gemini 4 Argon (Low)`（`chatroom_config.json` 的 `connor_model`） |
  | provider | `codex_cli` / `siwc` | `antigravity_cli` |
  | 传输 | 本地 CLI 子进程 / sidecar HTTP | 本地 CLI 子进程（`agy.EXE`） |
  | 消息形态 | **多条消息**（system / user 分开） | **单条 prompt 灌 stdin**，三通道靠 `[System Instruction]` / `[Current State]` / `[Reference Data]` 标签表达 |
  | 附件 | base64 或本地路径 | `@绝对路径`，且路径要转正斜杠（Windows 反斜杠 `\u \a \t` 会被误读为转义） |

  影响与坑：
  - **CLI 只吃一条 prompt**，所以 `_build_cli_prompt()` 必须做「连续同角色合并」，否则出现连续 `[Assistant]` 这种伪 multi-turn。
  - **Gemini / AGY CLI 会把机器拼的标记当成 agent 工具调用上下文**，触发 thinking 模式输出大段内心戏。
    图片提示必须伪装成用户对话的自然延续（实测「帮我读一下 xxx.jpg」干净，`[图片附件] xxx` 必触发思考）。
  - **CLI 的 agent 配置会禁用工具**（`tools: []` / `commandExecutionPolicy: off`），所以 Gemini 只能发文本协议指令
    （`[MEMORY:]`、`[PAT:]` 等），不能真正调工具。
  - **安全过滤行为不同**：Gemini 原生过滤会被原样暴露成 `[AntigravityCLI错误]` 段进上下文；
    Codex 线路没有这一环。报错原文会每轮重复占用 prompt（实测占 30%）。
  - **设备状态注入次数不同**：主私聊走 `stream_ai()` 的统一入口只注一次；聊天室在组装阶段自己注入，
    所以「设备状态注入两遍」的 bug 只在聊天室出现。
  - `routes/chatroom.py::_resolve_connor_model()` 的解析顺序是：请求参数 → `chatroom_config.json` 的 `connor_model`
    → 第一个 `codex_cli` 模型。函数 docstring 写的「默认走 Codex CLI」只是**兜底**，实际配置会覆盖它。
  - 两条线路**共享同一个模型池**（`config.MODELS`），只是 provider 不同。
- **两个 digest 锚点的存储方式不同**：

  | | 主私聊 | 聊天室 |
  | --- | --- | --- |
  | 存储 | JSON 文件 `data/digest_anchor.json` | 数据库表 `chatroom_digest_anchors` |
  | 键 | `last_digest_ts` | `room_id='connor_unified'` |
  | 读写 | `config.load_digest_anchor()` / `save_digest_anchor()` | 直接查表 / `INSERT OR REPLACE` |

  影响与坑：
  - **JSON 写入不是原子的**：`save_digest_anchor()` 直接 `write_text`，没有「临时文件 + rename」。
    进程在写入中途被杀会留下半截 JSON。
  - **读取时把损坏静默当成「从未总结过」**：`load_digest_anchor()` 的 `except` 吞掉异常返回 `0.0`，
    而 `0.0` 正是「从未总结过」的语义 —— 结果是**整个 messages 表重新进入 digest 取数范围**
    （当前约 13791 条），造成大面积重复总结。改这个文件时优先考虑改成原子写，或读取失败时回退到
    「上次已知的好值」而不是 0.0。
  - **备份必须成对**：JSON 是 `data/` 下的独立小文件，数据库锚点在 `chat.db` 里。
    只备份其中一半会让两个锚点错位（一个前进了一个没前进）。
  - **测试隔离两者都 OK**：`_is_test_process()` 重定向 `DATA_DIR`，JSON 跟着走临时目录；
    数据库锚点随 `chat.db` 一起进临时库。
  - **并发写**：JSON 无锁，多进程会互相覆盖；数据库锚点走 sqlite 事务，与记忆写入天然一致。
- **设备状态只注入一次**：`build_context_segments()` 已把设备状态放进状态通道，
  聊天室再用 `with_current_device_context()` 往指令通道插一次就会重复
  （实测每次调用多拼一遍，白烧 token 且给模型两份同样事实）。
  该函数的去重只查传进去的那一个列表，看不到别的通道——所以调用方要用
  `existing_context=state` 把已组装的通道传进去才会生效。
- **两个聊天页共用一套气泡拆段**：私聊与聊天室的 AI / 用户消息都走
  `chatroom-markdown.js` 的 `splitUserBubbleParts()`，标题独立成块、正文每段一个气泡、
  单换行也拆段（不再合并成同段里的 `<br>`）。改任一页的渲染都会同时影响另一页与相关 JS 测试，
  注意 `test_private_chat_markdown_messages.js`、`test_chatroom_markdown_messages.js`、
  `test_inner_monologue_bracket_fallback.js` 三处的契约。
- **聊天室页已与私聊页对齐**：`chatroom_messages` 表有 `starred` 列，消息菜单含复制 / 星标，
  顶部 bar 有"回到主页"，侧边栏有"星标消息"面板。
- **测试基线已漂移**：三套测试套件曾是 100% 全绿（2026-11-07 状态）。2026-11-09 实测 unittest 有 **9 个既有失败**
  （`test_app_supervision_v1`、`test_chatroom_persona_mobile_performance`、`test_chatroom_stream_safety`、
  `test_link_preview_ui`、`test_memory_count_api`、`test_chat_bubble_style_parity`），
  已逐个在干净 worktree（`git worktree add` 到 HEAD）上复现，**与上下文改动无关**。
  排查失败前先在干净副本上对比，别默认是自己的锅。

### 记忆写入的三条路径与两套锚点（2026-11-09 梳理）

改动记忆库前先认清这几条路径，它们**门槛与锚点各不相同**：

| 路径 | 入口 | 门槛 | 写入哪个表 |
| --- | --- | --- | --- |
| 自动 digest（主私聊） | `main._auto_digest_loop` → `memory.auto_digest()` | ≥40 条未总结消息 | `memories` |
| 自动 digest（聊天室） | `chatroom._connor_1v1_auto_digest_loop` → `digest_chatroom()` | ≥40 条 | `chatroom_memories` |
| 手动总结 | 记忆库「总结新消息」→ `memory.manual_digest()` | **无限制**（`min_messages=0`） | 同上 |
| 显式 `[MEMORY:...]` | `capabilities.memory_write` 开关打开后模型自发输出 | 单条即可 | `memories` / `chatroom_memories` |

- **手动总结没有条数门槛**，自动才有；`digest_chatroom()` 内部硬编码了 ≥40 条检查，
  所以主私聊手动（`manual_digest`）与聊天室手动（`digest_chatroom`）行为不一致。
- **两套锚点互不相通**：主私聊是 `data/digest_anchor.json`（`last_digest_ts`），
  聊天室是表 `chatroom_digest_anchors`（`room_id='connor_unified'`）。
  锚点 = "此时间之前已总结过"，每组成功后推一格，失败则不动。
  `test_digest_window_scope.py` 刻意锁定了"两个 digest 各用自己的锚点、各扫各的"——这是设计意图，不是缺陷。
- **显式 `[MEMORY:...]` 原先完全在锚点体系之外**：不推进任何锚点，导致同一段对话被显式写入和 digest 各记一遍。
  已新增 `memory_write_policy.py` 统一分类（模型可声明 `[MEMORY:长期重要|内容]`，否则按内容判定），
  并补齐 `source_msg_id` 溯源。
- **跨通道去重用 `memory_coverage.py`（来源消息 id 重叠，不用向量）**：
  新表 `memory_message_coverage(owner_id, message_id, memory_id, origin, created_at)`。
  显式写入登记「触发这轮的用户消息 + AI 回复」两条 id，digest 取数时跳过这些消息；
  digest 写入后也登记自己的来源，反向同样生效。
  **粒度是关键**：显式只挂 AI 回复自己那条时命中率仅 1/5，扩到整轮对话后 5/5。
  判重不要用向量相似度——实测不同事件也有 0.88，真重复只有 0.84，不可分。
  **两个易错点**：① 主私聊 digest 的消息流混合 `private:` 私聊与 `chatroom:` 群聊，
  过滤时必须用消息自带的 `_source_id`，统一补前缀会把群聊消息错标；
  ② Aion 在聊天室写的记忆落**主库**，覆盖登记要记 `OWNER_MAIN` 而不是 `OWNER_SECOND`。
  覆盖按 owner 隔离是刻意的——两个 AI 各记自己视角，同一条群聊消息两边都会总结。
- `homecoming/summary_coverage.filter_uncovered()` 是 fail-open 的，且
  `homecoming_summary_coverage` 表**只在归巢回传流程里才创建**——没用过回传就没有这张表，
  此时该调用静默放行。判断覆盖机制是否真的生效，要查表是否存在，不能只看代码被调用。


### 生活日记模块（2026-11-10 新增）

`aion-chat/life_diary.py` + `life_diary_format.py` + `life_diary_prompts.py`：
从本人聊天里捕捉生活片段，按**事情发生的日期**写进本机 Obsidian 日记库
（`D:\obvault\DiaryInbox\YYYY-MM\YYYY-MM-DD.md`，一日一夜 APP 的格式）。

- **能力开关 `life_diary`，默认关闭**；UI 在「近期生活与待办」页底部（只读文本框 + 立即整理）。
- **与后置哨兵是互补的两半，不要合并**：`post_sentinel` 的 prompt 明确写着
  「日常琐事、梦一律跳过」，它维护"还要跟进的事"；本模块专门收那些被跳过的生活片段。
  两套 prompt 混用会互相打架，所以分开写但共用 `sentinel_dispatch` 的扇出。
- **节奏不同**：哨兵是消息级（每条消息一次模型调用）；本模块是**聚合窗口**
  （静默 30 分钟后跑当天批次 + 每天一次兜底），因为日记的单位是"天"。
  配置项：`life_diary_quiet_minutes` / `life_diary_daily_hour` / `life_diary_daily_minute` / `life_diary_root`。
- **写入必须最小侵入**：`life_diary_format.merge_document()` 只改自己负责的 frontmatter 键
  和 APP 已知 Callout，`## Calendar`、`## 📷 今日图片`、手写正文、未知键原样保留；
  写文件用临时文件 + `os.replace` 原子替换，**不许整篇覆盖**。
- **不许写的字段**：`baby_age_*` / `lunar` / `solar_term` / `period_*` / `weight` 由 APP 自己算，
  白名单在 `life_diary_format.ALLOWED_FIELDS`；模型返回这些字段会被丢弃。
- **分数不许折算**："心情不错"不写 `mood`，只有"心情7分"才写。
- **日期按事件归属**：模型从原话推断日期（今天/昨天/上周三），拿不准才用消息当天日期，
  并在 `life_diary_fragments.date_inferred` 标记 1。
- `life_diary_fragments` 表记录"哪条片段来自哪些 message id"，
  **目前只用于幂等与溯源**；删消息后同步改写文件（用户同意后置）尚未实现。
- 测试：`aion-chat/test_life_diary.py`（17 例）。**不许在测试里碰真实 `D:\obvault`**，
  用临时目录 + `AIONSHOME_LIFE_DIARY_ROOT` 覆盖。


### 本机 HTTP 限制（2026-11-11）

浏览器接管、MCP 审批、表单保险库，以及娱乐房的 playground 工具执行，
都只允许在运行新家的这台 Windows 电脑上、通过 `http://localhost:8080`
（Host 为 `localhost` / `127.0.0.1` / `::1`，客户端为回环地址）访问。
家庭局域网（`192.168.3.39`）和 Tailscale（`100.66.80.37`）仍可打开聊天页，
但不能调这些接口。

- 共用校验在 `aion-chat/local_http.py`：`require_local` / `require_local_request`。
  已挂到 `routes/form_vault.py`、`routes/connor_browser.py`、`mcp_approvals.py`、
  `routes/playground.py`（整路由，含工具执行）。
- GET/HEAD/OPTIONS：只检查回环客户端 + Host。写操作还要求
  `Origin` 等于 `scheme://Host`，并拒绝 `sec-fetch-site` 为 `cross-site` 或 `same-site`。
  **不要信任 `X-Forwarded-For`**。不要写成「只有带了 Origin 才核对」——缺 Origin 的 POST 必须拒绝，
  否则审批接口会被绕过。
- 新增加密、接管、审批、可执行工具一类接口时，复用 `Depends(require_local_request)`，不要另写一套更松的检查。
- 测这些路由时，`TestClient` 默认 `Host=testserver`、`client=testclient`，会被 403。
  使用：`TestClient(..., base_url='http://localhost:8080', client=('127.0.0.1', 50000))`，
  非 GET 请求还要带上匹配的 `Origin`。参考 `test_local_http_routes.py`、`test_connor_browser_routes.py`。
- `routes/chatroom.py` 的 `_reply_connor` 必须用 `_get_room_type(room_id)`，不要引用未定义的房间类型名（本地提交 `f51f124` 已修，不要回退）。

### 2026-11-11 进展

- **棋盘室 `aion-chat/spicy_board/`**：娱乐室新增 18+ 双人棋盘（`/spicy-board`，资源 `/spicy-board-assets/`），
  引擎是外部项目 RennAkira/spicy-monopoly（CC BY-NC 4.0），以本机 sidecar 单独运行，**不 vendor 进仓库**。
  `main.py` 启动时 `spicy_board.sidecar.ensure()`；模块缺失或 sidecar 未就绪只打日志，不影响主服务。
  娱乐室大厅「还在等你的游戏」同时列出台球与棋盘室的未完对局。
- **共读室门 `aion-chat/coread_door/`**：`/reading` 现在是共读室入口页（探测局域网 / 公网地址后跳转 NAS 上的共读室服务）；
  原陪伴阅读页移到 `/reading-classic`，带 `?book=` 的旧链接仍由 `/reading` 回落到原页面。主页图标文案改为「共读室」。
  共读室的局域网 / 公网地址**不写进仓库**：放本机 `aion-chat/data/coread_door.json`（`lan_url` / `public_url`），或环境变量 `AIONSHOME_COREAD_LAN_URL` / `AIONSHOME_COREAD_PUBLIC_URL`；都没配时入口页提示未配置。
  这两个模块都按「路由装好才在 `asset_manifest` 里登记资源」的模式接入（`enable_*_assets()`），新增模块照此做。
- **私聊 / 聊天室跳转参数**：`chat.js` / `chatroom.js` 用 `consumeLaunchQueryParams()` 读取 `?room=&msg=` 等一次性参数后立刻从地址栏去掉，
  避免刷新后反复跳转。用 `vm` 跑 `chatroom.js` 片段的测试，沙箱里要提供 `URL`、`location.href` 和 `history.replaceState`。
- **系统日志收起按钮**：收起 / 展开只绑定 `.syslog-detail-toggle`，复制按钮改用 `syslog-copy-btn` / `cr-syslog-copy-btn`，
  之前点收起会误触复制全文。测试见 `test_system_log_toggle.js`。
- **AGY（Antigravity CLI）与代理**：agy 的模型推理请求**不走 `HTTP(S)_PROXY`**，`AION_AGY_PROXY` 只能管到一部分流量。
  出现 `FAILED_PRECONDITION: User location is not supported` 时，原因是推理请求直连了国内 IP，
  要在 Clash Verge 打开 TUN（虚拟网卡模式，需服务模式），而不是继续加环境变量。
- `requirements.txt`：edge-tts 升到 7.3.1。
## Review 协作协议（2026-11-16 立）

多个 Agent（人 + 模型）之间互相 Review 时，走「**一份台账 + 固定分工 + 固定 brief 模板**」，
不要靠两份 Markdown 互相对齐章节号——2026-11-15 那轮就是这么干的，结果 6 处"已修"与实际不符。

### 文件

| 文件 | 作用 |
| --- | --- |
| `reviews/<date>-<scope>.issues.json` | **唯一台账**。所有 issue 只在这里登记，新台账编号用 `AH-YYYYMMDD-NN`（工具兼容历史 `AH-MMDD-NN`） |
| `reviews/BRIEF-TEMPLATE.md` | 派子代理 / 派另一个 Agent 的 brief 模板 + 交接说明模板 |
| `scripts/review_ledger.py` | 台账工具：`list` / `todo` / `seal` / `check` / `stats` |

台账用 **JSON**（venv 里没有 PyYAML，别引新依赖）；`scripts/review_ledger.py` 只用标准库。

### 角色分工（越界即无效）

| 角色 | 只做 | 绝不做 |
| --- | --- | --- |
| **Review 方** | 登记 issue、独立复现、定严重度、写 `evidence`、交付前 `seal` | 改业务代码 |
| **复核方** | 独立验证修复、把 `fixed` 推到 `verified`、更新 `evidence`、登记新发现 issue 并 `reseal` | 改业务代码；擅改既有描述字段或伪造快照 |
| **修复方** | 按 issue 改代码、把 `status` 推到 `fixed`、填 `commit`/`fix_note` | 改 `title`/`severity`/`file`/`line`/`trigger`/`impact`/`found_by`/`fix_hint`、改 `_locked_snapshot`/`locked_digest`、调 `seal`、顺手重构 |
| **裁决方（用户）** | 处理 `needs-human`：取舍、是否接受回退 | — |

- **修复方只允许改 `status` / `commit` / `fix_note`**（未提交前切勿将 `base_commit` 填成修复 `commit`）。要改描述字段 = "我不认这条"，走 `needs-human` 交裁决。
  这条专门防"把问题描述改到看起来像已修"或"删除条目/删掉 `locked_digest` 绕过校验"。
- **禁止用"上一轮第 X 节第 Y 条"互相引用**，一律用 issue ID。

### status 状态机

`open` → `fixing` → `fixed` → `verified`；旁路 `wontfix`（明确不改，记原因）、`needs-human`（要人裁决）。

### 什么叫"验证通过"（`evidence.verification`）

| 值 | 含义 | 可信度 |
| --- | --- | --- |
| `static-only` | 只读了代码 | 低，**不能算修好** |
| `reproduced` | 独立复现了原 bug 场景，确认已消失 | 中 |
| `mutation-tested` | **旧代码上新测试必失败 + 新代码上必过** | 高 |

只有 `mutation-tested` 才建议标 `verified`（高危项未达到则应先保留 `fixed` 或在 `fix_note` 说明原因）；标 `verified` 时 `evidence.cmd` 与 `evidence.result` 不得为空。
`review_ledger.py seal` 会把描述字段摘要锁进 `locked_digest` 并保留 `_locked_snapshot`，
之后 `check`（建议传 `--baseline-ref <封存提交>`）会同时抓出修改描述、删 `locked_digest`、删 issue 或改 `_locked_snapshot`。
**Review 方把台账交出去之前，先 `seal` 全部 issue**（不是只 seal 已关闭的；也不要让修复方跑 `seal`）。

### 取码与隔离纪律（派活时必须写进 brief，不能靠记忆）

- **取码方式随场景变**：改动**已提交** → `git show <hash>:<path>`（主工作区有并行会话在写时，
  工作区内容 ≠ 提交内容，用工作区文件代表提交内容会让整轮结论作废）；
  改动**在工作区** → 直接读工作区文件 + `git diff -- <范围>`。
- **数据隔离**：脚本开头设 `AIONSHOME_DATA_DIR` 指向临时目录（**必须在任何 `aion-chat` 模块与 `import config` 之前**），
  并**同时断言 `config.DATA_DIR`、`config.DB_PATH`、`database.DB_PATH` 均落在该临时目录后再继续**；禁止碰 `aion-chat/data/`。
  （2026-11-16 复核时，一个脚本把补丁打在了业务模块上、实际不生效，1 条测试行写进了真实 `chat.db`；
  已清理干净。补丁要打在 `database.DB_PATH` 或用 `AIONSHOME_DATA_DIR`，不要打在业务模块上。）
- **测试只跑增量**：`scripts\run-tests.ps1 -Name test_xxx`（pytest 走 `-Suite pytest`，JS 走 `node --test`）；既有失败用 baseline 对比判定归属。
- **只读与写台账边界**：纯只读复核禁止改任何文件，收尾用 `git diff -- <排除既有在制品的范围>` 自证；允许更新台账的复核仅可改台账文件并用 `review_ledger.py check` 收尾。
- **禁止 `git add -A`**（见上文「主工作区会被并行会话写入」）。

### 高危结论必须由 Review 方亲自复现

子代理的结论**不必全复核**，但 `severity: high` 的每一条、以及被标成"已修"的每一条，
Review 方都要**自己再跑一遍**——子代理也会报错（2026-11-15 那轮我自己就误报了一条
`[MEMORY:]` 前缀误判，是另一方核实后才纠正的）。

### 交接说明要短

修复方完成后**不写长篇说明文档**，改为：台账里 `status` → `fixed` + 填 `commit`，
再给一页短摘要：**改了哪些 issue（列 ID）、哪些明确不改及原因、哪些必须真机确认**。
复核方拿「台账 + 摘要 + diff」就能开工，不必重读上一轮原始报告。

---

## Git 提交、推送与回滚

- **一个独立功能或修复就提交一次**：完成单个功能/修复并跑过相关增量测试后及时提交，不要把多个无关功能攒成一大包。
  判断尺度：提交信息能用 `<type>: <中文一句话>` 讲清楚，不用"和 / 还有"硬凑多件事；这样出问题时可以精确回滚单个功能。
- **按路径显式 `git add`**：严禁 `git add -A`（见上方「主工作区会被并行会话写入」）。提交前用 `git status` 逐文件核对，确认没有混入别人的在制品、也不要把 `data/`、`downloads/`、安装包、日志或凭据提交进仓库。
- **只提交，不自动推送**：用户明确说要推送时才 `git push`；日常本机改动不要自动同步到 GitHub。
- **推送前必须排查私人信息（严禁随 `git push` 上传）**：执行 `git push` 前逐一核对待推送提交的改动（`git diff origin/main..HEAD`），确认不包含任何本机公网地址 / 个人域名 / 内网穿透或组网地址与端口、个人聊天对话记录、记忆 / 日记原文、真实路径或照片、`.env` / API Key / 凭据与导出文件；即使写在配置模板、文档、注释或测试用例里也不允许提交推送。
- **回滚优先 `git revert`**：已提交的改动用 `git revert <hash>` 做反向提交，避免 `git reset --hard` 丢历史或强推。
  - 若目标提交改过 `database.py` 表结构，回滚代码前先备份 `aion-chat/data/chat.db`（git 只管代码，不管真实数据）。
  - 回滚代码后记得用 `重启小家与QQ.bat` 真正换进程；如涉及 `static/` 下 js/css，留意 `?v=` 版本号避免浏览器和 App 吃旧缓存。

## 记忆压缩链路与 Seeky「记忆整理」的现状（2026-11-16）

- **压缩走日历三级阶梯，不要另起炉灶**：`aion-chat/memory_compression.py` 实现 stage0 原子记忆 → stage1 日记忆 → stage2 周记忆 → stage3 月记忆，
  保留期分别是周期结束后 7 / 90 / 365 天；旧原料**归档**（`archive_state='cold'`）而不是删除，
  `memory_compression_batches` / `_batch_inputs` / `_batch_outputs` 三张表记录「哪条原料压成哪条产物」，出问题可回溯。
  触发入口在 `memory_compression_scheduler.py` 与 `routes/memories.py`。
- **2026-11-16 实测进度**：main daily 完成 22 批（706 条原料 → 435 条产物），现有 360 条日记忆覆盖 2026-08-30 → 11-08；
  chatroom daily 完成 1 批（9 → 6）。**周压缩、月压缩尚无候选**，不是坏了——周要满 90 天、月要满 365 天，最早的数据才 2 个多月。
  主库规模：`memories` 1192 条（active 原子 126、cold 原料 706、日记忆 360）。
- **Seeky「记忆整理」保持封存，不要解禁**：它的压缩模式按 `type` 找 `digest` / `seeky_digest` / `seeky_compressed`，
  而现行层级标记是 `compression_stage` + `period_kind`（`type` 只有 `daily` / `important` / `fact`），**口径不匹配，解封也是空跑**；
  且它走 `DELETE FROM memories` 硬删，不接归档溯源，比日历链路风险更高。
  入口就是 `static/seeky.html` 里那个 `disabled` 的「记忆整理（封存）」按钮。
- **Seeky 唯一没被覆盖的能力**：replace / source review 模式会回到原始 `messages` + `chatroom_messages` 重读原话再提炼，
  这是日历压缩没有的（它只压已有记忆）。若以后真要启用 Seeky 记忆整理，**只保留这一条**，
  并且要单独提改动 + 先在 `chat.db` 副本上验证。
- 记这条是因为已经评估过一次：2026-11-16 结论是「继续封存、不动代码」，别重复评估、也别顺手启用。

## 心树 hearttree（2026-11-17 新功能，替代原 Seeky 宠物页）

- **入口**：`/hearttree`（`/seeky` 仍可达，同一份页面）。前端 `aion-chat/static/seeky.html` / `seeky.js` / `seeky.css`
  **已从宠物页整体改写**；后端新文件 `aion-chat/routes/hearttree.py`（前缀 `/api/hearttree`），在 `main.py` 注册。
  **旧 `routes/seeky.py` 保留不动**（含已封存的"记忆整理"半边），前端已不再调用它的聊天接口。
- **三张新表**（只属于心树，不进 `memories` / `chatroom_memories`）：
  `hearttree_threads`（话题 + 本人写的摘要 + 状态 open/closed）、`hearttree_messages`（角色 user/assistant/aion/connor/source）、
  `hearttree_configs`（每人一份人设/模型/effort/上下文长度）。旧 `seeky_messages` 4 条已一次性迁到知的第一棵树。
- **隔离靠服务端，不靠前端**：HTTP 接口的 owner **固定为 user**，岚 / Lumi 的心树只能由服务端内部写入
  （`routes/hearttree.py::hearttree_visit`），所以没有"改个参数就读到别人心树"的路径。
- **摘要由本人维护**：心树不代写、不裁定。入口列「你留下的、还没结束的事」（`summary_state='open'` 的最多 5 条，
  多于 5 条只提示"还有 N 件没标结束"，不静默吞）。三个动作：
  **接着聊**（`POST /threads/{id}/resume`，把该树变回当前树）/ **已经结束了**（`POST /threads/{id}/close`，
  封存并从入口沉进历史）/ **说点别的**（发送时 `include_summary=false` + `include_history=false`，
  上次的完整对话不自动影响本轮）。多棵开着时以 `updated_at` 排序取当前树。
- **出口一律"另存"**：`POST /api/hearttree/extract` 的 target ∈ `private_note` / `diary` / `locked` / `todo`，
  **永远新建**，不回写、不覆盖原来的日记页或私人页；暗号页必须带 `passphrase`（缺暗号直接 422）。
  知的日记/暗号页**必须显式给 readers**——`rooms._default_readers` 对 owner='user' 的非 private 笔记返回 `[]`，
  不传就是没人能读。`referenced_note_id` 可以只读关联来源笔记。
- **AI 侧（岚 / Lumi）**：`autonomy.py` 的自主行动 `seeky_interaction` 已改成"进自己的心树待一会儿"
  （action key 保留不变，避免 `actions_json` 持久化迁移）；它们闲时醒来 → 进心树 → **最多 20 轮**
  （硬上限 `MAX_AI_ROUNDS`，自己觉得够了就加 `[心树结束]` 标记）→ 收尾时**自己写摘要**并决定
  带走（留在树里 / 自己的私人页 / 自己的日记页 / 近期想法），**剩下的默认留在树里**。
  知看不到内容，事件里只写"XX在自己的心树里待了一会儿"。
- **AI 引用房间素材的规矩**：**AI 自己挑 0~3 篇**（先只给目录，再按选择加载正文），然后**自己写"要注入的内容"**，
  心树那边只看到 AI 亲手写下的那一段——**原始正文不整篇进心树上下文**。暗号页**不带**。
  注入块必须标明来源作者（"这是你自己写的" / "这是知写给你的"）。
- **默认模型**：`AGY · Claude Opus 5.5`，推理等级 `medium`（`hearttree_configs.effort`，
  经 `stream_ai` 的 `meta["reasoning_effort"]` 传到 AGY CLI 的 `--effort`）。
- **测试**：`aion-chat/test_hearttree.py`（10 例：隔离 / 摘要 / 三动作 / 上下文边界 / 三出口另存 / 素材注入）。

### 每人各自设定心树提示词（2026-11-17 补）

- **数据层本来就是每人一份**：`hearttree_configs` 以 `owner_id` 为主键（name / persona / model / effort / context_limit / prompt_updated_at）。
  岚、Lumi 第一次进心树时自动建自己那行；`hearttree_visit(actor)` 读的是**她自己那行**的提示词 → 三棵树的调子互不影响。
- **两个入口**：
  1. **知替她们配** —— 家庭动态页每个角色「配置」里有一栏「心树提示词」（`static/family-dynamics.html` 的 `renderRoles` +
     `loadHeartTreePrompt` + `saveActor`），展开配置时从 `GET /api/hearttree/config/{owner}` 懒加载，保存走
     `PUT /api/hearttree/config/{owner}`。
  2. **她们自己改** —— `hearttree_visit` 进树前调 `_maybe_update_own_prompt(actor)`，问本人"要不要改这棵树的提示词"，
     本人写新版本就整段替换（只许改人设，不许改模型 / effort）。
- **隔离没破**：这两个接口**只返回配置、只写配置**，永远不返回任何人的心树对话内容；
  能读心树内容的 HTTP 接口仍然只有 `owner='user'` 那套（`/api/hearttree/messages` / `/send`）。
- **防漂移**：本人自改有 **3 天冷却**（看 `hearttree_configs.prompt_updated_at`，不是 `updated_at`——
  用 `updated_at` 会挡住**第一次**自改，因为配置行刚建时它就是创建时间）。
- **配置写入是"局部合并"**：`HeartTreeConfigUpdate` 字段全为 `Optional`，`update_config` 只覆盖传了的字段，
  没传的保持原样（否则只改提示词会把 model / effort 冲掉）。
- **每棵树的提示词 = 三段**（2026-11-17 定版）：
  1. **调子**（每人自己那段，页面可编辑）：知和岚同一版；Lumi 是"陪她打滚、吐槽、拆穿嘴硬"那版。
  2. **屋子有谁**（`HOUSEHOLD_LINE`，代码里共用一份，三棵树一模一样）：
     "这屋子里住着四个人：知（人类）、岚（AI）、Lumi（AI），还有你——心树。话题里可能会提到他们中的任何一个。"
  3. **当前跟你说话的是谁**（代码按 owner 生成，不写进提示词，免得三处手写、改一次漏一处）。
- **刻意不写"不替他下结论"这类边界规则**：每棵树本来就隔离、拿不到别人的内容，
  边界靠权限而不是靠嘱咐；写太多反而让心树变得像心理咨询室、说话变短变拘谨。
- 页面设置里的字段叫「这棵树的调子」，下面有一行只读说明讲清背景是固定的。

### 心树出口是"自己写"，不是"选段照搬"（2026-11-17 定版）

- 知选中的片段只是**预填**。点出口后弹一个面板，textarea 里已经填好你选中的原话，
  **你可以改写、只留一句、重写一遍、删掉不想留的**；存进去的是**你写的这版**，
  心树里的原对话一个字都不动。
- 出口名 → 房间笔记状态名的映射写在 `extract_endpoint` 里（`private_note` → `private`，
  `diary` → `diary`，`locked` → `locked`）。**两套名字不是一回事**：
  之前直接传 `body.target` 当 status 用，导致三个出口全部 422（"不支持的笔记类型"）。
- 暗号页额外要暗号（缺暗号 422）；面板里的暗号/提示字段只有选暗号页时才出现。
- "留在树里"= 什么都不存，只把选中取消掉。

### AGY CLI 是串行的：心树和 Lumi 的聊天不会并发（2026-11-17 核实）

- `antigravity_cli.py` 里 `_requests = asyncio.Semaphore(1)`，`_stream_chat` 用 `async with _requests:` 包住整个子进程生命周期
  → **服务进程内所有 AGY 调用（聊天室 Lumi、心树回话、别的页面）严格排队，同一时刻只有一个 agy.exe 在跑**。
  心树用 `AGY · Claude Opus 5.5`、Lumi 聊天用 `AGY · Gemini 4 Argon`，模型不同不影响：每次调用都是独立子进程 + 独立会话。
- 因此**不会出现 "another opener"（AGY 的 trajectory SQLite 被另一个 opener 占用）**——那只在**两个进程**同时用 AGY 时才会发生
  （例如服务在跑 + 命令行手动跑心树脚本），已有 `_stream_with_start_retry`（2.5 秒重试一次）兜底。
- **要留意的副作用是排队**：Lumi 正在回消息时，心树回复会等她说完；反过来也一样。
  一次完整心树访问 = 最多 20 轮 × 1 次 Opus 调用 ≈ 几分钟，**这期间 Lumi 在聊天室发消息会明显变慢**。
  真要隔离就得给心树单独的 AGY 进程/工作区（复杂度和风险都高），先观察实际排队情况。
- 共享工作区 `CHAT_WORKSPACE = DATA_DIR/antigravity-login`：agent 配置文件每次都重写（内容相同，无害）；
  图片走每次调用独立的 `tempfile.TemporaryDirectory(prefix='turn-')`，不打架。

### 心树摘要草稿（2026-11-17 加）

- `POST /api/hearttree/summary-draft`：让心树根据当前话题的对话起一段**第一人称摘要草稿**，只回给页面、**不落库**；
  存不存、怎么改由本人决定（草稿 ≠ 代写）。
- 页面：摘要弹窗里「让心树起个草稿」按钮；动作条里「写摘要」= 把选中内容预填进摘要框再改。
- 知 2026-11-17 已存了第一棵树的摘要（"刚搬进来的时候"已封存，当前话题"新话题"有摘要）。

### 心树的第四个出口：开小窗跟知说（2026-11-17 加）

- 岚 / Lumi 在心树聊完收尾时，除了"留在树里 / 私人页 / 日记页 / 近期想法"，
  还可以选 **`private_chat`**：把这次挑中的某段内容，**写成它想跟知说的话**，
  作为一条消息发到**它们的单聊**（岚 → 主私聊；Lumi → 她的私聊房间）。
  实现：`_send_hearttree_to_private()` → `autonomy._save_private_message(owner, content, force_private=True)`，
  并记一条家庭动态"XX从心树带了一段回来跟你说"。
- **带什么、怎么说由 AI 自己决定**（它在收尾 JSON 里自己写 `content`），不是整段搬运。
- 提示词已加进 `AI_USAGE_HINT` 和收尾 instruction；"留在树里"仍然是默认（不带走就什么都不发）。
- **注意**：这个出口会真的给知发消息。自主行动触发时可能在你不知情的情况下收到一条——
  这是设计意图（"她自己选择把哪些东西带回来跟我聊"），但频率受自主行动的间隔限制（60–210 分钟一次）。
- **收尾可以同时选多个出口**：`takeaway` 可以是单个对象，也可以是数组
  `{"takeaway":[{"target":"private_note","content":"…"},{"target":"private_chat","content":"…"}]}`，
  每个数组元素各带一个出口。2026-11-17 补的：原来只能选一个，岚/Lumi 想"既写私人页又跟你说话"做不到。
- **实测记录（2026-11-17）**：强制岚走了一次心树（2 轮，她自己挑了 2 篇房间笔记带进来），
  收尾选了 **stay**（"暂时没有要带走的话"）→ **没有给你发消息**。
  也就是说它不会每次都来烦你；"开小窗"是它自己决定要不要用的。
  单聊发送路径单独验过：消息落在 `messages`（岚 → `conv_lan_raw_0019` 主私聊）+ 家庭动态"XX从心树带了一段回来跟你说"，测试数据已清。

### 暗号页出口（AI 侧补齐，2026-11-17）

- 知那侧本来就有"存暗号页"（`extract_endpoint` 的 target='locked'，要自己填暗号 + 提示）。
- **AI 侧这次补上了**：收尾 takeaway 的 target 枚举加上 `locked`，
  AI 自己给 `passphrase`（暗号）+ `hint`（提示）——暗号页的读者是知（`_default_readers` 对 aion/connor 给 ['user']）。
- **兜底**：AI 选了 locked 却没给暗号 → 自动退回私人页，**内容不丢**（不能因为缺暗号把内容写没了）。
- 测试：`test_actor_can_write_a_locked_page_with_its_own_passphrase`、
  `test_locked_without_passphrase_falls_back_to_private_note`。

### 心树入口两块的分工（2026-11-17 修）

- **「上次摘要」卡 = 当前这棵树的摘要**（只有一块，永远显示当前树）。
- **「你留下的、还没结束的事」清单 = 别棵树的未完结摘要**（最多 5 张，超过只提示"还有 N 件"）。
- **清单必须排除当前树**，否则同一段摘要会同时出现在两块里（用户报的 bug）。
  后端 `unfinished_threads(..., exclude_thread_id=...)` + 前端 `renderPending` 双重过滤。
- 点「接着聊」→ 那棵树变成当前树 → 它的摘要从清单**挪到摘要卡**，清单里换成原来当前树那份——两块始终各显示各的。

### 「继续上次话题」是常驻入口（2026-11-17 补）

- 「还没结束的事」清单只在**别棵树**写了未完结摘要时才有内容；清单空了不代表没有"继续聊"的入口。
- 摘要卡上常驻一个 **「继续上次话题（上一棵树的标题）」** 按钮：跳到**最近一棵别的树**
  （按最后一条消息时间排，不要求那棵树写过摘要）——后端 `previous_thread(owner)` 提供 `previous`，
  `bootstrap` 和 `GET /threads` 都返回它。
- 切换后要刷新 `previous`（`refreshPending()` 里更新并重绘摘要卡），否则按钮文案会指向刚离开的那棵树。
- 两个入口的分工：**「继续上次话题」= 回到上次说话的那棵树**；**清单里「接着聊」= 跳到某件你标记为未结束的事**。
