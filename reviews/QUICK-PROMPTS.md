# Agent 互相 Review 快捷口令卡

> 给用户直接复制用的“三句话闭环口令”。
> 详细协议见 [AGENTS.md](../AGENTS.md)（「Review 协作协议」章节）与 [BRIEF-TEMPLATE.md](BRIEF-TEMPLATE.md)。

---

## 0. 日常小改动（1~3 个文件，不建台账）

直接发给 **Review 方（MiniMax）**：

```text
请只读检查 D:\AionsHome 提交 <commit_hash> 的代码改动（用 git show <commit_hash>:<path> 取码，不要改动任何文件）。
重点看有没有逻辑 Bug、回归问题、以及数据隔离（禁碰 aion-chat/data/）。
没问题就一句话说通过；有问题按【严重程度】【文件:行号】【触发条件】【实际影响】【建议修法】列出。
```

---

## 1. 大改动三步走（带台账，复制这 3 段即可）

### 第 1 步：开发方提交后，发给 MiniMax（初审 + 建台账）

```text
请对 D:\AionsHome 的提交 <base_hash>..<dev_hash> 做只读 Code Review（遵守 D:\AionsHome\AGENTS.md 的 Review 协作协议与 D:\AionsHome\reviews\BRIEF-TEMPLATE.md）。
要求：
1. 用 git show <dev_hash>:<path> 取代码，禁止修改业务代码，禁止碰 aion-chat/data/，写脚本放 %TEMP% 并用 AIONSHOME_DATA_DIR 隔离验证。
2. 把发现的问题登记到新台账 reviews/<YYYY-MM-DD>-<scope>.issues.json（遵循 AH-YYYYMMDD-NN 编号），自己写好 evidence 与 fix_hint。
3. 交付前执行 python scripts\review_ledger.py --ledger reviews/<YYYY-MM-DD>-<scope>.issues.json seal 锁定全部条目，并单独 commit 台账（严禁 git add -A）。
4. 最后用大白话告诉我：共几条高/中/低危、有哪些 needs-human 需要我拍板，并给我封存提交号 <seal_hash>。
```

---

### 第 2 步：MiniMax 建好台账后，发给开发方（按台账修完）

```text
请处理台账 reviews/<ledger>.issues.json（先跑 python scripts\review_ledger.py --ledger reviews/<ledger>.issues.json todo 查看待修项）。
要求：
1. 我已拍板：<如果有 needs-human 在这里写一句决定；没有就删掉这行>。
2. 修完所有 open 条目并补齐/跑过对应的增量单测（scripts\run-tests.ps1 -Name <模块> -Quiet，不要跑全量）。
3. 只改台账的 status='fixed'、commit、fix_note，严禁修改问题描述字段与 _locked_snapshot / locked_digest，也不要调用 seal。
4. 按路径显式 git add 提交本次修复代码和台账更新（严禁 git add -A），把新的提交号 <fix_hash> 和大白话摘要发我。
```

---

### 第 3 步：开发方修完提交后，发回给 MiniMax（复核收口）

```text
请基于台账 reviews/<ledger>.issues.json 复核提交 <fix_hash> 的修复结果（遵守 D:\AionsHome\AGENTS.md 与 D:\AionsHome\reviews\BRIEF-TEMPLATE.md）。
要求：
1. 用 git show <fix_hash>:<path> 取码复核每一条 status='fixed' 的条目，自己独立复现确认已修好、没引入新 Bug，禁止改业务代码、禁止碰 aion-chat/data/。
2. 确认无误的推到 verified 并填写非空的 evidence.cmd / evidence.result（尽量达到 mutation-tested）；若发现没修好或新问题，保持/改回 open 或新开 AH-YYYYMMDD-NN 条目并 seal。
3. 最后运行 python scripts\review_ledger.py --ledger reviews/<ledger>.issues.json check --baseline-ref <seal_hash> 自证通过，只提交台账更新并告诉我最终能不能收工。
```

---

## 心树 hearttree 专项（台账与 brief 已备好，Codex 直接开工）

