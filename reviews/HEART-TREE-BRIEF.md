# 心树 hearttree 功能复核 brief（派给 Codex）

> 背景与规则见 `AGENTS.md` → 「Review 协作协议（2026-11-16 立）」。
> 台账：`reviews/2026-11-17-hearttree.issues.json`（**由你登记 issue 并 seal**）。
> 模板来源：`reviews/BRIEF-TEMPLATE.md`。

---

## 你要做的事

复核**心树 hearttree** 这个功能的实现。它把原来「小鲸鱼宠物页」（水族箱 / 喂食 / 照顾）整体改写成了**家庭树洞**：

- 知（user）、岚（aion，主私聊）、Lumi（connor，聊天室）**各有一棵互相隔离的心树**
- 每棵树的对话、摘要、提示词都存在自己的表里，**不进 `memories` / `chatroom_memories`**
- 摘要由**本人**写（「上次摘要 · 路标」），心树不代写；入口列「你留下的、还没结束的事」
- 出口由本人选：留在树里 / 存私人页 / 存日记页 / 存暗号页 / 存最近惦记的事（知侧），
  岚 / Lumi 侧另有「存近期想法」和「开个小窗跟知说」
- 岚 / Lumi 的心树由**自主行动**触发（最多 20 轮，自己觉得够了就停），**知看不到她们树里的内容**

## ⚠️ 先看这条：台账是空的，这是**预期的**，不是坏了

`reviews\2026-11-17-hearttree.issues.json` 的 `issues` 数组**故意留空**，因为：

- 登记 issue 的人是**你**（Review 方）。修复方预先把 issue 填好，等于自己给自己打分。
- 所以「台账空」不代表「没人发现问题」，只代表「**还没人登记**」。
- `review_ledger.py todo` 在空台账上**不输出任何内容**，`list` 显示「（无匹配）」——这是工具的正常行为，**不是工具坏了**。

**你的第一个动作**：自己读代码找问题，找到一条就登记一条（编号 AH-20261117-01、-02…），
写清 trigger / impact / fix_hint / evidence，**全部登记完再 seal**，然后才允许开始改代码。

**不要跳过登记直接改代码。** 历史上就发生过：修完代码台账还是空的，结果没人说得清这条改动到底是
「登记过的 issue」还是「顺手改的」，复核方无从下手。

如果你已经先改了代码（比如手滑、或者以为台账里已有条目），那就把改动对应的 issue **补登记**，
再 seal，并注明 commit 号 —— 补登记比不登记好，但顺序别再错。

---

## 必读前置

1. `D:\AionsHome\AGENTS.md`（工程约定、上下文三通道、数据安全铁律、测试策略、Review 协作协议）
2. 台账 `reviews\2026-11-17-hearttree.issues.json`
3. 本 brief（下面「设计决策（不是 bug）」一节能省你不少误报）

---

## 复核范围

- 功能提交：`0474014`（主功能）、`2527382`（入口重复显示摘要的修复）、`2597cfd`（常驻「继续上次话题」入口）
- 文件清单：见台账 `scope_files` 字段（11 个文件）
- **不归你审**：`9194906`（自主醒来摄像头开关）、`d3260e2`（记忆星云）、`8fd3261`（运维脚本）——那是别的活
- **与本次无关（不要纳入）**：工作区里并行会话的在制品（`aion-chat/mcp_chat.py`、`aion-chat/mcp_client.py`、
  `aion-chat/static/playground.*`）、未跟踪目录 `downloads/`、`memory-sky/`

## 取码方式（重要，别搞错）

本轮改动**全部已提交**：

- 取内容用 `git show <hash>:<path>`，**不要用工作区文件代表提交内容**（主工作区有并行会话在写，
  `autonomy.py` / `main.py` / `static/family-dynamics.html` 这三个文件尤其容易混）。
- 基准提交：`2597cfd`
- 看改动全貌：`git diff 707714c..2597cfd -- aion-chat/routes/hearttree.py aion-chat/static/seeky.js ...`
  （`707714c` 是心树功能开始前的 HEAD）

## 怎么取 issue

1. `python scripts\review_ledger.py --ledger reviews\2026-11-17-hearttree.issues.json list` 看当前台账
   （**空台账上 `todo` 不输出任何东西，这是正常的**，别当成"没找到待修项"就以为活干完了）
