---
type: workflow-doc
title: AionsHome · 给 Gemini 的接棒提示词（复制即用）
date: 2026-11-16
status: active
repo: D:\AionsHome
protocol_commit: 85b14f1
permalink: ai-workflow/reports/aionshome-handoff-gemini
---

# 给 Gemini 的接棒提示词

> **A 和 B 互斥，只给一个。** 取决于你要 Gemini 干什么：
>
> | 你想让 Gemini 干什么 | 用哪个 |
> | --- | --- |
> | **看看我刚写的这套 Review 协议对不对**（只读，不改业务代码） | **场景 A** |
> | **去修台账里还没修的问题**（改业务代码） | **场景 B** |
> | **复核它自己上一轮改的东西**（只读，验"真修好了吗"） | **场景 C** |
>
> 两个都给会让 Gemini 搞不清身份（场景 A 里它是 Review 方、场景 B 里它是修复方，规则相反）。
>
> **2026-11-16 更新**：场景 A 跑完后，对方把 12 条 open 都改了（业务代码 + 台账 + AGENTS.md），
> 等于顺手把场景 B 也干了。这些修复目前停在台账的 `fixed`，**还没人独立复核过** →
> 下一棒应该发**场景 C**，不是场景 B。

---

## 场景 A：让 Gemini 复核我写的这套协议（只读）

```
复核任务（只读，禁止修改任何文件、禁止 git commit/add/checkout/reset）：

仓库 D:\AionsHome，分支 main。本次要复核的内容在提交 85b14f1
（提交信息：docs: 加 Review 协作协议台账与上下文通道两条铁律）。

先读 AGENTS.md 的「Review 协作协议（2026-11-16 立）」和「当前状态（2026-11-09）」两段。

复核范围（就这 4 个文件，其余一律不看）：
- AGENTS.md —— 新增的两段：「CTX_TRANSCRIPT 铁律 + _timeline_sender 取值现状」
  与「Review 协作协议」章节
- reviews/2026-11-15-review.issues.json —— 台账（39 条 issue，已 seal）
- reviews/BRIEF-TEMPLATE.md —— brief 模板
- scripts/review_ledger.py —— 台账工具

取码方式（重要）：改动已提交 → 用 git show 85b14f1:<path> 取内容，
不要用工作区文件代表提交内容（主工作区有并行会话在写）。
注意：aion-chat/ 下面还有别的会话的未提交改动，不在本次范围内。

重点检查：
1. AGENTS.md 那两条上下文规则写得对不对？有没有和现有段落矛盾？
   有没有别的代码路径也踩同样的坑但没被覆盖？
   （背景：CTX_TRANSCRIPT 只能给唯一一条读法说明用；_timeline_sender 三套取值是
   有意保留现状，读取方统一用 == "user" 判断真人，不要建议重构业务代码。）
2. 台账 39 条 issue 的 severity / trigger / fix_hint 判得准不准？
   fix_hint 是否真的可执行？有没有把"已修"写错成"未修"或反之？
3. scripts\review_ledger.py 的 check 能不能被绕过？
   （我刚补过一个洞：原来只比 locked_digest，修复方改字段后顺手把 locked_digest
   也改掉就能溜过去；现在改成以封存快照 _locked_snapshot 为准。
   请自己构造绕过尝试验证这个洞真的堵上了。）
4. reviews\BRIEF-TEMPLATE.md 里派活必须写死的 5 件事齐不齐？
   特别是数据隔离那段——上一轮我自己的脚本就因为补丁打错模块、
   把 1 条测试行写进了真实 chat.db。

约束：
- 绝对不要碰 aion-chat/data/（真实聊天记录 / 记忆 / chat.db）。
- 你的脚本必须在开头设 AIONSHOME_DATA_DIR 指向临时目录（必须在 import config 之前），
  并断言隔离生效后再继续。补丁要打在 database.DB_PATH 或用 AIONSHOME_DATA_DIR，
  不要打在业务模块上。
- 测试只跑增量，不要跑全量：
  powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run-tests.ps1 -Name <模块名> -Quiet
- 收尾自证 git diff 为空。

输出格式：每条给【严重程度】【文件:行号】【触发条件】【实际影响】【建议修法】；
「已确认」与「尚需真机确认」分开列；最后一句结论。
```

---

## 场景 B：让 Gemini 去修台账里的 open issue（改业务代码）

