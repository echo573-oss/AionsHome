# Review brief 模板（AionsHome Agent 间 Review 协作协议）

> 用法：复制下面的模板，把尖括号内容替换掉。派给子代理或另一个 Agent 时**整段照发**。
> 背景与规则见 `AGENTS.md` → 「Review 协作协议（2026-11-16 立）」。

---

## 模板

```
你是独立 Code Review 复核者，任务是**复核** AionsHome 仓库（Windows, D:\AionsHome）针对台账
`reviews/<ledger>.issues.json` 里一批 issue 的修复是否**真的修好了**，以及**修复本身有没有引入新 Bug**。
**只读复核：禁止修改任何文件、禁止 git commit / add / checkout / reset。**

## 必读前置
1. `D:\AionsHome\AGENTS.md`（工程约定：上下文三通道、数据安全铁律、测试策略、Review 协作协议）。
2. 台账 `reviews/<ledger>.issues.json` —— **只以台账里的 issue 为准**，不要另起编号。
3. 需要时读 `小F笔记/reports/` 下的原始 review 报告与修复说明（路径见台账的 review_source / fix_source）。

## 你的复核范围
- 台账中 ID 属于 <AH-xxxx-xx, ...> 的 issue。
- 文件范围：<文件清单>。
**不归你审**：<其它 issue ID / 其它文件>（其他人审，避免重复下结论）。
**与本次无关**：工作区未跟踪的 `=` 和 `downloads/` 是本次修改前就存在的，不要纳入。

## 取码方式（重要，别搞错）
本轮改动是 **<已提交 / 在工作区未提交>**：
- 已提交 → 用 `git show <hash>:<path>` 取内容，**不要用工作区文件代表提交内容**（主工作区有并行会话在写）。
- 工作区未提交 → 直接读工作区文件 + `git diff`。
基准提交：<hash>。

## 怎么取 issue
1. `python scripts\review_ledger.py --ledger reviews/<ledger>.issues.json todo` —— 看当前要处理哪些。
2. 逐条读代码 → **自己写脚本复现**（放 %TEMP%，不要写进仓库），确认原问题现象消失。
3. 修好后在台账里把该条 `status` 推到 `verified`、填 `evidence.verification` 与 `evidence.cmd/result`。
4. **不要改 `severity` / `trigger` / `impact` / `found_by` / `title`** —— 这些是 Review 方定义的，
   改了会被 `review_ledger.py check` 判为「越权修改」并报出来。
   （台账由 Review 方在交付前 `seal` 过，摘要已锁；越权改动会被点名。）

## 重点检查
1. **声称修好的，真的修好了吗** —— 自己复现，不要只读代码就下结论。
2. **修复有没有引入新问题**（重点）：并发、事务边界、状态机的中间态、异常路径、回归。
3. **新测试是否真有效**：把新测试跑在**修复前的代码**上，必须失败（变异测试）；
   恒真的断言（被别的内容顺带满足）不算数。
4. **文档声明是否属实**：修复说明文档里「已修」的每一条，逐一核对；夸大的直接指出。

## 约束
- **绝对不要碰 `aion-chat/data/`**（真实聊天记录 / 记忆 / chat.db）。
- 你的脚本必须在开头设 `AIONSHOME_DATA_DIR` 指向临时目录（**在 import config 之前**），
  并**断言隔离生效后再继续**。补丁要打在 `database.DB_PATH` 或用 `AIONSHOME_DATA_DIR`，
  不要打在业务模块上（打错会写进真实库）。
- **只跑增量测试，不要跑全量**（主工作区有并行会话写入，全量会产出无法归因的假失败）：
  `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run-tests.ps1 -Name <模块名> -Quiet`
  既有失败用 baseline（<baseline hash>）对比判定归属。
- 不要改任何文件（台账除外）。

## 输出要求（中文）
1. **确认修好的点**：怎么验证的（命令 + 结果）。
2. **新发现的问题**：【严重程度】【文件:行号】【触发条件】【实际影响】【建议修法】，必须基于实际复现证据。
3. **仍没修好 / 修得不对的点**。
4. **文档与实际不符的点**。
5. **尚需真机确认的风险**（离线验不了的，明确标出来）。
6. 最后一句结论：这批 issue 能不能收。

不要为了凑数量提无依据的意见；没发现真问题就明说，并说明你验证过的关键路径。
```

---

## 修复方 → 复核方的交接说明模板

修复方完成后**不写长篇说明文档**，直接给这一段：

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
python scripts\review_ledger.py --ledger reviews\2026-11-15-review.issues.json list
python scripts\review_ledger.py --ledger reviews\2026-11-15-review.issues.json todo
python scripts\review_ledger.py --ledger reviews\2026-11-15-review.issues.json stats

# 修复方收尾：锁定描述字段摘要（之后 check 能发现越权修改）
python scripts\review_ledger.py --ledger reviews\2026-11-15-review.issues.json seal

# 复核方收尾：校验
python scripts\review_ledger.py --ledger reviews\2026-11-15-review.issues.json check
```