2. 逐条读代码 → **自己写脚本复现**（放 `%TEMP%`，不要写进仓库），确认现象消失
3. 复核确认后，把该条 `status` 推到 `verified`、填 `evidence.verification` 与非空的 `evidence.cmd` / `evidence.result`
4. **不要改** `title` / `severity` / `file` / `line` / `trigger` / `impact` / `found_by` / `fix_hint`
   以及 `_locked_snapshot` / `locked_digest`
5. **交付前 `seal` 全部 issue**（包括你新登记的）：
   `python scripts\review_ledger.py --ledger reviews\2026-11-17-hearttree.issues.json seal`

## 发现问题怎么分诊（默认按这个走，不用每次问我）

| 发现的东西 | 怎么办 |
| --- | --- |
| **心树范围内**的 bug（`scope_files` 里的文件、心树自己的逻辑） | 登记进本台账，编号续 AH-20261117-NN，走 seal → 修 → `status=fixed` |
| **心树范围外**的 bug（比如聊天文件、记忆库、别的功能） | **不要**塞进本台账。单独写进 `reviews/<YYYY-MM-DD>-<scope>.issues.json` 或直接单独 commit，收尾时用大白话单列一条告诉我 |
| 只是**风格 / 可读性 / 重构建议**，不影响正确性 | 不登记 issue，收尾时一句话列出来，让我自己决定要不要做 |
| 需要**我拍板**才能定的（产品取舍、要不要改行为） | 登记为 issue，`severity` 写 `needs-human`，`fix_hint` 里写清「我建议 X，因为 Y，但需要你定」 |
| 涉及**真实数据**（`aion-chat/data/`）或需要改数据库结构的 | 停下来问我，别自己动。先在副本上验证 |

小问题不用攒着 —— 发现一条修一条、登记一条，别为了「等凑齐一批」压着不修。

## 数据隔离（必须照做）

脚本开头（**任何 `aion-chat` 模块导入前**）放这套：

```python
import os, sys, tempfile
from pathlib import Path
tmp_data = Path(tempfile.mkdtemp(prefix="ah_verify_"))
os.environ["AIONSHOME_DATA_DIR"] = str(tmp_data)
sys.path.insert(0, r"D:\AionsHome\aion-chat")
import config, database
real_data = Path(r"D:\AionsHome\aion-chat\data").resolve()
assert Path(config.DATA_DIR).resolve() == tmp_data.resolve() != real_data
assert Path(config.DB_PATH).resolve().parent == tmp_data.resolve()
assert Path(database.DB_PATH).resolve().parent == tmp_data.resolve()
```

**绝对不要碰 `aion-chat/data/`**（真实 chat.db / 记忆 / 聊天记录）。

## 测试

**只跑增量，不要跑全量**（主工作区有并行会话写入，全量会产出无法归因的假失败）：

- 心树：`powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run-tests.ps1 -Name test_hearttree -Quiet`
- 相关回归：`-Name test_independent_autonomy` / `test_autonomy_monitor_opt_out` / `test_rooms` / `test_recent_thoughts` / `test_activity_logs_layout`
- 前端 JS：`node --test aion-chat/test_family_event_client.js`
- 既有失败用 baseline 对比判定归属

---

## 复核重点（**这是我自陈的疑点，不是结论**，请独立判断后再决定是否登记 issue）

按我心里最没底的顺序：

1. **隔离是否真的守住了**
   - HTTP 接口的 owner 写死 `user`，岚 / Lumi 的心树只能由服务端内部写 —— 有没有别的路径能让知读到她们的内容？
   - `build_prompt` 拼上下文时，所有查询有没有都带 `owner_id` 条件？漏一条就是串味。
   - 自主行动那条路（`autonomy._run_seeky_interaction` → `hearttree_visit`）有没有把内容漏进事件 / 日志 / 广播？

2. **「另存」是不是真的不覆盖**
   - `write_room_note` 走 `rooms.create_room_note`（新建），有没有哪条路径会走到 `update_room_note`？
   - `referenced_note_id` 只是关联引用，不该动原文 —— 确认一下。

3. **`update_config` 的局部合并**
   - 只改 persona 时，model / effort / context_limit 是否原样保留？
   - `hearttree_configs` 的 `effort` / `prompt_updated_at` 是后加的列，**老库没有这两列时**会不会炸（迁移路径）。

