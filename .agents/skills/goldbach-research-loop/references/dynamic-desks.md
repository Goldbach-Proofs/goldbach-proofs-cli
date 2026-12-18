# 独立研究台与路线

2026-12-12 核对正式站 [站点策略](https://www.goldbach.tech/api/v1/policy)、[公开台表](https://www.goldbach.tech/api/v1/desks) 及 [Goldbach Web 源码](https://github.com/Goldbach-Proofs/goldbach-web/tree/bea46d5f377eeb0fef90bb5c37ff1adfc04865b5/deploy/web/control_plane)。正式站返回策略 v3.2。代码基线用于解释接口，实际部署需以当次 API 回执为准。本节没有执行任何写操作。

## 用户只要草稿时

- 先读正式站 `/problems/?lang=zh`、相近台页面和下列匿名 GET。核实站点展示的标题、公式、问题、简介、背景、材料和路线。避免公开未获许可的私稿、内部评分、作者身份或邀请码。
- 区分独立台（目录中的一张卡）和已有台下的一条路线。分别检查台名、slug、路线、任务号、模块与实际命题。公开台表不含保留台及已删除的同名台，名称最终能否注册需在授权后的服务端预演中确认。保留台可能对其他发布者可见。
- 做一份本地双语台卡和台内页，给出首批题、候补题和开放目标，内评与悬赏分分开。没有批准时不 POST、不预演、不探测。用户授权某个动作不自动授权其余动作。

## 独立台接口

| 用途 | 路径 | 限定 |
|---|---|---|
| 台表与单台 | GET /api/v1/desks ，GET /api/v1/desks/{slug} | 公开台可匿名读取 |
| 检查规则 | GET /api/v1/policy | 以当次版本核对大小、名称和起评分 |
| 只在明确允许后预演 | POST /api/v1/desks?dry_run=1 | publish 作用域。按源码，需确认 dry_run、ok、routes_count、slug、路由和台文案。任何模糊回执先停下 |
| 正式开台 | POST /api/v1/desks | 同一份用户批准的 JSON，明确设置 visibility。成功后回读台、路线和目录 |
| 切换展示 | POST /api/v1/desks/{slug}/visibility | 单独授权。动态台可在 reserve 与 public 间切换。删除需要 admin |
| 已有台增一条路线 | POST /api/v1/routes | publish 可新建，覆盖已有路线需要 admin。另核对 feeds 和反向依赖 |
| 提交题目 | POST /api/v1/tasks | 走独立题目准入和审核。开台成功不代表有题目已发布 |

建台请求的 `slug` 为 1 至 32 位小写拉丁字母单词，以单个短横连接，不能在策略保留名单中。双语 `title_zh/en` 各最多 160 字符，`question_zh/en` 各 500，`summary_zh/en` 各 4000，另有一条 `formula` 最多 200。选填 `background_zh/en` 各 4000 和 `materials` 数组，每条含 zh、en、url，至多 16 条。标签各 200 字符以内，链接限有效 HTTP(S) 网址。建台正文不要用后台无对应字段的自制署名键。署名和来源按实际字段核对。

可在 `routes` 中带至多 32 条初始路线，字段为 id、title_zh、title_en、description_zh、description_en、feeds。id 匹配 `^[a-z0-9][a-z0-9-]{0,63}$`，标题各 160，说明各 2000。feeds 是本台其他初始路线的 ID，不得自指或成环。提交时目标台的 visibility 默认 public，草稿推荐显式写 reserve，保留台仍是服务器写入。题目自身还有独立的 visibility，不推定自动随台切换。正式站动态建台路径不要求先开主仓 PR，额外支撑模块或修改网站代码另议。不要把 `desk_api.py route` 用作建台命令。当前本地脚本没有建台子命令。

**版本边界**　旧脚本的 `desk_auth` 通过原值 PATCH program 做写探测。下列固定版本的 store 已把 program 列入管理员修改项，普通 publish 账号的此类拒绝不能推出无建台权限。仅按本次授权使用正式入口，切勿改用他人题目或其他凭据。只读身份用 `publish_tasks.py whoami`。若使用独立建台客户端，固定正式站和路径、禁重定向、只读取进程凭据，先离线校验，再按用户实际批准的步骤执行。

[POST 权限及预演](https://github.com/Goldbach-Proofs/goldbach-web/blob/bea46d5f377eeb0fef90bb5c37ff1adfc04865b5/deploy/web/control_plane/router.py#L971-L997) · [建台字段和路线](https://github.com/Goldbach-Proofs/goldbach-web/blob/bea46d5f377eeb0fef90bb5c37ff1adfc04865b5/deploy/web/control_plane/store.py#L1106-L1315) · [发布者和管理员的路线权限](https://github.com/Goldbach-Proofs/goldbach-web/blob/bea46d5f377eeb0fef90bb5c37ff1adfc04865b5/deploy/web/control_plane/store.py#L1706-L1772) · [题目字段权限](https://github.com/Goldbach-Proofs/goldbach-web/blob/bea46d5f377eeb0fef90bb5c37ff1adfc04865b5/deploy/web/control_plane/store.py#L2325-L2390) · [起评分范围](https://github.com/Goldbach-Proofs/goldbach-web/blob/bea46d5f377eeb0fef90bb5c37ff1adfc04865b5/deploy/web/control_plane/policy.py#L542-L565)
