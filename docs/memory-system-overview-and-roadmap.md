# AionsHome 记忆系统现状与演进设想总览

> **文档用途**：汇总当前 AionsHome 记忆系统的真实落地架构、已完成里程碑、已规划路线、核心工程红线与待探讨优化方向，方便在新会话中快速对齐上下文，进一步讨论记忆系统的深层优化可能性。  
> **更新日期**：2026-11-27（M1 已完成并通过 Codex 独立复核 8/8 `verified`，尚未重启接入线上日常试用）

---

## 一、记忆系统现状（已经落地了什么）

### 1. 总体定位与双库格局

AionsHome 同时维护两套独立角色记忆，**代码与界面逐步共享，数据与总结进度严格隔离**：

| 维度 | 主记忆库（岚） | 第二记忆库（Lumi） |
| --- | --- | --- |
| 原有核心数据表 | `memories` | `chatroom_memories`（`connor` 范围） |
| 自动总结锚点 | 独立文件 `data/digest_anchor.json`（需与 `chat.db` 成对备份） | SQLite 表 `chatroom_digest_anchors` |
| 记忆管理界面 | 共用 `/memory`（`memory.html` + `memory-library.js` + `memory-topics.js`） | 同左，按 `store` 切换 |
| 主题与思想新表 | 共用 5 张独立共享表，通过 `store` / `origin_store` / `source_store` + `memory_store.py` 强隔离 | 同左 |

> **关键约束**：群聊原文可以分别被岚和 Lumi 各自总结，但各自产物归各自记忆库，绝不能按「来自聊天室」粗暴合并或互相串联可见。

### 2. 写入与防重链路

- **四条写入入口**：
  1. **自动摘要（digest）**：私聊 `main._auto_digest_loop` 与聊天室 `chatroom._connor_1v1_auto_digest_loop`（默认门槛 ≥ 40 条消息）。
  2. **手动总结**：`manual_digest`（无条数门槛）与 `digest_chatroom`（当前仍带 ≥ 40 条门槛）。
  3. **显式写入**：对话中通过 `[MEMORY:...]` 标记触发，经 `memory_write_policy.py` 分类落库（`daily` / `long_term` / `friend` / 角色想法等）。
  4. **外部记忆导入**：`external_memories.py`。
- **跨通道覆盖防重（`memory_coverage.py`）**：
  - 按「所属库 + 来源消息 ID」整轮登记与过滤，**不靠向量相似度判重**（历史实测向量相似度无法可靠区分重复与相似新事）。
  - 主题整理/归拢**禁止**写入 `memory_message_coverage`，避免干扰正常自动总结进度。

### 3. 编年体：日历三级压缩（`memory_compression.py` / `memory_compression_scheduler.py`）

- **阶梯压缩**：`stage 0` 原始日常卡 → **日卡（day）** → **周卡（week）** → **月卡（month）**，支持调度器自动检查与工作台手动触发。
- **冷热分层不硬删**：压缩成功的旧原料卡标记为 `archive_state='cold'`，保留在库内供原文溯源与主动深搜，不物理删除（旧版 Seeky 记忆整理因硬删且口径不符已永久封存）。
- **已接入主题分流（M1）**：在 `daily -> day` 压缩时，若存在启用且开启分流的主题，会把主题清单带入 Prompt，同步吐出可选 `topic_extracts` 落入主题待整理收件箱（`topic_inbox`）；同时保留日卡故事锚点，且对畸形/无效引用（如非数组、错 ID、`null`）严格容错跳过，绝不拖垮正常日压缩。
- **实战现状**：日压缩已开始积累产物，但最早真实数据尚未跨过 90 天 / 365 天门槛，周压缩与月压缩尚未进入真实长期数据调优阶段。

### 4. 纪传体：主题记忆整理 M1（刚落地，8/8 独立复核通过）

