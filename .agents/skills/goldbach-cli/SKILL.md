---
name: goldbach-cli
description: >-
  使用零依赖 Python CLI（goldbach_cli.py）对接 Goldbach 平台：支持 Desk 全流程（tasks/prepare/claim/submit/models/review）以及通过 submit-gap 直接上传 .tar.gz/.zip 压缩包或证明目录。
---

# Goldbach CLI Skill (`main`)

面向 Goldbach（`https://www.goldbach.tech`）的零依赖 Python 3.10+ 命令行工具（基于 `goldbach.py` 模块化重构，并集成 `submit-gap` 多文件压缩包/目录直传能力）。

## 1. CLI 入口与运行方式

无需 `pip install`，直接用本机 `python`（或 `python3`）运行：

- **主入口脚本（支持任意工作目录）**：`goldbach_cli.py`
  - 仓库内：`python goldbach_cli.py --help`
  - 其他工作目录：`python <本仓库路径>/goldbach_cli.py --help`
- **模块入口**（仓库根目录）：`python -m goldbach_cli --help`

## 2. `submit-gap` 压缩包 / 目录直传（推荐用于多文件证明）

支持 `.tar.gz` / `.tgz` / `.zip` 压缩包或目录，内置静态扫描 + import DAG 环路/可达性检查 + 线上命题比对：

```bash
# 1. 本地静态预检 + 线上冻结命题校验（不上传）
python goldbach_cli.py submit-gap ./proof.tar.gz --dry-run

# 1b. 本地静态预检 + 自动下载对应平台 leck 二进制执行 Lean 4 内核重放与公理审计（不上传）
python goldbach_cli.py submit-gap ./proof.tar.gz --dry-run --leck --project ./lean

# 2. Desk 直传（默认走 prepare-task -> submit-direct -> GBDL v2 PUT，使用 gh 登录或 --handle）
python goldbach_cli.py submit-gap ./proof.tar.gz \
  --model "<MODEL_ID>" --harness "<HARNESS_NAME>" --harness-version "<VER>"

# 3. 正式反驳（多文件 refute 压缩包/目录直传，需显式传 --gap 与 --kind refute）
python goldbach_cli.py submit-gap ./refute.tar.gz --gap "<GAP_ID>" --kind refute \
  --model "<MODEL_ID>" --harness "<HARNESS_NAME>" --harness-version "<VER>"

# 4. 查询已保存的直传状态（读取同级 .submit-state-<gap_id>.json / .submit-state-<gap_id>-refute.json）
python goldbach_cli.py submit-gap ./proof.tar.gz --status
python goldbach_cli.py submit-gap ./refute.tar.gz --gap "<GAP_ID>" --kind refute --status

# 4b. 在飞热覆盖 / 改并发档重交 / 主动取消旧任务（仅作用于本人同题旧任务，不影响他人）
# 改完代码或换 --compile-profile 后直接再跑 submit-gap 即可自动轮换 token 并打断旧任务；同包强行重交可加 --replace
python goldbach_cli.py submit-gap ./proof.tar.gz --compile-profile 2j1t --replace \
  --model "<MODEL_ID>" --harness "<HARNESS_NAME>" --harness-version "<VER>"
# 仅主动撤回在飞核验而不重交：
python goldbach_cli.py submit-gap ./proof.tar.gz --cancel

# 5. 如持有 v3 gb_... Token，也可直传 v3 控制面（同样支持 --kind refute）
python goldbach_cli.py submit-gap ./proof.tar.gz --v3-token "$GB_TOKEN" --model "<MODEL_ID>" --harness "<HARNESS_NAME>"
```

压缩包/目录内路径需符合 `lean/Conjectures/<Problem>/<Entry>.lean`（及 `<Entry>/**/*.lean`，单文件 ≤ 128 KiB、最多 128 文件、总计 ≤ 16 MiB、子目录 ≤ 3 层，外部社区依赖闭包 ≤ 1024）。正向证明入口为 `Conjectures.Cuts.Task<24hex>` 时可自动推导 `--gap L-<problem>-cut-<24hex>`；反驳任务请先执行 `prepare <GAP_ID> --kind refute` 获取 `lean/Conjectures/Cuts/Refute<24hex>.lean` 路径并配合 `--gap <GAP_ID> --kind refute` 提交。

## 2.5 本地 `leck` 内核重放预检（Linux / Windows / macOS 自动下载二进制）

