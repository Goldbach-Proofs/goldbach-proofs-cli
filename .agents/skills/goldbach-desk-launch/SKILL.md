---
name: goldbach-desk-launch
description: 在管理员或出题人本地通过 Skill + AI + MCP 直接上线新的 Goldbach 研究台（Desk）、配置研究路线、发布首批 Lean 4 命题并完成线上验收。复用现有发题 Token 的 `publish`（或 `admin`）权限，无需登录服务器。触发词：上研究台、新增研究台、创建新猜想桌、上线新 desk、launch desk。
---

# Goldbach 上研究台（Skill + AI + MCP 本地工作流）

本 Skill 面向持有 **发题权限（`publish` scope）** 或 **`admin` scope** 的管理员与出题人：直接在本地 AI 助手中调用 `goldbach-desk-mcp`（由 `goldbach-proofs-cli` 零依赖内置），完成新研究台从规格校验、预留创建、路线与首批命题发布、正式公开到线上验收的全闭环。

## 1. 本地一次性配置（仅需配一次）

### 1.1 登录保存发题 Token（复用原 `v3` 发题凭据）

```bash
# 先登录预发或生产站点（Token 需含 publish 或 admin scope）
python /path/to/goldbach-proofs-cli/goldbach_cli.py v3 --url https://www.goldbach.tech login --token "$GB_TOKEN"
python /path/to/goldbach-proofs-cli/goldbach_cli.py v3 whoami
```

凭据保存在 `~/.config/goldbach-v3/config.json`（权限 `0600`），也可通过环境变量 `GB_URL` / `GB_TOKEN` 覆盖。**严禁把 Token 写入仓库、Skill 或对话日志。**

### 1.2 在本地 AI 客户端注册 MCP Server

MCP 服务由 CLI 原生提供（纯 Python 标准库，零外部依赖）：

- **Claude Code**：
  ```bash
  claude mcp add goldbach-desk -- python /path/to/goldbach-proofs-cli/goldbach_cli.py mcp
  ```
- **Antigravity / Cursor / 通用 `mcp_config.json`**：
  ```json
  {
    "mcpServers": {
      "goldbach-desk": {
        "command": "python",
        "args": ["/path/to/goldbach-proofs-cli/goldbach_cli.py", "mcp"],
        "env": {
          "GB_URL": "https://www.goldbach.tech"
        }
      }
    }
  }
  ```
- **Codex (`~/.codex/config.toml`)**：
  ```toml
  [mcp_servers.goldbach-desk]
  command = "python"
  args = ["/path/to/goldbach-proofs-cli/goldbach_cli.py", "mcp"]
  ```

## 2. 权限边界（复用原有发题 Token）

| 操作 | `publish` Token | `admin` Token |
| :--- | :--- | :--- |
| 查看公开与 `reserve` 研究台（`goldbach_list_desks` / `goldbach_get_desk`） | ✅ | ✅ |
| 预检 & 创建新研究台（`POST /api/v1/desks`，含初始路线） | ✅ | ✅ |
| 更新研究台文案资料（动态桌及非 `goldbach` 静态种子桌的 `title`/`question`/`summary`/`formula`/`background`/`materials`）；动态桌切换 `reserve` ↔ `public` | ✅ | ✅ |
| 在研究台上新建路线（`POST /api/v1/routes`）与发题（`POST /api/v1/tasks`，初始分 `points_base` 默认 1） | ✅（发题 `points_base` ≤ 500） | ✅（发题/改题 `points_base` ≤ 100000） |
| 切换静态种子研究台可见性（`reserve` ↔ `public`） / 事后改题初始分（`PATCH` `points_base`） / 删除研究台（`deleted`） / `skip_lean_check` | ❌（403） | ✅ |

## 3. 标准 6 步上研究台流程（AI 必须按序执行）

### Step 1：鉴权与目标环境确认
1. 调用 `goldbach_whoami`：
   - 确认 `can_launch_desk == true`（携带 `publish` 或 `admin`）。
   - 向管理员明确复述当前的 `server_url`（预发 `https://staging.goldbach.tech` 还是生产 `https://www.goldbach.tech`），避免误操作生产环境。
2. 如需核对最新命名规则与限制，调用 `goldbach_get_policy` 与 `goldbach_list_desks(visibility="all")`，确保拟用的 `slug` 不与现有研究台冲突。

