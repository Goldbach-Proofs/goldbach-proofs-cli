---
name: goldbach-desk-launch
description: >-
  为 Goldbach 出题人和管理员设计、校验、新建或上线研究台，配置双语简介、研究路线和首批 Lean 命题，核对发题作业与公开页面。Use for launching or verifying a Goldbach desk, including offline desk JSON validation. 只解已有题用 goldbach-cli，已有台的批量拆题和复核用 goldbach-research-loop。
---

# 新建或验收研究台

先区分用户要草稿、离线校验、服务器预检、创建保留台，还是正式公开。只做用户授权的阶段。若台已存在，先检查台和作业状态，避免重复创建。示例 `parity-example` 和 `job_example` 仅表示格式，不得上线示例内容。

## 工具和权限

- 已安装时运行 `goldbach-cli doctor` 和 `goldbach-cli v3 desk launch --help`。源码方式把 `goldbach-cli` 换为 `python` 加实际 `goldbach_cli.py` 路径。`gb` 等价于 `goldbach-cli v3`。
- 使用已连接的 MCP 时先列工具。也可用 `goldbach-cli mcp --list-tools` 列出工具，用 `goldbach-cli mcp --tool goldbach_launch_desk_bundle` 查看建台参数。调用时使用 JSON 对象，布尔值写 `true` 或 `false`，不要用字符串。若宿主没有 MCP，下面的 CLI 可完成同一流程。
- 本地校验无需授权。向服务器预检或创建需目标站点的 `publish` 或 `admin`。查看 `goldbach-cli v3 whoami` 的 `scopes` 或 MCP `goldbach_whoami` 的 `can_launch_desk`。贡献者授权只够部分读操作，不能代替发题权限。
- 优先使用已配置的 `GB_URL` 和 `GB_TOKEN`。若用户要求保存登录，可在设置好环境变量后执行 `goldbach-cli v3 login`。不要让用户把密钥发进对话，也不要将密钥写入命令、任务文件或 MCP 配置。

## 准备草稿并离线校验

参考 [离线示例](examples/desk.json)，在用户工作区另存为 `desk.json`。示例路径相对本 skill。校验字段时保留以下约束。

- `slug` 为不超过 32 字符的小写 ASCII 单词，用单个连字符分隔，不含数字，不能占用保留名。用 `v3 desk list --visibility all --json` 或 `goldbach_list_desks` 检查冲突，服务器预检作最终判断。
- `title_zh/en`、`question_zh/en`、`summary_zh/en` 分别提供中英文字段，另需 `formula`。可加双语背景和 `materials`，来源链接要可核实。明确写 `visibility`，草稿用 `reserve`。本版 CLI 和 MCP 新建研究台默认保留，早期版本可能直接公开。
- `routes` 至多 32 条，每条需唯一 `id`、`title_zh`、`title_en`。`feeds` 指向已声明的路线，不能成环。`tasks` 最多 64 条，题号以 `L-`、台名和连字符开头，检查 `route_id`、冻结的 Lean 命题、依赖、条件和双语解释。正式批量发题遵循研究流程的证据和复核要求。

```bash
goldbach-cli v3 desk launch --file desk.json --local-only
```

MCP 可把字段直接传给 `goldbach_validate_desk_spec` 并设 `check_server=false`。只要求检查文件时，到这里报告具体字段错误或通过结果，无需登录。

## 服务器预检和创建

1. 已获准把元数据发往选定站点后，运行 `goldbach-cli v3 desk launch --file desk.json --visibility reserve --dry-run`。对应 `goldbach_launch_desk_bundle` 的 `dry_run=true`。此步只在服务端校验研究台和路线，首批任务仍是本地校验。不能据此宣称 Lean 已通过。
2. 用户已授权建保留台时，运行 `goldbach-cli v3 desk launch --file desk.json --visibility reserve --wait`。MCP 用 `goldbach_launch_desk_bundle` 并明确给出 `visibility="reserve"`。仅建台和路线、不含 `tasks` 时才可选 `goldbach_create_desk`。同一步只选一种入口。
3. 建台和首批发题是两次独立写入。保存 `slug`、可见性、路线数、任务 ID、`tasks_submission.job_id`。返回 `checking` 时用 `goldbach-cli v3 job job_example --wait` 或 `goldbach_get_job`。任务作业必须同时满足 `state=completed` 和 `result.verdict=accepted`。等待中、校验失败和被拒都不能报告已发布。
4. 遇到失败或超时，先 `goldbach-cli v3 desk show parity-example` 或 `goldbach_get_desk`，再查看已有作业。保留建台回执，修正任务后在原台预检并按授权补发。不要重跑建台、跳过 Lean 或自行扩大权限。

## 公开与验收

只有用户明确授权公开且相关检查完成，才可执行 `goldbach-cli v3 desk visibility parity-example --visibility public --reason "Initial tasks verified"` 或 `goldbach_set_desk_visibility`。验收时单独用 `goldbach-cli v3 desk verify parity-example` 或 `goldbach_verify_desk_live`。

核对台名、可见性、两种语言页面、概览和 `/api/v1/tasks` 返回内容。若首批题仍在保留池，另查其可见性并说明，公开研究台不等于每题都已公开。交付时逐项说明已完成和待处理步骤、可恢复的作业号、已验证的公开链接。保留台不要报告成已公开。
