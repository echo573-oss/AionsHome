# 「主题记忆整理 + 个人思想发展史」方案定稿与施工蓝图

> **定位**：结合用户痛点与仓库双盲架构评审形成的最终施工蓝图（**当前尚未改动生产表结构或业务代码**）。  
> **核心理念**：**日历是编年体（留时间线故事与锚点），主题与思想是纪传体（收细节与演进脉络）**。用共享基础设施同时服务主库（岚）与聊天室（Lumi），严守双库记忆隔离、绝不迁移或破坏现有 `memories` / `chatroom_memories` 真实数据。

---

## 一、已拍板的关键决策

| 议题 | 最终决定 | 具体落地口径 |
| --- | --- | --- |
| **1. 日历压缩分流** | **一步到位（第一阶段直接改造）** | 在 [memory_compression.py](aion-chat/memory_compression.py) 吞掉 `daily` 原卡时，带入启用的主题与思想话题清单，同步吐出 `topic_extracts` 待整理碎片；日历周/月卡保留简短故事与时间锚点，不抄大段细节；畸形提取只记录跳过、绝不拖垮整批日历压缩，也**不写入** `memory_message_coverage`。 |
| **2. 长期单卡与历史旧卡** | **纯折叠、不改原卡状态 + 历史旧卡只读回溯** | 第一版归拢进主题时，按主题看默认折叠成员卡，按时间看一切仍在原处，**不冷藏 `cold` 或标记 `superseded_by`**，随时一键撤销；后续好用再加可选「合并后归档纯单卡」开关。同时为已有历史旧卡提供「一键回溯」筛选，只读摘录进主题，**绝不冷藏或改写已有日/周/月日历正文**，并登记已扫描来源防重复捞取。 |
| **3. 个人思想史可见性** | **按来源自然继承，支持单条手动授权** | 来自岚私聊/主库的节点默认 `allow_main=1, allow_chatroom=0`；来自 Lumi 聊天室的默认 `allow_main=0, allow_chatroom=1`；未来 Obsidian 默认 `0, 0`。记录节点发言人（本人 / 岚 / Lumi），避免把 AI 解释误记成用户观点。仅当对应角色位开放且节点有效时，才允许其短摘要参与该角色召回。 |
| **4. 共享基础设施** | **老表不迁 + `memory_store.py` 统一适配 + 5 张共享新表** | 保留 `memories` 与 `chatroom_memories`（27+ 生产模块与现有 `chat.db` 数据稳妥不变），新建 `memory_store.py` 封装双库读写与强制 scope 校验（缺 scope 直接拒绝）；主题与思想数据放进 **5 张独立新表**，不塞进老表，不接管「记忆星云」，不改 SQLite `journal_mode=delete`。 |
| **5. 召回方式** | **复用现有混合检索，不做极简目录翻卡** | 不新增每轮额外模型调用；收口在底层共享召回路径（覆盖 `routes/chat.py` 3 处、`context_builder.py`、`chatroom.py` 等全部入口），依托现有向量 + FTS5 + RRF 打分自然召回，**占用现有记忆预算最多 1～2 条**；时间意图优先日历卡，非时间意图按 `source_memory_ids` 血缘对来源日/周卡降权；命中已有确认「修正/推翻」后继的旧思想节点时零成本附一句演进防过期提示；支持开关一键回退旧召回。 |
| **6. Obsidian 接入节奏** | **本轮不接代码，单列待办文档** | 接口与预留字段按 [obsidian-thought-graph-backlog.md](obsidian-thought-graph-backlog.md) 预留，等小家内主题与思想脉络稳定后再启动。 |

---

## 二、待确认的新增数据库表结构（需用户确认后方可改 `database.py`）

新增 5 张独立共享表，物理隔离老逻辑：

