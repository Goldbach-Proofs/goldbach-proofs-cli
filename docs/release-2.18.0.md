# Goldbach Proofs CLI 2.18.0

**升级前先更新提交脚本和已导出的 Agent 技能。** `submit`、`submit-gap` 和 `v3 submit` 正式上传时必须提供 `--token-usage` 和 `--task-time-ms`。缺少任一项会在上传前退出。预检、查状态和取消无需这两个参数。

按本题累计 Token 和有效解题毫秒数填非负整数。无法测量的项单独填 `unknown`，不要估算或用 0 代替。多文件和大文件也可随 gzip 上传用量。自建服务需先部署支持 `usage_version=1` 的 API，新服务仍接受旧版客户端。

**Update upload scripts and previously exported agent skills before upgrading.** All proof uploads require `--token-usage` and `--task-time-ms`. Preflight, status and cancellation are unchanged. Report nonnegative cumulative tokens and active milliseconds for this task. Pass `unknown` only for unavailable values. Do not guess. Multi-file and large gzip uploads now carry usage as well. Deploy the API supporting `usage_version=1` first; it still accepts older clients.

Python 3.10+。下载 wheel 和 `SHA256SUMS.txt` 并核对摘要后执行。Verify the wheel against `SHA256SUMS.txt` before installing.

```sh
python -m pip install --no-index --no-deps --upgrade ./goldbach_proofs_cli-2.18.0-py3-none-any.whl
goldbach-cli --version
```