为解决「长期散卡越攒越多、跨月讨论被按时间拆散、日历压缩不能跨桶归拢」的痛点，M1 已落地以下共享基础设施（详见 [memory-topics-and-thought-graph-design.md](memory-topics-and-thought-graph-design.md)）：

- **统一适配层（`memory_store.py`）**：封装 `memories` / `chatroom_memories` 的统一只读/检索原语与强制 `store` 范围校验（缺 scope 直接拒绝）。
- **5 张独立共享表（已建表，不迁移老表）**：
  - `memory_topics`（主题/思想话题目录，支持 `shared_per_store` / `main` / `chatroom` / `personal`）
  - `memory_topic_cards`（收集型主题活卡，含 `version` 乐观锁与超过约 1400 字自动开新卷防向量稀释）
  - `memory_thought_nodes` & `memory_thought_edges`（已建表预留，M2 启用业务与 UI）
  - `memory_topic_links`（统一承载折叠成员、日历吐料收件箱 `topic_inbox`、历史已扫描锚点 `scan_mark` 与未来源状态）
- **纯折叠 + 可撤销**：归拢进主题活卡时，**不修改、不冷藏**原有单卡和日历卡；支持一键撤销并退回已合入的收件箱碎片。
- **历史旧卡只读回溯**：支持全库 FTS5 + 字面兜底 + 向量筛选，突破最近 600 条时间窗口限制；使用 `(before_ts, before_id)` 复合游标 + 跨窗口 `exclude_ids` 去重（不漏中间卡也不跨页重复）；支持「只标记已看」持久化避免重复打扰；周/月卡详情显示可跳转的「关联主题」徽标。
- **注**：M1 阶段**尚未接入聊天召回**，先验证归拢体验与稳定性。

### 5. 召回、检索治理与离线评测

记忆检索核已从巨型 `memory.py` 渐进拆分为独立模块：

- **向量加速与治理（`memory_vectors.py`）**：模型指纹校验、基于 SQLite 触发器代际的 NumPy 向量矩阵缓存、缺失向量待补表（`memory_pending_vectors`）与有界补算。
- **全文检索（`memory_fts.py`）**：零外部依赖的 CJK bigram FTS5 索引与分块后台预热。
- **混合排序（`memory_ranking.py`）**：向量 + FTS5 + RRF 融合、超时词法降级、时间意图加权、FTS 寒暄防噪与展示层去重。
- **过期替代与主动深搜（`active_memory_search.py`）**：
  - 普通召回主要面向 `active` 活跃卡；需要回查历史细节时由主动记忆搜索下探 `cold` 冷档与聊天原文。
  - 长期记忆支持 `superseded_by` 替代关系（旧事实转冷并标记过期）；主动搜索命中已替代旧卡时，会沿替代链提示「已过期旧事实」并附带最新替代记忆。
- **零 LLM 离线标尺（`eval_memory_ruler.py`）**：用于不花模型费用量化回归召回排序与治理改动。

### 6. 周边相关但职责独立的模块（不建议混为一谈）

- **生活日记（`life_diary.py`）**：面向个人日记归档（独立文件写入，与 `post_sentinel` 互补，禁止合并）。
- **心树（`hearttree`）**：独立三张表与专属思考空间，与 `memories` 彻底隔离。
- **记忆星云（`memory_nebula`）**：基于独立生成数据的可视化星图，不接管为个人思想演化真值库。
- **私密备忘（`private_memos`）**：独立私密备忘通路。

---

## 二、已规划的后续路线（已定稿但尚未开工）

### M2：「我的思想脉络」+ 源失效联动保护
- **个人思想节点（`memory_thoughts.py`）**：
  - 记录「我当时怎么想、后来为什么变了」，修改摘要不覆盖历史观点。
  - 支持从聊天气泡、记忆详情一键收进思想节点，明确标注发言人（本人 / 岚 / Lumi），避免把 AI 观点错记到用户头上。
  - **可见性自然继承 + 单条授权**：主库来源默认 `allow_main=1, allow_chatroom=0`，聊天室来源默认 `0, 1`，未来外源默认 `0, 0`；用户在个人页可跨来源并排看时间轴，但角色间绝不因连线越权读对方私聊。