1. **`memory_topics`（主题与思想话题目录）**
   - `id`, `name`, `mode`（`'collection'` 收集型主题卡 / `'thought'` 演进型思想话题）
   - `scope_mode`（`'shared_per_store'` 双库共用定义但各自产卡 / `'main'` 仅主库 / `'chatroom'` 仅 Lumi / `'personal'` 个人思想专题）
   - `description`（一句话说明，直接供日历压缩分流与历史筛选使用）
   - `compression_enabled`, `enabled`, `created_at`, `updated_at`
2. **`memory_topic_cards`（收集型主题活卡，支持自动分卷防向量稀释）**
   - `id`, `topic_id`, `store`（`'main'` / `'chatroom'`，严禁空值或混库）
   - `volume_index`（默认 1，单卷超过约 1200～1500 字时自动封卷开下一卷，防止多本书混在一起稀释向量）
   - `title`, `summary`（完整结构化摘要正文）, `keywords_json`, `status`（`'draft'` / `'active'` / `'stale'` / `'archived'`）
   - `embedding`（向量 BLOB）, `embedding_model`, `allow_recall`, `created_at`, `updated_at`
3. **`memory_thought_nodes`（个人思想节点——保留历史不覆盖）**
   - `id`, `topic_id`, `origin_store`（`'main'` / `'chatroom'` / 预留 `'obsidian'`）
   - `author_role`（`'user'` / `'aion'` / `'connor'`）, `viewpoint_date`（当时日期）, `stance_title`, `content`, `keywords_json`
   - `source_kind`（`'chat_msg'` / `'memory_card'` / `'compression_extract'` / 预留 `'obsidian_clip'`）, `external_ref`（JSON，预留 Obsidian 路径、小节与哈希）
   - `allow_main`, `allow_chatroom`（可见性开关）, `status`（`'draft'` / `'active'` / `'stale'` / `'retracted'`）
   - `embedding`, `embedding_model`, `created_at`, `updated_at`
4. **`memory_thought_edges`（思想演化关系边）**
   - `id`, `topic_id`, `from_node_id`, `to_node_id`
   - `relation`（`'continues'` 延续 / `'refines'` 修正补全 / `'reverses'` 推翻转向 / `'supports'` 印证 / `'tension'` 矛盾张力 / `'bridges'` 跨界连接）
   - `reason`（人话说明「为什么变化/关联」）, `evidence_ref`（JSON，指向聊天气泡/记忆 ID）
   - `status`（`'suggested'` 待确认 / `'confirmed'` 已确认 / `'dismissed'` 已忽略）, `created_at`, `updated_at`
5. **`memory_topic_links`（统一溯源、折叠成员、日历吐料收件箱、历史扫描标记与源失效联动）**
   - `id`, `topic_id`, `target_kind`（`'topic_card'` / `'thought_node'` / `'topic_inbox'` 待整理碎片 / `'scan_mark'` 历史已扫描锚点）
   - `target_id`, `source_store`（`'main'` / `'chatroom'` / `'obsidian'`）, `source_type`（`'memory'` / `'message'` / `'batch_candidate'`）
   - `source_id`, `source_status`（`'valid'` / `'edited'` / `'deleted'`）, `excerpt`, `status`（`'active'` / `'folded'` / `'reverted'`）, `created_at`, `updated_at`

---

## 三、模块拆分方案（不向百 KB 巨型核心文件堆代码）

- **新增共享后端模块**：
  - `aion-chat/memory_store.py`：封装 `memories` / `chatroom_memories` 的统一只读/写入原语与强 scope 校验，供主题、思想与压缩模块共用。
  - `aion-chat/memory_topics.py`：主题管理、候选自动筛选、历史旧卡只读回溯、收件箱碎片合并与分卷控制、一键撤销。
  - `aion-chat/memory_thoughts.py`：思想节点创建（含发言人归属与权限默认继承）、演进红线建议生成与确认、时间轴/局部图构建、演进防过期摘要拼装。
  - `aion-chat/routes/memory_topics.py`：主题、回溯、合并/撤销与思想脉络的全部 HTTP 接口（独立新路由模块）。
