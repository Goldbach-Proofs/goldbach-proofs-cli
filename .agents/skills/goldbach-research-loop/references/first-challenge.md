# 动态台首批挑战题与同台回读

适用于 [#82](https://github.com/Goldbach-Proofs/goldbach-proofs-cli/issues/82) 和 [#45](https://github.com/Goldbach-Proofs/goldbach-proofs-cli/issues/45) 的分流问题。研究台须为公开动态台。整个取证过程只发 GET。不要发测试题、代领、调整旧题补证或用其他客户端绕过门禁。

## 先分清四种结果

- v2.16 起，默认列表混合展示普通题与挑战题。挑战题有 `challenge_only=true`。显式 `exclude_challenges=1` 才查询普通题。旧版 `include_challenges` 和 `ready_only` 均不能证明隔离。
- 自动领取和候选名单领取应排除挑战题。按 ID 主动选择仍受资格和题目状态约束。列表回读只能确认可见性，领取规则需要单独核实部署契约。
- 公开看板的 `state=target` 按 `role=target` 筛选。只改挑战标志不会改变角色。新 Track B 目标须显式满足两个字段。
- `desk_api.py routing --desk collatz` 只记录同台全状态列表，输出仍是 `claim_checked=false`、`track_b_routing=UNKNOWN`。不要把它改写为审批文件。

## 1. 由取证人生成观察文件

在 Skill 根目录执行。先核对 `GOLDBACH_BASE`、列表读取权限和批准的单台请求文件。以下示例中的台名、版本、身份和证据须换成本次实际值。

请维护者或核实部署的人员提供 `contract.json`。核实目标站点正在运行的 goldbach-web 完整提交号，并提供可复查的部署记录引用。按该版本检查动态创建、元数据投影、默认混合展示、普通筛选、自动领取、候选名单和指定 ID 逻辑。缺证据时保持 HOLD。不要把仓库最新提交、目录版本或 `policy_version` 当作部署证明。

```json
{
  "base": "https://www.goldbach.tech",
  "desk": "collatz",
  "cohort": "dynamic",
  "contract_revision": "<40 lowercase hex digits>",
  "policy_version": "<live policy version>",
  "attested_by": "<who verified the deployment>",
  "checked_at": "<UTC timestamp>",
  "deployment_ref": "<reviewable deployment receipt or URL>",
  "capabilities": {
    "dynamic_creation": true, "mixed_discovery": true, "exclude_challenges": true,
    "auto_excluded": true, "shortlist_excluded": true, "explicit_id": true
  }
}
```

首发时可在契约中加入同站、同版的对照台。只有核实同一部署也覆盖该动态台，才填写 `"control": {"desk": "other", "id": "L-other-target", "revision": "<same full commit>"}`。脚本核对两台的公开动态身份、对照题详情与两种列表、看板。跨台观察无法替代部署证明。不得填入凭据或私有回执正文。

```bash
python scripts/desk_api.py routing --desk collatz --first batch.json --collector YOUR_NAME --contract contract.json --out observation.json
```

脚本要求 `GET /health` 返回 `status=ok`，且 `site_revision` 与 `contract_revision` 完全相同。目录的 `catalogue_revision` 无法标识服务端代码。脚本还会核对 `GET /api/v1/policy` 的版本和已公开的分流能力（如有），以完整分页区分空台 `EMPTY_DESK` 与已有普通题的 `NO_VISIBLE_CHALLENGE`。读不全、标志缺失、已有挑战或台名不符时停止。契约与分流观察的有效期最长 24 小时。若已有公开开放的动态目标，改用第 3 步的 `--verify` 读取已有目标的原始请求，使用回读文件作为新批次的分流证据。

## 2. 独立审核后绑定批次

取证人交付观察文件、部署凭证和本次批次。复核人实际检查后单独写 `approval.json`，不得替人签认、倒签或复用其他批次的决定。复核人须不同于取证人及目标作者。脚本检查文件摘要、身份字段和时间顺序，无法认证签名人身份或证明外部部署凭证真实。

```json
{
  "reviewer": "<reviewer>",
  "checked_at": "<UTC after collection>",
  "status": "UNKNOWN",
  "judgment": "<reviewer's reasons>",
  "observation_sha256": "<digest printed by routing>",
  "request_sha256": "<current batch digest>"
}
```

只有审核通过时才由复核人将 `status` 定为 `PASS`。请求摘要用普通 `template` 的 `gates.preview.request_sha256`。使用规范化 JSON 摘要，观察文件中的请求摘要只代表当时采集的批次。后续批次可复用新鲜的同台回读，须另签本批摘要。

```bash
python scripts/mols_release_gate.py template batch.json --routing observation.json --approval approval.json --out review.json
```

两份本机附件会以路径及文件哈希绑定到各目标题。继续完成其余审核，设置 `GOLDBACH_RELEASE_REVIEW` 并按 [发布流程](../SKILL.md) 分别申请预演、正式发布授权。预演必须精确回显每道题的 ID、冻结声明摘要、角色、挑战标志和其余请求字段。排队回执不能代替预演或正式验收。

已有挑战题的台若沿用 v3.4 人工审核，须提供四项检查、同台完整部署版本及 24 小时内同台全量观察，列出开放的动态挑战目标。独立复核报告须写明目标台和两份附件的完整 SHA-256。正式请求发出前也会复查部署。材料不足时使用 `--first` 或 `--verify` 重新取证。

历史归档只能用原审核时刻离线回放。Python 诊断函数 `issues(..., now=原审核时刻, historical=True)` 可以复现旧版判断。命令行检查与两个发布客户端始终执行当前规则。不要修改旧记录补签。

## 3. 正式发布后立即只读复核

确认原作业完成并通过后对原批次执行。先前的名单、其他批次或只看第一页都不能验收。

```bash
python scripts/desk_api.py routing --desk collatz --verify batch.json --collector YOUR_NAME --contract contract.json --out readback.json
```

逐题核对 v1 详情、完整默认列表、服务端普通题过滤结果及带 `focus` 的公开目标题看板。回读文件保存列表数量、每题身份与状态、列表和看板中的可见性及响应摘要。遇到缓存延迟、断网或缺项时先查原作业与题号，等待后使用新输出路径重试只读核验，不重发。

使用 `--first` 或 `--verify` 证据时，两个客户端在正式发题前都会匿名复查 `/health` 的部署版本。版本不符或站点不可用时先暂停。部署版本改变后重新取证、复核和预演。

两个发布脚本在首批正式请求发出前都会为站点和研究台保存本机待核对标记。仅离线检查和预演不会写标记。下一批 Track B 须等原批次的回读成功保存，普通题不受影响。状态目录为 `$XDG_STATE_HOME/goldbach-research-loop`，未设置时使用 `~/.local/state/goldbach-research-loop`。多人或多机协作须协调同一发布端并交接待核验状态。若正式请求被明确拒绝，先由维护者核对原作业及全部题号，保留拒绝证据并归档对应待核对标记。结果不明时保持 HOLD。

## 跨台去重的历史边界

`desk_api.py tasks --status all` 的覆盖声明限定在该身份当前可见的版本。记录来源、时间、状态、可见性、预期和实际条数、分页结果与失败请求。若方案要求覆盖封存记录或替换前版本，需要有相应版本快照或维护方确认的覆盖标准。查不到的部分要写明，不能填作已完成。待证据补齐后，重新核对当前批次和审核绑定。
