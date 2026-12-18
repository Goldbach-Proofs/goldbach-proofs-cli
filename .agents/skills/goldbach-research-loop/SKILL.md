---
name: goldbach-research-loop
description: Goldbach 社区科研闭环（拆题、发布、巡检与回接）。从母题剩余义务发现缺口、复用全站 71,000+ 跨猜想已验证模块、双轨拆题并按社区实代结果推进下一步。
---

# Goldbach 社区科研闭环

**核心原则**：先用[研究尺子](references/research-ruler.md)写清卡点、最小检验与会改变的决定，再按[整波规划](references/decomposition-deliverables.md#社区开工与整波规划)画清子题—路线母题—总母题关系并复核后制卡。`statement`、`module`、`file` 发布即冻结，错题须发新题并关旧题。

**优先复用全站重型工具（跨猜想互通）**：拆题、评难度与攻关前，先检索全站 `https://www.goldbach.tech/verified-imports.json`（71,000+ 已验证 Lean 4 模块，各猜想成果可跨台直接 `import`）、`lean/ResearchSupport/`、`lean/Conjectures/` 及外部形式化仓库（已覆盖 GRH/ERH、Bombieri–Vinogradov、Selberg–Delange、ABC/Vojta/Beal/Merel、MRT、Linnik/圆法等）。不要仅按纯 Mathlib 边界误判“缺工具/不可做”，优先组合复用已有强结论直击高价值核心缺口。

## 按任务类型直达参考（无需通读全部文件）

| 任务 | 必读参考 |
|---|---|
| **母题诊断、整波规划与双轨拆题** | [研究尺子](references/research-ruler.md) ＋ [拆题产出规范](references/decomposition-deliverables.md) ＋ [题面与文本规则](references/statement-and-text-rules.md) |
| **难度审查、四源查重、试算、Lean 批检与评分** | [拆题与复核指南](references/difficulty-and-review-guide.md) ＋ [评分说明](references/task-scoring-rubric.md) ＋ [本机 Lean 配置](references/lean-local-setup.md) |
| **授权建路线、预演、分批发布与回读** | [接口契约](references/desk-api-contract.md) ＋ [正式站补充](references/local-desk-notes.md) ＋ [令牌与保密](references/auth-and-secrets.md)（新台加读 [动态研究台](references/dynamic-desks.md)，续查用 [离线续查清单](references/approved-queue.md)） |
| **只读回接社区/外部成果或历史走查** | [只读回接](references/community-reintegration.md) ＋ [交卷核验](references/difficulty-and-review-guide.md#46-用户交卷后的独立核验) ＋ [按结果重算](references/research-ruler.md#有一份回流就重算) |
| **定时巡检、多席团队与宿主适配** | [定时巡检](references/desk-watch-and-loop.md) ＋ [执行与协调](references/execution-and-coordination.md)（按需读 [Gemini](references/gemini-execution.md) / [DOT](references/dot-execution.md) / [MOLS](references/mols-execution.md)） |

- **只读回接硬红线**：严禁派题、发题、建台、写站或改平台状态/积分/署名；暂停指令优先。
- **切片入口**：只查覆盖→第 7 步；只评分→第 8a 步；只发布→第 10 步；只回读→第 13 步（均不豁免前置门禁）。

## 九条硬规矩（细则以对应参考为唯一权威）

1. **先纸审后 stub**：整波纸审与反例筛查后再跑锁版 Lean `sorry` stub 核类型与 ≤ 8,000 字节；完整形式化留给社区。
2. **本批授权**：建/覆路线、发布、PATCH、关闭均需覆盖本批的明确授权。
3. **令牌与写探测**：`GOLDBACH_TOKEN` 仅加载到目标进程、用后即清不落盘不打印；设 `GOLDBACH_PROBE_TASK` 时写命令/预演会真实 PATCH 自有探测题（见 [令牌与保密](references/auth-and-secrets.md)）。
4. **双轨与 99+1 门禁**：Track A 零死题；Track B 须经实质化简并单列 `research_open`；存量开放目标优先垂直拆解并过[分支推进三问](references/decomposition-deliverables.md#分支推进门禁三问防-991)。
5. **两次复用检查**：派工前比最强适用基线（含全站跨猜想已验证模块），发布前过全状态四源语义查重（见 [复核指南 §3.2](references/difficulty-and-review-guide.md#32-逐题语义查重与复用)）。
6. **全局复盘与外部发现**：将正确性与续投价值分开判断，零增量同机制停枝但不宣称母题耗尽；持续查新论文/勘误与外部证明仓库。
7. **公开可开工**：非作者仅凭双语卡与公开固定来源链接即可开工；私有稿只留本机。
8. **发布前签核与分流验收**：全套必需门 PASS 方可提交，B 类文档分类与平台分流分别验收。
9. **自主选题与回接分离**：不自动派题、不代领；发布、核验、平台裁决与主攻实代分开留证。

## 环境配置（每命令块重设；先跑 `python scripts/preflight.py`）

`GOLDBACH_BASE`（`https://www.goldbach.tech` / `https://staging.goldbach.tech`）｜`GOLDBACH_TOKEN`（写操作与 `whoami`）｜`GOLDBACH_PROBE_TASK`（自有探测题号）｜`GOLDBACH_LEAN_REPO`（已构 Mathlib 的锁版 Lean 工程）｜`GOLDBACH_LEAN`（默认 `lean`）。缺项见 [首次运行清单](references/first-run-setup.md)。

## 四阶段 17 步操作索引

- **① 回收与发现**：1. 用 `desk_api.py routes/catalogue/search` 回收台面成果与避让范围，先复用全站已验证模块 → 2. 纸面盲探、小规模反测、垂直拆解与非作者两刀否决门 → 3. OpenAlex→Crossref 解析固定来源 URL。
- **② 制卡与独审**：4. 写 A 证明路线 / B 目标卡 → 5. 全量试算扫反例 → 6. 锁版 `lean_elab.py --batch`（每题恰 1 条 `sorry` 警告，UTF-8 ≤ 8,000 B，留 `LEAN_STUB_OK` 日志） → 7. `desk_api.py tasks --status all` + `collision_check.py` 四源语义查重 → 8. 双语文本 `check_texts.py` 0 硬问题；**8a.** `score_tasks.py` 起评分 → 9. 交付审阅页。
- **③ 授权发布与回读**：10. `desk_api.py route` 建/更路线 → 11. 离线 `preview` + 填 [续查清单](references/approved-queue.md) + `desk_api.py post` 预演 → 12. 按依赖序 `post --commit` 至 `verdict=accepted` → 13. `publish_tasks.py read --expect` 逐字段回读至 0 差异并登记巡检 → 14. 冻结题面纠错走新题号 + `close` 旧题。
- **④ 巡检与实代回接**：15. 社区自主选题，按 [定时巡检](references/desk-watch-and-loop.md) 三线并行 → 16. 交卷后独立核验 → 17. 按 [只读回接](references/community-reintegration.md) 实代并回全局复盘决定下一题。

## 常见异常速查

| 现象 | 处理 |
|---|---|
| `429` / `503` | GET 尊重 `Retry-After`；写操作不自动重发，先核原作业/回执，确需另发至少隔 5 分钟 |
| 权限或 PATCH 探测失败 | 退回只读，核站点/目标/权限，严禁换用他人题目或凭据 |
| Lean 批检失败或超 8,000 B | 修至退出 0 且 ≤ 8,000 UTF-8 字节，或撤题 |
| `job` 被拒 / 查到撞车 | 读 `result.diagnostic` 修正并重跑前置门；撞车直接复用已有题不改名重发 |
| 发布后题面有错 | 走第 14 步：发新题号更正版 + `desk_api.py close` 关闭旧题 |

## 参考文件索引

- **核心闭环**：[研究尺子](references/research-ruler.md)｜[执行与协调](references/execution-and-coordination.md)｜[拆题产出规范](references/decomposition-deliverables.md)｜[拆题与复核指南](references/difficulty-and-review-guide.md)｜[题面与文本规则](references/statement-and-text-rules.md)｜[评分说明](references/task-scoring-rubric.md)｜[定时巡检](references/desk-watch-and-loop.md)｜[只读回接](references/community-reintegration.md)
- **接口与环境**：[接口契约](references/desk-api-contract.md)｜[动态研究台](references/dynamic-desks.md)｜[离线续查清单](references/approved-queue.md)｜[本机 Lean 配置](references/lean-local-setup.md)｜[令牌与保密](references/auth-and-secrets.md)｜[首次运行清单](references/first-run-setup.md)｜[正式站补充](references/local-desk-notes.md)
- **按需宿主适配与样板**：[DOT](references/dot-execution.md)｜[Gemini](references/gemini-execution.md)｜[MOLS](references/mols-execution.md)｜[双轨样板](references/exemplars/two-track-wave-exemplar.md)｜[50 题评分样例](references/exemplars/goldbach_algebraic_rings_50_tasks_scoring_example.md)｜[五流示例](examples/sample-batch.json)