### Step 2：补齐并确认研究台规格
与管理员核对以下必填项（缺项时主动起草双语候选并请管理员确认）：
- `slug`：1–32 字符小写英文单词，以单个连字符分隔（`^[a-z]+(?:-[a-z]+)*$`），不得使用保留名（`goldbach`、`verdicts`、`cuts`、`platform` 等）。
- `title_zh` / `title_en`：中英双语研究台标题（≤ 160 字）。
- `question_zh` / `question_en`：中英双语核心猜想问题（≤ 500 字）。
- `summary_zh` / `summary_en`：中英双语研究简介（≤ 4000 字）。
- `formula`：首页卡片与抬头展示的简明符号公式（如 `p, p + 2`、`a^n + b^n = c^n`，≤ 200 字）。
- 可选：`background_zh` / `background_en`、`materials`（`[{zh, en, url}]`，带有效主机名的 `http(s)://` 链接）、`routes`（无环初始研究路线列表）、`tasks`（首批 Lean 4 命题，ID 须以 `L-<slug>-` 开头；每题可选 `points_base` 初始积分，默认 `1`，`publish` 上限 `500`、`admin` 上限 `100000`，发布后按 `points_base + 每 3 分钟未解 +1` 计分）。

### Step 3：强制预检（零写入 `dry_run`）
调用 `goldbach_validate_desk_spec(..., check_server=true)` 或 `goldbach_launch_desk_bundle(..., dry_run=true)`：
- 校验本地命名、双语、URL、路线 `feeds` 无自环/悬空、任务 ID 前缀与静态字符守卫；
- 校验服务端 `slug` 唯一性与 Token 权限；
- 仅当 `ok == true` 时向管理员展示完整摘要并进入创建步骤。

### Step 4：安全创建与上题（推荐「先 `reserve` → 核验 → 再 `public`」）
- **推荐流程（有首批 Lean 命题时）**：
  1. 用 `visibility="reserve"` 调用 `goldbach_launch_desk_bundle`（或先 `goldbach_create_desk` 再 `goldbach_publish_tasks`），此时新研究台仅对持有 `publish`/`admin` 权限者可见，不对公众暴露空白页；
  2. 若提交了首批命题并进入异步 Lean 核验（`status="checking"`），轮询 `goldbach_get_job(job_id)` 直至 `verdict="accepted"`（若被拒则根据诊断修正命题重发）；
  3. 确认研究台元数据、路线与题目均无误后，调用 `goldbach_set_desk_visibility(slug=..., visibility="public", reason="initial launch ready")` 正式对外开放。
- **快速上线（管理员明确要求立即公开空台或后续补题）**：
  - 直接以 `visibility="public"` 调用 `goldbach_create_desk` / `goldbach_launch_desk_bundle`。

### Step 5：线上实时验收
调用 `goldbach_verify_desk_live(slug=...)`，核对以下 5 项全部通过：
- `/api/v1/desks/<slug>` 返回 `visibility="public"` 且路线数正确；
- `/problems/<slug>/?lang=zh` 与 `?lang=en` 返回 `HTTP 200`、含 `site.css` 且标题渲染正确；
- `/problems/<slug>/api/overview` 与 `/problems/<slug>/api/tasks?view=compact&limit=5` 返回 `HTTP 200` 有效 JSON。

### Step 6：输出上线回执
向管理员汇报：
- 研究台中文/英文访问链接（`<server_url>/problems/<slug>/?lang=zh` 与 `?lang=en`）；
- 当前 `visibility`、已创建路线数、已发布/核验中的任务数；
- 后续常用命令（如需改文案调用 `goldbach_update_desk`，如需暂时下线进保留池调用 `goldbach_set_desk_visibility(visibility="reserve")`）。

## 4. 等价命令行用法（不经 MCP 也可直接执行）

```bash
# 1. 预检研究台 JSON 规格（支持内嵌 routes 与 tasks）
python goldbach_cli.py v3 desk create --file ./new-desk.json --dry-run

# 2. 先以 reserve 创建并发布首批题目、等待 Lean 核验
python goldbach_cli.py v3 desk launch --file ./new-desk.json --visibility reserve --wait

# 3. 核对无误后切换公开并验收线上页面与 API
python goldbach_cli.py v3 desk visibility <slug> --visibility public --reason "ready for public"
python goldbach_cli.py v3 desk verify <slug>
```
