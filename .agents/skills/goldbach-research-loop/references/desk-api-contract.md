# 研究台接口契约

本说明对应[控制面路由](https://github.com/Goldbach-Proofs/goldbach-web/blob/afe8aaec30ada8dc23ec0961d48925d2892398e9/deploy/web/control_plane/router.py)、[任务存储与作业状态](https://github.com/Goldbach-Proofs/goldbach-web/blob/afe8aaec30ada8dc23ec0961d48925d2892398e9/deploy/web/control_plane/store.py)及[公开页面接口](https://github.com/Goldbach-Proofs/goldbach-web/blob/afe8aaec30ada8dc23ec0961d48925d2892398e9/deploy/web/handler_get.py)。对照的源码版本并不证明目标站已部署相同代码。保留真实请求时间、站点、参数和去敏回执。

## 读取

| 目的 | 路径和限制 |
|---|---|
| 公开概览、策略 | `GET /api/v1/overview`、`GET /api/v1/policy`。成功不代表可读列表或可发题。 |
| 研究台、路线 | `GET /api/v1/desks`、`GET /api/v1/desks/{slug}`、`GET /api/v1/routes?desk=erdos`。查询默认可见的路线，另比对实际任务使用的 `route_id`。 |
| 任务列表 | `GET /api/v1/tasks?desk=erdos&status=all&limit=50&offset=0`。须用 Bearer 或 `X-Goldbach-Auth`。旧版 `/api/tasks` 已退役，不能用作验收。 |
| 查询和单题 | 列表附 `q` 搜索，短词可能匹配 ID。`GET /api/v1/tasks/{id}` 回读公开题的完整字段。缺少数据时不要用标题补出 Lean 命题。 |
| 作业和提交 | `GET /api/v1/jobs/{job_id}` 与 `GET /api/v1/submissions/{submission_id}` 是两类编号。需要有权查看的身份才能取得完整结果。 |
| 参与情况 | 主台 `GET /api/catalogue-status?view=compact`，分台加前缀 `/problems/{slug}`。`desk.assignments` 是该时刻的分配记录，空记录无法保证无人工作。 |
| 公开题面 | 主台 `GET /api/task?lemma={id}`，分台同样加对应前缀。可核对就绪、关闭、反驳和展示状态。`desk_api.py auth` 是这个历史命名的详情命令，不用于登录。 |

## 分页和查重

- `desk_api.py tasks --status all --desk erdos --out erdos.json` 在当前进程指定的台上遍历所有可见状态。省略 `--desk` 遍历当前可见台。`--limit` 是每页大小。完整题面每页最多 50，只有显式 `--summary` 才允许每页 200。摘要省略冻结陈述，旧服务可能还缺少挑战标志。验收分流与语义查重都用完整详情。
- 脚本按实际收到的条目数推进 `offset`。标准输出为按 ID 索引的 JSON，对应的标准错误为覆盖报告。核查进程退出码、`complete`、`api_total`、`collected`、`shortfalls` 和筛选条件。指定 `--out` 时只在读取完整后创建新文件。
- `status` 可取 `open`、`proved`、`refuted`、`closed` 或 `all`。状态以该字段为准。`proved` 在简表中可表示 `manifest` 下标集合，不能在不同响应间直接套用。判断反例须读 `refutation` 和实际证明。
- 历史版本、封存或保留数据可能不在当前查询中。不要把可见全量当成全历史。传给 `collision_check.py` 的语料应由完整详情组成。查重还需人工检查同义表达、近邻强弱关系以及可复用成果。

## 分开发送预演与正式请求

1. 以 `score_tasks.py --format batch` 生成含 `desk` 和 `tasks` 的完整对象，逐题检查台名、路线、冻结陈述、模块、文件、依赖、角色、可见性、来源、双语文本和积分。技能发布脚本按每批 1–10 道设计。台名放到请求对象顶层，避免服务端默认选主台。
2. 用 `mols_release_gate.py template` 建立本地审核模板。即使台名不是 MOLS，这个历史命名的检查器同样适用。补齐与该批次匹配的证据，分别审核预演和提交。`preview` 和 `commit` 两个检查器动作只在本机检查记录。
3. 获准后只向目标站点发送一次 `POST /api/v1/tasks?dry_run=1`。期望收到 `dry_run=true`、`validated` 和与请求相符的预览题目，先核对归一化结果。`desk_api.py post batch.json` 是网络预演，不能当成本地命令试跑。
4. 核验预演回执并获得发布授权后，才发送不带 `dry_run` 的 `POST /api/v1/tasks`。`status=checking` 和 `job_id` 只表示排队。用 `desk_api.py job job_example --wait` 查询原作业，替换实际 ID。只有 `state=completed` 且 `result.verdict=accepted` 表示异步核验通过。`rejected`、`failed` 或 `cancelled` 时读诊断，不要重复发题。
5. 用 `publish_tasks.py read L-erdos-example --expect batch.json` 按每个真实题号回读。收到确认后读不到、服务超时或 HTTP 状态与 JSON 不一致时，先核原作业与已有题目，保留所有回执。

## 变更已有对象

- `POST /api/v1/routes` 可创建路线，覆盖已有路线需要相应权限。先检查 `desk`、`id`、`feeds` 和反向依赖。
- `PATCH /api/v1/tasks/{id}` 只用于有权改动的元数据。`statement`、`module`、`file` 是冻结目标。需要修正时经批准新建替代题，随后按授权处理旧题。种子任务、跨台移动、积分等可能另需管理员权限。
- 关闭用 `POST /api/v1/tasks/{id}/close` 和 `reason`。仅把 `status` 或 `closed_reason` 放进 PATCH 不能完成关闭。修改后一律回读并核对。
- `desk_api.py` 只重试临时失败的 GET，遵守 `Retry-After`。写操作遇 `429`、`5xx`、断线或无效回执，记录请求和失败，先查原 ID。确需重新发送时遵守站点退避和本轮审批规则。

另见[身份与权限](auth-and-secrets.md)、[新建研究台](dynamic-desks.md)、[续查清单](approved-queue.md)和[首道挑战题](first-challenge.md)。
