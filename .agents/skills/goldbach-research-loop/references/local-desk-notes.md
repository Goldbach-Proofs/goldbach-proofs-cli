# 本项目在正式站上的补充记录

[研究台接口契约](desk-api-contract.md) 是便携包作者用管理员令牌实测的。这里只记它没写到、或在本项目不同的地方，每条带日期和依据。两处冲突时以这里为准。新的实测结论请按同样格式追加，写清日期、谁测的、怎么测的。

## 读接口（2026-12-11，匿名读，Claude 实测）

- `GET /api/v1/tasks` 接受 `desk=<题台>` 过滤。`desk=erdos&status=all&limit=200&offset=N` 四页取回 608 条。
- `GET /api/v1/tasks/<题号>` 对 Erdős 题台的题可用。记录里的字段：`id`、`desk`、`route_id`、`module`、`file`、`statement`、`statement_sha256`、`origin`、`parent_id`、`depth`、`status`、`visibility`、`closed_reason`、`points_base`、`points`、`opened_at`、`depends_on`、`imports`、`readiness`、`plain_statement`、`brief`、`source`、`program`、`role`、`author_handle`、`lean_checked_at`、`resolved_module`、`resolved_sha256`、`resolved_decl`、`canonical_submission_id`。
- 两道 `status=proved` 的题都带 `resolved_module` 和 `canonical_submission_id`，与契约一致。这两道题的 `lean_checked_at` 比开放时间早两秒，看起来是题面通过检查的时间；别把它当成被证明的时间。
- 过载时返回 503，响应体 `{"error":"server_overloaded"}`，带 `Retry-After: 2`。这是网站运行时自己的准入保护（工作线程和排队位占满），与令牌无关。12-11 那次的起因是一次上线后的启动对账占锁，维护者当天修复。
- 维护期间返回 503，响应体 `{"error":"maintenance","retry_after":120}`（12-11 17:43Z 前后看到）。按 `retry_after` 的秒数等待后再试；`desk_api.py tasks` 和 `search` 这时会报 `complete=False`，此时的语料不能用来查重。

## 令牌和权限

- 2026-12-11 的发布账号为 task-publisher，来源署名为 lXiaoSel1。作用域要逐次看回执的 `events[].scopes`。130、132 仅有 `publish`，138、140 另含 `priority_queue`、`submit`。
- `publish_tasks.py whoami` 只读身份及 `publish` 声明。权限核对方法见[令牌与保密](auth-and-secrets.md)。
- 140 在既有题台内建路线、发目标均成功。[该部署的本地代码摘录](../../../../literature/all-scales-eps-elliott-20261211/work/item5/triple-120/exact-density-131/release-133/research/platform-140/production-route-excerpts.txt)第 728、896 行对应两条路由的 `require_auth("publish")`。这是代码对鉴权入口的要求。该次实测有额外作用域，不能单凭它断言仅有 `publish` 就能通过全部业务检查。

## 写操作用哪个脚本

| 操作 | 脚本 | 依据 |
|---|---|---|
| 离线检查题单 JSON | `publish_tasks.py validate` | 本项目原有，离线 |
| 只读确认 publish 权限 | `publish_tasks.py whoami` | 本项目原有 |
| 逐题预演、提交 | `desk_api.py post`（默认 `?dry_run=1`，`--commit` 才真发） | 契约实测 |
| 轮询检查结果 | `desk_api.py job <job_id>` | 契约实测 |
| 新建或覆盖路线、PATCH、关闭 | `desk_api.py route` / `patch` / `close` | 140 只证实既有题台下新建路线。其余操作各自核实 |
| 按题号回读 | `desk_api.py task <题号>` 或 `publish_tasks.py read <题号>` | 两者都只读 |

