# Review brief 模板（AionsHome Agent 间 Review 协作协议）

> 用法：复制下面的模板，把尖括号内容替换掉。派给子代理或另一个 Agent 时**整段照发**。
> 日常给用户直接复制的极简 3 步口令见：[QUICK-PROMPTS.md](QUICK-PROMPTS.md)。
> 背景与规则见 `AGENTS.md` → 「Review 协作协议（2026-11-16 立）」。

---

## 模板

```
你是独立 Code Review 复核者，任务是**复核** AionsHome 仓库（Windows, D:\AionsHome）针对台账
`reviews/<ledger>.issues.json` 里一批 issue 的修复是否**真的修好了**，以及**修复本身有没有引入新 Bug**。
**<只读模式二选一：若允许回写台账→「禁止改任何业务/测试文件（仅允许按规范更新台账），禁止 git commit/add/checkout/reset」；若纯代码只读复核→「严格禁止修改仓库内任何文件，连台账也只读」>**

## 必读前置
1. `D:\AionsHome\AGENTS.md`（工程约定：上下文三通道、数据安全铁律、测试策略、Review 协作协议）。
2. 台账 `reviews/<ledger>.issues.json` —— **只以台账里的 issue 为准**，不要另起编号。
3. 需要时读 `小F笔记/reports/` 下的原始 review 报告与修复说明（路径见台账的 review_source / fix_source）。

## 你的复核范围
- 台账中 ID 属于 <AH-xxxx-xx, ...> 的 issue。
- 文件范围：<文件清单>。
**不归你审**：<其它 issue ID / 其它文件>（其他人审，避免重复下结论）。
**与本次无关**：<例如工作区既有的无关未跟踪项或并行会话在制品，如 `=` / `downloads/` / 其它模块改动>，不要纳入。

## 取码方式（重要，别搞错）
本轮改动属于 **<已提交 / 在工作区未提交 / 混合态（基线已提交 + 局部工作区未提交）>**：
- 已提交 → 用 `git show <hash>:<path>` 取内容，**不要用工作区文件代表提交内容**（主工作区有并行会话在写）。
- 工作区未提交 → 直接读工作区文件 + `git diff -- <文件清单>`。
- 混合态 → 按目标说明区分哪些来自 `git show <hash>:<path>`、哪些来自工作区指定的未提交文件。
基准提交：<hash>。

## 怎么取 issue
1. `python scripts\review_ledger.py --ledger reviews\<ledger>.issues.json todo` —— 看当前要处理哪些。
2. 逐条读代码 → **自己写脚本复现**（放 `%TEMP%`，不要写进仓库），确认原问题现象消失。
3. <仅当允许回写台账时> 复核确认后在台账里把该条 `status` 推到 `verified`、填 `evidence.verification` 与非空的 `evidence.cmd`/`evidence.result`。
4. **不要改 `title` / `severity` / `file` / `line` / `trigger` / `impact` / `found_by` / `fix_hint` 以及 `_locked_snapshot` / `locked_digest`** —— 这些是 Review 方定义并封存的，改了或删掉 `locked_digest` 会被 `review_ledger.py check` 判为「越权修改 / 逃避校验」。

## 重点检查
1. **声称修好的，真的修好了吗** —— 自己复现，不要只读代码就下结论。
2. **修复有没有引入新问题**（重点）：并发、事务边界、状态机的中间态、异常路径、回归。
3. **新测试是否真有效**：把新测试跑在**修复前的代码**上，必须失败（变异测试）；
   恒真的断言（被别的内容顺带满足）不算数；`verified` 原则上应达到 `mutation-tested`（若仅能做到 `reproduced` 需在 `fix_note` 写明原因）。
4. **文档声明是否属实**：修复说明文档里「已修」的每一条，逐一核对；夸大的直接指出。

## 约束
- **绝对不要碰 `aion-chat/data/`**（真实聊天记录 / 记忆 / chat.db）或真实 `D:\obvault`（如涉及日记模块需同时设 `AIONSHOME_LIFE_DIARY_ROOT`）。
- 若需写 `%TEMP%` 复现脚本，必须使用 `.\.venv\Scripts\python.exe` 运行，并在脚本**开头（任何 `aion-chat` 模块导入前）**放入下面这套隔离防线（验证真实 `chat.db` mtime 前后不变）：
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
- **只跑增量测试，不要跑全量**（主工作区有并行会话写入，全量会产出无法归因的假失败）：
  - unittest：`powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run-tests.ps1 -Name <模块名> -Quiet`
  - pytest 模块：`-Suite pytest`；前端 JS：`node --test aion-chat/<test_xxx.js>`
  既有失败用 baseline（<baseline hash>）对比判定归属。
- **不越权改文件**：<按上方模式：严格零修改 / 仅改指定台账并在最后运行 `python scripts\review_ledger.py --ledger reviews\<ledger>.issues.json check [--baseline-ref <hash>]` 自证通过>。

## 输出要求（中文）
1. **确认修好的点**：怎么验证的（命令 + 结果）。
2. **新发现的问题**：【严重程度】【文件:行号】【触发条件】【实际影响】【建议修法】，必须基于实际复现证据。
3. **仍没修好 / 修得不对的点**。
4. **文档与实际不符的点**。
5. **尚需真机确认的风险**（离线验不了的，明确标出来）。
6. **收尾自证**：贴出 `git diff -- <禁止修改的文件或范围>` 为空，及 `review_ledger.py check` 结果（如改过台账）。
7. 最后一句结论：这批 issue 能不能收。

不要为了凑数量提无依据的意见；没发现真问题就明说，并说明你验证过的关键路径。
```

---

## 修复方 → 复核方的交接说明模板

修复方完成后**不写长篇说明文档**，直接给这一段（注意：**严禁 `git add -A`**，按路径显式提交；**代码未提交前 `commit` 留空或写未提交状态，切勿把 `base_commit` 填成修复 `commit`**）：

```
## 交接摘要（<日期>）

**基准 / 范围**：<base hash> → <当前状态：未提交 / 已提交 hash>，动了 <N> 个文件。

**已修（台账 ID → commit）**
- AH-xxxx-xx：<一句话说明怎么修的>
- AH-xxxx-xx：<...>

**明确不改**
- AH-xxxx-xx：<原因>（台账里已标 wontfix / needs-human）

**需要真机确认**
- AH-xxxx-xx：<怎么验>（台账里 status 仍是 open / fixed，evidence.verification=static-only）

**新引入的问题**（如果有，自己登记成新 issue）
- AH-xxxx-yy：<...>

**新增/改动的测试**
- <模块名>：<新增了哪条断言，锁住了哪个行为>
```

台账里 `status` 已推到 `fixed` 的 issue，复核方直接对着跑，不用重读上一轮原始报告。

---

## 常用命令

```powershell
# 看台账
python scripts\review_ledger.py --ledger reviews\<ledger>.issues.json list
python scripts\review_ledger.py --ledger reviews\<ledger>.issues.json todo
python scripts\review_ledger.py --ledger reviews\<ledger>.issues.json stats

# Review 方交付台账前：锁定全部 issue 的描述字段摘要（不要交给修复方执行）
python scripts\review_ledger.py --ledger reviews\<ledger>.issues.json seal

# 复核方收尾 / CI 校验（推荐带 --baseline-ref <封存提交hash> 防同文件快照篡改）
python scripts\review_ledger.py --ledger reviews\<ledger>.issues.json check --baseline-ref <hash>
```