- **演进关系边与界面**：
  - 支持 6 种关系（`continues` 延续 / `refines` 修正补全 / `reverses` 推翻转向 / `supports` 印证 / `tension` 矛盾张力 / `bridges` 跨界连接），无证据时只排时间不乱画因果。
  - 前端默认单话题时间线，点节点再按需展开局部连线与理由（不做一打开铺满全库的星图）。
- **源删改联动保护**：
  - 旧聊天消息和旧记忆被编辑或删除时，同步更新 `memory_topic_links.source_status`；当一张主题活卡或思想节点失去全部有效支撑来源时，自动标 `stale` 退出活跃展示与后续召回。

### M3：共享召回接入与离线标尺对照
- 收口全仓聊天与群聊召回入口（主私聊多处回复路径、`context_builder.py`、`chatroom.py` 等），将活跃的 `memory_topic_cards` 与已授权的 `memory_thought_nodes` 短摘要纳入现有混合检索。
- **预算与防重原则**：
  - 不新增每轮额外模型调用、不额外增加总记忆槽位，在现有预算内最多占 1～2 条；
  - 问某天/某周（时间意图）优先日历卡；问某主题/书单/观点（非时间意图）按 `source_memory_ids` 血缘对已归拢的来源日/周卡降权，减少同源复述；
  - 命中已有确认「修正/推翻」后继的旧思想节点时，零成本附带一句最新演进提示防过期；
  - 保留总开关支持秒级回退旧召回，并扩充 `eval_memory_ruler.py` 做离线对照。

### 远期待办（独立归档，暂不抢跑）
- **Obsidian 笔记接入**（详见 [obsidian-thought-graph-backlog.md](obsidian-thought-graph-backlog.md)）：Phase 1 手选段落导入 + 跨源红线建议 → Phase 2 白名单目录只读增量索引 + 可选单向导出到收件箱，严守「Obsidian 为原文唯一主库、绝不修改已有手写笔记、默认不开放给 AI」。
- **周/月压缩实战调优**（详见 [optimization-backlog.md](optimization-backlog.md) 第 8 项）：待真实数据满 90 天 / 365 天触发首批周/月压缩后，再根据真实产物调提示词与冷热权重。

---

## 三、讨论任何新优化时必须守住的硬边界

1. **真实数据不可破坏**：`aion-chat/data/chat.db` 是长期真实记录，严禁破坏性迁移、清空或硬删；动 schema 必须先备份并在副本验证。
2. **双库严格隔离**：底层的存储、整理、检索代码尽量共享，但岚与 Lumi 的记忆产物、召回可见范围、总结进度严格隔离。
3. **存储与并发谨慎演进**：当前 SQLite 仍为 `journal_mode=delete` + `busy_timeout`，切换 WAL 或迁移 `digest_anchor.json` 入库前须在副本压测在线备份与强杀恢复。
4. **不破坏上下文通道与热会话缓存**：记忆注入走统一 `context_blocks.py` 三通道（`CTX_MEMORY` 等），不要增加每轮额外 LLM 调用，也不要高频抖动静态指令区导致 CLI 热会话缓存失效。
5. **渐进拆分、不整文件重写**：`memory.py`（百 KB 级）等核心大文件按清晰职责边界渐进抽离小模块，保留原处兼容导出。

---

## 四、开放给新窗口讨论的优化方向（抛砖引玉）

以下问题尚未定死答案，很适合在新窗口从第一性原理重新审视或探索替代思路：

1. **写入源头质量（比「事后整理」更靠前的问题）**
   - 目前自动总结靠「满 40 条消息」触发，容易把一段闲聊和一段高价值深聊混在同一批里，或让短对话里的重要承诺/观念转折等很久才落库。
   - 是否有更自然的切分触发方式（例如按会话静音间隔、话题切换边界、或轻量分层捕获「硬事实 / 约定 / 情绪 / 观点」）？
