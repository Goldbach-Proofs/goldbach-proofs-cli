# 研究脚本的身份与权限

## 只读优先

公开研究台、路线、单题详情和公开概览可匿名读取。`GET /api/v1/tasks` 需要身份。`GOLDBACH_TOKEN` 用于 Bearer 认证，`GOLDBACH_AUTH_PASS` 可用于读取任务列表。配置前检查目标站点，详见[首次运行](first-run-setup.md)。查作业的完整结果需要有权查看的账号。

使用进程级环境或用户已配置的凭据管理器。不要扫描历史记录或尝试别人的凭据。不要把值放进日志、对话、文件、仓库或发题材料。不要把主 CLI 的本机配置复制到可分发 skill。脚本不自动读取主 CLI 的登录缓存。

- `python scripts/desk_auth.py --list` 在本机检查有无发题凭据，只显示摘要前缀和长度。`--list --validate` 只检查公开路线是否可达。
- `python scripts/preflight.py` 用 GET 检查任务列表访问能力和本机环境。
- `python scripts/publish_tasks.py whoami` 只读核对当前正式或预发站账号的发布权限。发布需 `publish` 或 `admin`，不同操作和数据来源还可能有额外限制。

## 写探测只能显式请求

常规预检、列表、巡检、发布资格检查和任务预演均不会因为设置了 `GOLDBACH_PROBE_TASK` 而额外 PATCH。仅在用户明确授权对指定自有题做真实写测试时，才考虑 `desk_auth.py --check --probe-task` 加题号，或设置 `GOLDBACH_PROBE_TASK` 后显式执行 `preflight.py --probe`。

探测会读取当前 `program` 再写回相同值。写入可能与其他编辑冲突，无法验证所有权时不要执行。只读授权下禁止探测。即使返回 200，也只能说明这一次请求成功。若失败，报告对应操作和状态，不要更换目标试写。

## 预演与正式提交

两者都可能把完整叙述和来源发给服务器。先做本地检查，确认用户授权范围、站点、角色、请求体和复核证据后再联网。用 [续查清单](approved-queue.md) 保存去除凭据的作业号、请求摘要和回读结果。不要把预演当成发布授权。