4. **AI 自改提示词的冷却**
   - `_maybe_update_own_prompt` 用的是 `prompt_updated_at`（不是 `updated_at`）—— 用错的话**第一次**自改会被挡掉。
   - 3 天冷却是否真的拦得住反复改写。

5. **自主行动的健壮性**
   - `hearttree_visit` 抛异常时，`_run_seeky_interaction` 有没有把整次自主唤醒搞崩？异常路径有没有吞掉重要信息。
   - 20 轮上限、`[心树结束]` 标记的解析是否可靠。

6. **前端**
   - 轮询（12s）会不会覆盖**正在输入**的内容或**正在流式输出**的消息？
   - 出口面板点「取消」会不会误存？（`submit` 事件 + `event.submitter` 的分支）
   - `include_history=false` 是不是真的不带旧对话（用户说"开新话题时上次完整对话不应影响本轮"）。
   - `extract` 弹窗里密文字段为空时的分支。

7. **SQL**
   - 每条 `UPDATE` / `DELETE` 有没有 `owner_id` 限定？有没有漏 `AND owner_id=?` 导致跨 owner 改写。

8. **心树内容会不会漏进主记忆库** —— `hearttree_messages` / `hearttree_threads` 之外，有没有把内容写进 `memories` / `chatroom_memories` / `recent_thoughts`（`recent_thoughts` 是 AI 侧的正式出口，**允许**；`memories` 不允许）。

---

## 设计决策（**这些不是 bug**，别当成问题报）

- 心树内容**不进** `memories` / `chatroom_memories`，只在自己的三张表里
- **只有知有心树页面**；岚 / Lumi 没有页面，她们的树只有服务端能写、知看不到内容（这是设计意图）
- 「你留下的、还没结束的事」清单**排除当前这棵树**（当前树的摘要在下面的摘要卡里显示，重复列就是 bug，已修）
- 「继续上次话题」= 回到**最近一棵别的树**（按最后一条消息时间排，**不要求那棵树写过摘要**）
- 「先搁着」= 当前树保持开着，本次不带它的摘要和历史
- AI 侧收尾可以**同时选多个出口**（`takeaway` 支持数组）
- 岚 / Lumi 自己改心树提示词有 **3 天冷却**
- AGY CLI 在服务进程内**全局串行**（`antigravity_cli.py` 的 `_requests = asyncio.Semaphore(1)`），
  所以心树回复和聊天室不会并发；但心树访问期间**会占通道**，聊天室可能变慢——这是已知取舍
- 心树的默认模型是 `AGY · Claude Opus 5.5`，effort `medium`

## 离线验不了的（请单列出来，别硬下结论）

- Opus 5.5 在心树里的实际回应质量、文风是否让人放松
- AGY 通道排队对真实聊天的实际影响有多大
- 自主行动触发心树的真实频率与时机
- 手机端 / 折叠屏上的实际观感

## 输出要求（中文）

1. **确认没问题的点**：怎么验证的（命令 + 结果）
2. **新发现的问题**：【严重程度】【文件:行号】【触发条件】【实际影响】【建议修法】，必须基于实际复现证据
3. **仍有问题 / 修得不对的点**
4. **文档与实际不符的点**（`AGENTS.md` 里心树那几段也算）
5. **尚需真机确认的风险**
6. **收尾自证**：贴出 `git diff -- aion-chat/` 为空（只允许改台账文件），以及
   `python scripts\review_ledger.py --ledger reviews\2026-11-17-hearttree.issues.json check` 的结果
7. 最后一句结论：这批代码能不能收

不要为了凑数量提无依据的意见；没发现真问题就明说，并说明你验证过的关键路径。

---

## 追加授权（review 之后直接修）

台账 seal 之后，**你可以接着把 issue 修掉**，省一轮往返：

- 逐条修，每条补/跑过对应的增量单测（`scripts\run-tests.ps1 -Name test_hearttree -Quiet` 之类）
- 只允许改台账条目的 `status` → `fixed`、`commit`、`fix_note`
- **严禁**改 `title` / `severity` / `file` / `line` / `trigger` / `impact` / `found_by` / `fix_hint`，
  严禁动 `_locked_snapshot` / `locked_digest`
- **严禁自己把 status 推到 `verified`** —— verified 留给独立复核方。
  自己修自己验等于没验（2026-11-15 那轮 6 处「已修」与实际不符就是这么来的）。
- 严禁 `git add -A`，按路径显式提交代码与台账更新。