**预演回执判读。** 正式站的同步返回须确认 `dry_run:true`、`validated` 等于本批题数、返回题号逐一相符且无拒绝。异步返回的 `job_id` 须用 `desk_api.py job <job_id>` 查至终态，逐题核对 `result.verdict=accepted`。队列状态和 HTTP 2xx 只说明请求已受理。回执不清时先查原作业与对应题号，不重投。 本机对同步预演和异步终态另核[逐字段一致性](difficulty-and-review-guide.md#44-回读校验)，兼容顶层与 `metadata`，两处冲突或关键字段缺失时留待核。未设探测题时 `desk_api.py` 只读 whoami 核权限。显式 PATCH 的 403 无法被身份作用域抵消。

旧版 `publish_tasks.py publish-json` 曾仅在请求体传预演标志。现已改用查询参数，遇到待定作业会停止并提示续查。该补丁只做过离线验证。正式操作仍按上表及本轮授权执行。

## 查重脚本的适用范围

`collision_check.py` 内置的关键词表是加性组合题材的（Schnirelmann、Sidon、和集等）。别的题材用 `desk_api.py search <关键词> --status all` 逐个检索，读命中的题面；内置表没有命中不代表没有撞车。

## 开放目标

Erdős 题台 problems 路线下有状态为 open 的原题条目，记录里有 `role` 字段，说明平台可以展示真值未知的命题。本次在 API 上发布的范围见下方 140 回执。仓库提案合并与 API 发布分开核对。

## 正式站批量发题和建路线实测（2026-12-11，Codex）

- **14 道常规题是分批提交的。** 130 的强版本接口 4 道，132 的 R55 模块 7 道，138 的 A、C 两道和 B 一道，共四次 `POST /api/v1/tasks`。请求体使用 `{"tasks":[...]}`，实际提交的网址未带 `dry_run`。138 在 A、C 的 job 通过并逐题回读后才提交 B。提交返回 `checking` 与 `job_id`，随后轮询 `GET /api/v1/jobs/<job_id>` 到 `result.verdict=accepted`，最后逐题回读。发布账号均为 `task-publisher`，学术来源署名 `lXiaoSel1`。依据 [130 回执](../../../../literature/all-scales-eps-elliott-20261211/work/item5/lean-integration-125/community-129/publication-130/130-publication-receipt.json)、[132 回执](../../../../literature/all-scales-eps-elliott-20261211/work/item5/lean-integration-125/community-129/publication-130/132-r55-publication-receipt.json)和 [138 回执](../../../../literature/all-scales-eps-elliott-20261211/work/item5/triple-120/exact-density-131/release-133/publication-138/138-publication-receipt.json)。
- **正式站用查询参数预演。** 同日在 111、122 的实测分别用 4 道和 3 道题的批量请求，`POST /api/v1/tasks?dry_run=1`，请求体仍为 `{"tasks":[...]}`。当时同步返回了 `dry_run:true`、`validated` 和题目列表，题号回读确认预演未落库。当前客户端如收到 `job_id`，按接口契约轮询 `result.verdict`，无需期待同步 `ok` 字段。上面 14 道的提交回执记录的是实际发布。依据 [111 客户端](../../../../literature/all-scales-eps-elliott-20261211/work/108-goldbach-package/publish-approved-111.py#L108)、[111 回执](../../../../literature/all-scales-eps-elliott-20261211/work/108-goldbach-package/111-authorized-publish-receipt.json)、[122 客户端](../../../../literature/all-scales-eps-elliott-20261211/work/item5/community-121/publish-approved-122.py#L148)和 [122 回执](../../../../literature/all-scales-eps-elliott-20261211/work/item5/community-121/122-publication-receipt.json)。
- **publish 凭据可在既有题台新建路线。** 140 用只读 `GET /api/v1/whoami` 核对账号为 `task-publisher`、作用域含 `publish`。先查既有路线及题目已用的 `route_id`，再向 `POST /api/v1/routes` 发送独立路线对象。在 `erdos` 新建 `square-root-smooth-triples-exact-density`，服务器于 `17:36:06 UTC` 返回 `approved`，再从公开路线表回读确认。正式站当时的版本为 `dea61622c7a45fa3680a554045b3eef0d69d0a66`。依据 [140 回执](../../../../literature/all-scales-eps-elliott-20261211/work/item5/triple-120/exact-density-131/release-133/research/platform-140/140-publication-receipt.json)和 [生产版路由授权](https://github.com/Goldbach-Proofs/goldbach-web/blob/dea61622c7a45fa3680a554045b3eef0d69d0a66/deploy/web/control_plane/router.py#L895-L914)。
- **140 所用凭据成功发布 `role: "target"` 的开放研究目标题。** 路线回读通过后一次 `POST /api/v1/tasks` 发送同路线的 8 道目标题，统一核验 job 变为 `accepted`。逐题公开回读确认角色、题面、路线、署名和 `status: "open"`，开放时间 `17:37:35 UTC`。本次证据覆盖既有题台内的新路线和目标发布。覆盖既有路线、新建题台、PATCH 与关闭权限仍待各自核实。依据 [目标接受规则](https://github.com/Goldbach-Proofs/goldbach-web/blob/dea61622c7a45fa3680a554045b3eef0d69d0a66/deploy/web/control_plane/store.py#L1913-L1917)和 [140 逐题发布回执](../../../../literature/all-scales-eps-elliott-20261211/work/item5/triple-120/exact-density-131/release-133/research/platform-140/140-publication-receipt.json)。