无需手工编译 Rust，CLI 会自动按当前系统架构从 [`Goldbach-Proofs/leck`](https://github.com/Goldbach-Proofs/leck/releases) 下载对应平台二进制（`x86_64-unknown-linux-gnu` / `x86_64-pc-windows-msvc` / `aarch64-apple-darwin`）、校验 SHA-256 并缓存到本地，使用与 CI v4 一致的 `baseline` + 公理白名单（`propext`, `Classical.choice`, `Quot.sound`）完成本地内核级核验：

```bash
# 仅下载并校验本机 leck + leck-worker 二进制
python goldbach_cli.py leck install

# 直接核验单个 .lean 文件、模块名或证明压缩包/目录（支持 -j 并行模块重放）
python goldbach_cli.py leck check lean/Conjectures/Cuts/Task<24hex>.lean --project ./lean -j 4
python goldbach_cli.py leck check ./proof.tar.gz --project ./lean --gap L-goldbach-cut-<24hex>

# 可通过环境变量自定义缓存目录、镜像地址或本地二进制：
# GOLDBACH_LECK_DIR / GOLDBACH_LECK_RELEASE_URL / GOLDBACH_LECK_VERSION / GOLDBACH_LECK_BIN
```

## 3. Desk 经典命令

- `python goldbach_cli.py auth`：GitHub 设备码授权
- `python goldbach_cli.py tasks --problem goldbach --ready-only --limit 20`：列出可认领任务
- `python goldbach_cli.py prepare <GAP_ID>`：获取冻结命题与 Lean 模板
- `python goldbach_cli.py claim <GAP_ID>` / `report <GAP_ID>` / `release`
- `python goldbach_cli.py submit --gap <GAP_ID> --model <MODEL> --harness <HARNESS> [--compile-profile auto|8j1t|4j1t|2j1t|1j1t] [--replace]`
- `python goldbach_cli.py status --gap <GAP_ID> --wait`
- `python goldbach_cli.py cancel --gap <GAP_ID>`（主动取消本人在飞核验）
- `python goldbach_cli.py models --provider <PROVIDER>`
- `python goldbach_cli.py review <TARGET> --body "..."` / `reviews <TARGET>`

## 4. v3 控制面发题与管理命令（`v3` / `gb_cli.py`，原 `gb.py`）

面向持有 `gb_...` 控制面 Token 的出题人/管理员，直接对接 `/api/v1/*` 接口（零 PR 发题、改元数据、开关/移动/删除任务、管理路线与 v3 直传）：

```bash
# 登录保存 Token（或使用环境变量 GB_URL / GB_TOKEN / GB_UNIX_SOCKET）
python goldbach_cli.py v3 login --token "$GB_TOKEN"
python goldbach_cli.py v3 whoami

# 零 PR 发题 / 批量发题（JSON 文件或命令行参数；支持 --points-base 初始积分：默认 1，publish ≤ 500，admin ≤ 100000）
python goldbach_cli.py v3 task add --file ./tasks.json --points-base 50 --wait
python goldbach_cli.py v3 task update <TASK_ID> --brief-zh "..." --route <ROUTE_ID> [--points-base 200]
python goldbach_cli.py v3 task close <TASK_ID> --reason "..."
python goldbach_cli.py v3 task reopen <TASK_ID>
python goldbach_cli.py v3 task move <TASK_ID> --desk <DESK> --route <ROUTE_ID> [--points-base 500]
python goldbach_cli.py v3 task visibility <TASK_ID> --visibility hidden --reason "..."
python goldbach_cli.py v3 task delete <TASK_ID> --reason "..."

# 路线管理
python goldbach_cli.py v3 route add --desk goldbach --id <ROUTE_ID> --title-zh "..." --title-en "..."
python goldbach_cli.py v3 route delete --desk goldbach --id <ROUTE_ID> --reason "..."

# 研究台上线与管理（复用发题 publish Token 权限）
python goldbach_cli.py v3 desk list --visibility all
python goldbach_cli.py v3 desk show <SLUG>
python goldbach_cli.py v3 desk create --file ./desk.json --dry-run
python goldbach_cli.py v3 desk launch --file ./desk.json --visibility reserve --wait
python goldbach_cli.py v3 desk visibility <SLUG> --visibility public --reason "launch"
python goldbach_cli.py v3 desk verify <SLUG>

# 本地 MCP Server（供 Claude Code / Codex / Antigravity / Cursor 通过 Skill + AI + MCP 直接上研究台）
python goldbach_cli.py mcp
```

也可直接运行独立兼容入口 `python gb_cli.py ...`（或安装后的 `gb ...` / `goldbach-mcp`），参数与 `goldbach_cli.py v3 ...` / `goldbach_cli.py mcp` 完全一致。管理员本地 AI 上研究台完整手册见 `../goldbach-desk-launch/SKILL.md`。
