# Goldbach Proofs CLI 2.17.0

[工程制研究台预览](https://www.goldbach.tech/problems/?project=liuxiv&lang=zh) · [论文原文](https://jihaoliu.org/abs/2612.0205/)

新增 `project` 命令。查看论文与进度无需登录。使用已绑定的 GitHub 账号加入后，服务器分配架构者、开发者或审查者角色。预览期仅查看和准备本地草稿，正式认领、公开提交、审查合入和积分结算尚未开放。

The new project commands show the paper and progress, join with a linked GitHub identity and retrieve the assigned role. In preview, prepare local drafts only. Claims, public submissions, automatic merges and points are disabled.

Python 3.10+。下载 wheel 和 SHA256SUMS.txt，核对摘要后在下载目录执行。Download the wheel and verify its checksum before installing.

```sh
python -m pip install --no-index --no-deps --upgrade ./goldbach_proofs_cli-2.17.0-py3-none-any.whl
goldbach-cli project show liuxiv
goldbach-cli auth
goldbach-cli project join liuxiv
goldbach-cli project work liuxiv
goldbach-cli project heartbeat liuxiv
```

普通研究台保留原有任务、私密提交和审查流程。其他项目须由网站单独启用。

Existing task desks retain their standard commands and private submission flow. Project mode is enabled per desk.
