# 空台首题与挑战分流证据

对应 [CLI Issue 45](https://github.com/Goldbach-Proofs/goldbach-proofs-cli/issues/45)。以下步骤只整理资料，不能代领、试发或据此宣布平台已批准首发。

## 先做无写入的检查

```bash
python scripts/desk_api.py routing --desk eh-moment-frontier --out routing.json
```

替换为真实研究台。使用配置好的站点和列表读取权限。脚本分页读取当前可见的全状态详情，记录 `visible_task_sha256`、覆盖范围、任务标志和动态目标 ID。`EMPTY_DESK` 表示可见题数为零，`NO_VISIBLE_CHALLENGE` 表示未见挑战标志为真的题，`INCOMPLETE` 表示本次资料不足。`VISIBLE_CHALLENGES` 也只说明当前题面带有标志。

每种情况都保留 `claim_checked=false` 和 `track_b_routing=UNKNOWN`。`ready_only` 只过滤依赖是否就绪。客户端过滤、旧接口结果和其他站点测试不能单独证明本台服务端的推荐与领取行为。

## 要求记录的字段

`mols_release_gate.py template` 在目标题的 `gates.track_b_routing.routing` 内生成下列字段。检查结论必须和当前研究台、动态类型、版本、题号、请求摘要、复核人、UTC 时间及附件绑定。

| 字段 | 要回答的问题 |
|---|---|
| `desk`、`cohort`、`contract_revision` | 是否为当前台、`dynamic` 类型及可核实的部署版本 |
| `dynamic_creation_supported` | 新建动态目标能否保存并回读批准的挑战标志 |
| `ordinary_recommendation_excluded` | 普通候选是否排除这道题 |
| `ordinary_claim_excluded` | 普通自动领取和候选名单领取是否排除它 |
| `research_opt_in` | 明确选择挑战题时是否可见并允许相应操作 |

没有正控时可完成本地草稿、文本、评分、锁版 Lean 和独立复核。向维护方申请同版本同台可核验的隔离回放、分流凭证或正式的首发程序。当前客户端没有自动认可跨台测试的例外。任何必需项仍缺证据时，报告 `HOLD`，不要用普通题代替挑战题上线。

## 跨台去重的历史边界

`desk_api.py tasks --status all` 的覆盖声明限定在该身份当前可见的版本。记录来源、时间、状态、可见性、预期和实际条数、分页结果与失败请求。若方案要求覆盖封存记录或替换前版本，需要有相应版本快照或维护方确认的覆盖标准。查不到的部分要写明，不能填作已完成。待证据补齐后，重新核对当前批次和审核绑定。