> 背景：小鲸鱼宠物页整体改写成「心树」（每人独立上下文 + 摘要路标 + 四个出口 + AI 自主行动接入）。
> 台账 `reviews/2026-11-17-hearttree.issues.json` **已建好、issues 为空 —— 这是故意的，不是坏了**
> （登记 issue 的人是 Review 方，也就是 Codex；预填等于自己给自己打分）。
> 所以 `todo` 在空台账上不输出任何东西，属正常现象。
> 派活内容全在 `reviews/HEART-TREE-BRIEF.md`（含复核重点、设计决策、取码与隔离纪律、小问题分诊规则）。

复制这段发给 **Codex**：

```text
请复核 D:\AionsHome 的「心树 hearttree」功能。

必读：
1. D:\AionsHome\reviews\HEART-TREE-BRIEF.md —— 范围、取码方式、隔离防线、复核重点、设计决策（哪些不是 bug）、小问题怎么分诊。
2. D:\AionsHome\AGENTS.md 的「Review 协作协议」章节。
3. 台账 D:\AionsHome\reviews\2026-11-17-hearttree.issues.json（issues 目前为空，由你登记）。

**先搞清楚一件事**：台账是空的，这是**预期的**，不是台账坏了，也不是"没活可干"。
issue 由你这个 Review 方自己发现并登记，编号 AH-20261117-01、-02… 往下续。
正确顺序是：读代码找问题 → 逐条登记（写清 trigger / impact / fix_hint / evidence）→ 全部 seal → 然后才允许开始改代码。
不要跳过登记直接改代码；review_ledger.py todo 在空台账上不输出内容，属正常。

要求：
1. 你是 Review 方：把发现的问题登记进上面那个台账，
   自己写脚本复现（脚本放 %TEMP%，开头必须先设 AIONSHOME_DATA_DIR 并做 config.DATA_DIR / config.DB_PATH / database.DB_PATH 三重断言），
   禁止碰 aion-chat/data/，禁止修改任何业务代码与测试文件。
2. 取码用 git show 2597cfd:<path>（本轮全部已提交；主工作区有并行会话在写，别拿工作区文件当提交内容）。
3. 只跑增量测试（scripts\run-tests.ps1 -Name test_hearttree -Quiet 等），不要跑全量。
4. 交付前 seal 全部条目：python scripts\review_ledger.py --ledger reviews\2026-11-17-hearttree.issues.json seal
5. 单独 commit 台账（严禁 git add -A）。
6. 最后用大白话告诉我：共几条高/中/低危、哪些需要我拍板、封存提交号是多少、这批代码能不能收。
```

---

### 心树专项 · 追加一轮（审完直接改，省一轮往返）

> 前提：Codex 已经按上面那段做完 review、**台账已 seal、issue 已登记**。
> 这一轮让他**接着把 issue 修掉**，修完只把 `status` 推到 `fixed`。

复制这段发给 **Codex**：

```text
请按台账 reviews\2026-11-17-hearttree.issues.json 把已登记的 issue 全部修掉。

要求：
1. 先跑 python scripts\review_ledger.py --ledger reviews\2026-11-17-hearttree.issues.json list 看待修项
   （用 list 不用 todo：todo 在空台账上不输出内容，容易误判成"没有待修项"）。
2. 逐条修，每条都要补/跑过对应的增量单测（scripts\run-tests.ps1 -Name test_hearttree -Quiet 之类，不要跑全量）。
3. 只允许改台账条目的 status='fixed'、commit、fix_note。
   **严禁**修改 title / severity / file / line / trigger / impact / found_by / fix_hint，
   **严禁**动 _locked_snapshot / locked_digest，**严禁**自己把 status 推到 verified
   （verified 留给独立复核方——自己修自己验等于没验）。
4. 严禁 git add -A，按路径显式提交代码与台账更新。
5. 修完用大白话告诉我：修了哪几条（issue ID → commit）、哪些没修及原因、以及有没有新发现的问题。
```

---

## 收工提醒（用户侧）
- 复核通过后，如运行中的服务需要吃进新代码，双击根目录 `重启小家与QQ.bat` 即可生效。