- **对现有模块的最小必要对接**：
  - `aion-chat/database.py`：注册上述 5 张新表与索引（经用户确认后改动）。
  - `aion-chat/memory_compression.py`：在 `daily -> day`（及可配的周级）压缩 Prompt 传入启用主题清单，解析可选 `topic_extracts` 落入 `topic_inbox`（同时放宽不计入原文压缩膨胀拦截但单设字数防爆检查、保留日历故事锚点、异常容错跳过）。
  - 删除/编辑源保护：私聊/聊天室消息删除与旧记忆删除/编辑入口同步通知标记 `memory_topic_links.source_status`，若一张主题卡或思想节点全部有效来源均已失效，自动标为 `'stale'` 退出召回与索引。
  - `aion-chat/memory_ranking.py` / 共享召回层（覆盖 `memory.py`、`chatroom.py`、`context_builder.py`、`routes/chat.py` 等全部主入口）：接入主题卡与已授权思想节点的混合检索排序、时间意图 vs 血缘降权与开关兜底。
- **前端独立模块**：
  - `aion-chat/static/memory-topics.js` + `memory-topics.css`：在 `memory.html` 新增「按主题」与「我的思想脉络」页签（默认单话题时间轴 + 点击节点按需展开局部彩色连线与理由 + 待确认红线队列 + 一键历史回溯弹窗），周/月卡详情卡附加只读「关联主题」跳转徽标。记住每次修改 JS/CSS 后同步更新对应 HTML `?v=`。

---

## 四、3 期开发与验收路线

### M1：共享底座 + 主题整理 + 历史回溯 + 日历压缩分流（先不接聊天召回）
- **交付范围**：5 张新表建表、`memory_store.py` 共享层、主题配置、日历压缩 `daily` 分流（含留锚点与防膨胀边界）、历史旧卡只读回溯预览/确认与 `scan_mark` 防重复、纯折叠主题归纳与一键撤销、记忆库「按主题」页与周/月卡关联跳转入口。
- **重点验收**：
  - 日历压缩吞 `daily` 后同时写出带故事锚点日卡与 `topic_inbox` 碎片；即使 `topic_extracts` 为空或局部格式异常，原有日历压缩仍 100% 正常提交；绝不写入 `memory_message_coverage`；
  - 历史回溯摘录旧周/月卡后，旧日历卡 `archive_state` 保持 `'active'`、正文一字不改，第二次点回溯不会重复摘同一张旧卡；
  - 归拢与撤销全流程通过，岚与 Lumi 严格不串库。

### M2：「我的思想脉络」与源失效联动
- **交付范围**：思想节点与 5 种演进红线草稿确认、从聊天气泡/记忆详情一键收进思想节点（严格区分发言人、`allow_main`/`allow_chatroom` 默认继承）、单话题演变时间轴与局部彩色关系图视图、旧聊天与旧记忆删改后的 `source_status` / `stale` 联动保护。
- **重点验收**：
  - 修改摘要不覆盖历史节点观点；只有顺序无证据时不乱画因果红线；
  - 在页面上可把来源于岚与 Lumi 的节点并排串进同一思想时间轴，但各自可见性开关独立可控；
  - 删除或清空支撑来源后，对应卡片/节点自动退出召回与活跃展示。

### M3：共享召回接入与离线标尺对照
- **交付范围**：收口 `memory.py` / `chatroom.py` / `context_builder.py` 等全部聊天与群聊召回入口，纳入激活的 `memory_topic_cards` 与已授权 `memory_thought_nodes`（复用向量 + FTS5 + 现有预算内最多 1～2 条、时间意图优先日历卡、非时间按血缘降权来源日历卡、旧思想附一句演进提示、总开关秒级回退旧召回）。
- **重点验收**：
  - 扩充 `eval_memory_ruler.py` 与隔离回归测试：同名主题跨库绝不串台、关掉总开关立刻回退原召回、删源或关闭授权后立即停止命中、问某周仍优先日历锚点、问书单/思想演变准确命中对应卡片与最新演进提示。
