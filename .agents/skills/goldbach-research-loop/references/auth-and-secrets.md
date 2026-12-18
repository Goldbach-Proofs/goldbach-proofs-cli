# Authentication and secrets

## What the credential is

A single bearer token for the private research desk at `GOLDBACH_BASE`. It is
sent as

```
Authorization: Bearer <token>
Accept: application/json
User-Agent: <anything>
```

Public catalogue, route and task reads do not need a credential.
For the AIForMath sites, `publish_tasks.py whoami` uses authenticated
`GET /api/v1/whoami` to verify the publish scope. Select the production or
staging site explicitly as described in [setup](first-run-setup.md).

## Credential source

Supply `GOLDBACH_TOKEN` for one process. The portable client's file fallback
is disabled here. Keep secrets out of command history, profiles and logs.
`python scripts/desk_auth.py --list` reports only a digest prefix and length
offline. A public routes response verifies reachability only.

## PATCH probes

Only use a task we own and have explicit permission to probe. Set
`GOLDBACH_PROBE_TASK` to its ID. For `desk_auth.py --check` an explicit
`--probe-task ID` can also supply it. Neither script can verify ownership for
you. With no explicit ID no task is chosen. Without this setting,
`desk_api.py` checks publish/admin scope via read-only whoami. With this
setting, even a task preview attempts the approved PATCH first. A denied
PATCH fails that check regardless of scope. Clear the setting after use.

A probe reads the task's program and PATCHes that value back. This is a real
write which can race with an edit. Avoid concurrent edits. A 200 confirms the
probe only. A 403 on PATCH does not decide route or publication permissions.
Stop and report the response if a required probe fails. Do not try another
user's task. See [recorded scope evidence](local-desk-notes.md) for the
observed operations. A restriction on writes also rules out these probes.

## What must never happen to the token

- Never print it. Report a SHA-256 prefix and a length instead; that is enough
  to tell two candidates apart.
- Never write it into any file — not into a script, not into a log, not into a
  JSON dump, not into a report.
- Never paste it into a comment, a commit message, a Discussion post or a
  deliverable.
- Never commit credentials to a repository.
- Never ship it inside a package that is handed to another machine. Pass it out
  of band, or let the receiver ask the desk owner.

## Runtime constraints

Save redacted diagnostics in the current round directory. Keep the skill
directory free of caches, tokens and run outputs.

## GitHub, for the Discussion side

Discussion work — which this skill does not cover — uses a different
credential: the `gh` CLI's token, read with

```python
tok = subprocess.check_output(["gh", "auth", "token"]).decode().strip()
```

and sent to `https://api.github.com/graphql` as `Authorization: Bearer <tok>`.
The same rules apply: never print it, never write it to disk.

## Windows 用户级 DPAPI 加载（2026-12-12）

本项目的长期密文保存在当前 Windows 用户的 `GOLDBACH_PUBLISH_TOKEN_DPAPI`。官方工具仍只从进程的 `GOLDBACH_TOKEN` 读明文。用下面的独立 PowerShell 进程块核对正式站身份。执行后清掉临时明文，不打印加载结果或凭据。公开读取、离线评分、Lean、浏览和编译都不要加载。不要从会话历史、快照、文件或其他凭据库自动找备用令牌。

~~~powershell
$ErrorActionPreference = 'Stop'
try {
    . 'D:\AIForMath\tmp\goldbach-errata-20261212-review\followup\v2\Use-GoldbachPublisher.ps1'
    if ($env:GOLDBACH_BASE -cne 'https://www.goldbach.tech') { throw 'Unexpected site' }
    py -3 -I -B -X utf8 D:\AIForMath\.agents\skills\goldbach-research-loop\scripts\publish_tasks.py whoami
    if ($LASTEXITCODE -ne 0) { throw 'Publisher identity check failed' }
} finally {
    Remove-Item -LiteralPath Env:GOLDBACH_TOKEN -ErrorAction SilentlyContinue
}
~~~

脚本地址以用户提供的本机受信版本为准。若脚本移动、加载失败或用户改变，先核对当前 Windows 用户和原配置。不可把正式站凭据发往预发站或另一个主机。用户授权开台、建路线、预演和提交的范围分别判断。权限列表和服务器身份属于只读核实结果，不能代替用户授权。
