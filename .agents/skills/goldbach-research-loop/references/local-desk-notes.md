# 正式站操作与证据边界

早期发布记录来自独立工作区，其报告、脚本及回执未随本 skill 分发。历史上某个账号创建过路线或发布过题，无法证明当前站点的权限、同台分流行为、模板一致性或当前批次的授权。复核时使用本轮可核对的证据。

## 写操作用哪个脚本

- `desk_api.py` 处理选定站点的读取、单次预演、任务发布、路线、PATCH 和关闭。`route`、`patch`、`close` 直接写入。`post` 默认预演，`--commit` 才正式发布。
- `publish_tasks.py` 只支持正式站和预发站。`validate` 只在本机检查文件。`read ID --expect batch.json` 对公开题做逐字段核对。`publish-json` 的预演和发布是两个单独操作。
- 使用一种发布入口后先检查该入口返回的作业和任务。另一入口不可用来补发同一批次或绕过证据要求。

## 查重脚本的适用范围

`collision_check.py` 生成可疑近邻供人工比较。请分别记录本台全状态、跨台全状态、本地及锁版材料、文献、同批项的范围和版本。当前可见题面分页完成并不包含封存、被替换版本和无权读取的记录。遗漏或请求失败的来源要标明，必要证据未补齐时停止发布。

## 开放目标

发布前检查真实开放性、已有成果、实质化简与分流证据。对零题研究台，参考[首道挑战题](first-challenge.md)。已获准在一个台上发普通题，不能据此推定另一个台的研究题已通过分流验收。

## 核对依据

本指南对照 Goldbach Web 的[任务与权限路由](https://github.com/Goldbach-Proofs/goldbach-web/blob/afe8aaec30ada8dc23ec0961d48925d2892398e9/deploy/web/control_plane/router.py)和[发题作业实现](https://github.com/Goldbach-Proofs/goldbach-web/blob/afe8aaec30ada8dc23ec0961d48925d2892398e9/deploy/web/control_plane/store.py)。部署可能更新，遇到差异以目标站点的实际回执为准，记录版本和时间。详见[接口契约](desk-api-contract.md)。