2. **记忆的「动态更新、冲突检测与遗忘曲线」**
   - 除日历压缩和手工 `superseded_by` 外，长期单卡（`long_term`）与朋友记忆会随时间不断累积且可能前后矛盾（例如习惯变了、计划取消了、偏好反转了）。
   - 能否在写入或后台维护阶段自动发现高概率冲突候选，给出「替代 / 补充 / 标记已完成」建议，或引入基于「命中频次 + 重要度 + 时间衰减」的冷热分层？
3. **召回效率与「有用性」优化**
   - 现阶段召回主要关注「找得到」，但日常聊天里同样常见的问题是「带进去 5～8 条，真正派上用场的只有 1～2 条，其余白占上下文甚至干扰注意力」。
   - 是否可以优化动态条数截断（低分宁缺毋滥）、按当前对话最近几轮做去冗余（刚聊过的内容不重复召回）、或优化主动深搜（`active_memory_search`）的触发准度？
4. **日历压缩与主题整理的长期配合**
   - M1 刚接通 `daily` 压缩顺手吐 `topic_extracts`。长期跑下来，是否需要防止模型把不相关细节硬塞进主题收件箱（收件箱噪音膨胀）？
   - 等周/月压缩真正跑起来后，周卡如何感知「哪些细节已经被某主题卡完整收走」，避免日历和主题各写一套详述？
5. **双库基础设施的进一步统一与减债**
   - `memory_store.py` 目前只服务于主题/回溯层；主私聊和聊天室的 digest 锚点（JSON vs DB 表）、总结触发逻辑、手动总结门槛（0 vs 40）、召回拼装仍存在双套实现。
   - 哪些共性值得收口进共享层，哪些差异（如人设、群聊多人发言人、1v1 vs 多人上下文）应明确保留？
6. **思想演化（M2）的低打扰辅助体验**
   - 如果全靠用户手动点「记为思想节点」，会不会太麻烦导致荒废？如果全靠 AI 自动提取，又容易噪音大或把 AI 观点算到用户头上。
   - 怎样的半自动节奏（例如仅对显式开启的思想话题在日/周整理时产出轻量候选，或检测到明显观点反转时在收件箱轻提示）最贴合真实使用习惯？
7. **记忆系统的「可观测性与自检」**
   - 目前缺少直观的运行画像：比如各类型卡数量分布、冷热比、向量缺口率、最近聊天中每条记忆实际被召回的次数、常年零命中的沉睡卡比例、以及压缩后信息损益评估。
   - 怎么在不增加日常开销的前提下，补一套轻量体检指标，用真实数据而不是拍脑袋指导后续调优？
8. **底层可靠性与性能隐忧**
   - `digest_anchor.json` 非原子写与独立于 `chat.db` 事务的长期隐患；
   - 记忆量从几百条增长到数千/上万条后，向量矩阵缓存、CJK bigram FTS5 体积与同步耗时、冷档检索速度的瓶颈预判。

---

## 五、相关设计文档与核心入口索引

- 主题与思想脉络定稿蓝图：[docs/memory-topics-and-thought-graph-design.md](memory-topics-and-thought-graph-design.md)
- Obsidian 接入待办规划：[docs/obsidian-thought-graph-backlog.md](obsidian-thought-graph-backlog.md)
- 全仓运行约定与记忆红线：[docs/architecture-notes.md](architecture-notes.md)
- 长期优化待办清单：[docs/optimization-backlog.md](optimization-backlog.md)
- 核心代码模块：`aion-chat/memory.py`、`memory_store.py`、`memory_topics.py`、`memory_compression.py`、`memory_compression_scheduler.py`、`memory_coverage.py`、`memory_vectors.py`、`memory_fts.py`、`memory_ranking.py`、`memory_write_policy.py`、`active_memory_search.py`、`eval_memory_ruler.py`、`routes/memory_library.py`、`routes/memory_topics.py`。