```
仓库 D:\AionsHome，分支 main。台账：reviews\2026-11-15-review.issues.json
（协议在提交 85b14f1；先读 AGENTS.md 的「Review 协作协议（2026-11-16 立）」一段）。

先跑这两条命令看要修什么：
  python scripts\review_ledger.py todo
  python scripts\review_ledger.py stats

你的角色是「修复方」，规则（都在 AGENTS.md 里，写在这里免得你漏）：
- 你只允许改台账里的 status / commit / fix_note 三个字段。
  severity / trigger / impact / title / found_by 是 Review 方定义的，
  改了会被 check 判为「越权修改」并点名报错。
- 每修完一条：status 推到 fixed，填 commit，
  evidence.verification 按实际情况填
  （static-only 只读了代码 / reproduced 独立复现过 / mutation-tested 旧代码上新测试必失败+新代码上必过）。
- 改业务代码时按 AGENTS.md 的规矩：改 static/ 下的 js/css 要 bump 引用处的 ?v=；
  改业务逻辑默认配测试；不要碰 aion-chat/data/。
- 收尾必须跑：python scripts\review_ledger.py check   （退出码必须是 0）

交给我一页短摘要（不要长篇说明文档）：
- 改了哪些 issue（列 ID）→ 对应 commit
- 哪些明确不改及原因
- 哪些必须真机确认
- 新增/改动的测试锁住了哪个行为

注意：台账里标 needs-human 的那一条（AH-1116-02，会话池容量取舍）先别动，
等用户拍板。
```

---

## 场景 C：复核上一轮那批修复（只读，验「真修好了吗」）

```
复核任务（只读，禁止修改任何文件、禁止 git commit/add/checkout/reset）：

仓库 D:\AionsHome，分支 main。台账：reviews\2026-11-15-review.issues.json。

背景：上一轮有 12 条 issue 被修好了（工作区未提交），台账里它们的 status 是 fixed，
commit 字段是空字符串。它们**还没被独立复核过**——fixed 只是修复方的自述。
另：上一轮把 15 条原本 verified 的降级成了 fixed，理由是「修复在工作区未提交」，
这个降级本身是对的，但 commit 被清空了。

取码方式（**这次和之前不同，别用 git show**）：
本轮修复**在工作区未提交** → 直接读工作区文件 + git diff。
协议与台账的基准仍是已提交的 85b14f1（git show 85b14f1:<path>）。

先读 AGENTS.md 的「Review 协作协议（2026-11-16 立）」一段。

复核范围：台账里 status 为 fixed 的全部条目（约 13 条 open 修复 + 15 条降级条目）。
不在范围内：那个并行会话正在改的 MiniMax 主动语音相关内容
（db343a7 / 124a756 两笔提交，以及 ai_providers.py、static/chat.html、
static/chatroom.html 里与主动语音无关的部分）——工作区是混的，别把那边的改动算进来。

逐条要做：
1. 打开台账：python scripts\review_ledger.py todo
2. 对每条 fixed，用 git diff 看它到底改了什么，然后**自己写脚本复现原 bug 场景**，
   确认现象真的消失了 —— 不要只读代码就下结论。
3. 确认无误的，把 status 推到 verified、填 evidence.verification
   （static-only / reproduced / mutation-tested）、补上 commit 字段（工作区未提交就写
   "工作区未提交, base:707714c"）。
4. **不要改** severity / trigger / impact / title / found_by —— 这些已被 seal 锁住，
   改了 review_ledger.py check 会报「越权修改」并点名。
5. 顺手修台账的审计问题：被降级条目的 commit 被清空了，按第 3 条补回去。

收尾必须跑：python scripts\review_ledger.py check   （退出码必须是 0）

输出：每条给【严重程度】【文件:行号】【触发条件】【实际影响】【建议修法】；
已确认与尚需真机确认分开；最后一句结论。
```

---

## 哪个场景更常用

| 情况 | 建议 |
| --- | --- |
| 刚改完协议、想让另一个模型挑毛病 | **A** |
| 协议已经定型、想并行推进修 issue | **B** |
| 对方上一轮已经改完了、现在要验"真修好了吗" | **C**（本轮就是这种情况） |
| 两者都要 | 先 A，A 的结论并进台账后再开 B；B 完了再开 C |

## 一条提醒

两个提示词都写了「取码方式」，**别删**。上一轮两轮 Review 的取码方式正好相反
（第一轮改动已提交、第二轮改动在工作区），取错方式整轮结论作废——这是这轮唯一翻车过的地方。

另外台账和协议会随时间变，提示词里的 `85b14f1` 是**本次**的基准；
之后再提交了新东西，让 Gemini 以 `git log --oneline -1` 为准即可。
