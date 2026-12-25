# 首次运行

从 `goldbach-cli skills list --json` 找到 `goldbach-research-loop/SKILL.md`。示例中的 `scripts/` 和 `examples/` 以该文件所在目录为起点。工作目录另放草稿、语料、审批记录和回执。安装目录可能只读，脚本不会替你寻找其他项目的材料。

## 只在本地试用

使用 Python 3.10 或更新版本。在 skill 根目录运行如下命令。样例仅供离线演练。

```bash
python scripts/check_texts.py --tasks examples/sample-batch.json
python scripts/score_tasks.py --tasks examples/sample-batch.json
python scripts/publish_tasks.py validate examples/sample-batch.json
```

`validate` 检查文件结构和陈述。文本脚本默认检查卡内的双语字段。需要核对独立作者文本时加 `--texts-json` 和对应文件名。评分报告中的软提示需要人工判断。正式批次另用 `score_tasks.py --format batch` 生成带台名的请求体。

## 选择目标站点

研究脚本和主 CLI 能独立运行，设置不同。每次核对当前工作进程和正确站点。下表中的密钥由用户在进程环境提供，请勿粘贴到命令或对话。

| 设置 | 用途 |
|---|---|
| `GOLDBACH_BASE` | 站点基址。正式站 `https://www.goldbach.tech`，预发站 `https://staging.goldbach.tech`。不要追加 `/problems/台名` 或 `/api/v1`。 |
| `GOLDBACH_AUTH_PASS` | 贡献者可用的只读任务列表凭据。 |
| `GOLDBACH_TOKEN` | 任务列表、发题人身份、私有作业和获准写入的 Bearer 凭据。读取列表时优先于贡献者凭据。 |
| `GOLDBACH_LEAN_REPO` | 锁定版本且已构建 Mathlib 的 Lean 项目目录。 |
| `GOLDBACH_LEAN` | 可选，默认 `lean`。 |
| `GOLDBACH_RELEASE_REVIEW` | 绑定当前请求、站点和证据的审核文件路径。只在需要审核时指定。 |
| `GOLDBACH_PROBE_TASK` | 仅显式选择有权写入的自有探测题时使用。常规预检不需要。 |

`desk_api.py` 和 `preflight.py` 需要 `GOLDBACH_BASE`。`publish_tasks.py` 的在线功能只支持上述两个站点，未指定时默认正式站，显式的 `--staging` 位于子命令前。`watch_desks.py` 的 `base_url` 须与 `GOLDBACH_BASE` 一致才会附带读取凭据。主 CLI 的 `GB_TOKEN`、`GB_URL` 和本机缓存不会自动导入这些脚本。

## 验证读取权限

```bash
python scripts/preflight.py
python scripts/desk_api.py routes --desk erdos
python scripts/desk_api.py tasks --desk erdos --status open --summary --limit 50
```

预检检查公开概览和受保护的任务列表，同时报告 Lean 配置。仅能访问概览无法通过列表检查。若只需查看单题，可以用 `desk_api.py task` 加题号。`401` 先核对站点和凭据，`403` 检查权限。获得发布身份不意味着获准写入。另见[凭据说明](auth-and-secrets.md)和[锁版 Lean](lean-local-setup.md)。
