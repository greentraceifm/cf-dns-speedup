# `.110` CFIP 固定维护手册

维护路径为本机 → `192.168.1.140` OpenClaw → `192.168.1.110`。自然采集与 VM36 导入另走已有生产链路。

## 当前进度

2026-12-07，`.110` 备用观察安装器返回 `CFIP_RESERVE_INSTALL=PASS`、`CFIP_RESERVE_ENABLED=1`、退出码 0。已有只读入口实测返回 `SERVICE=success`、`SERVICE_STATUS=inactive` 和 timer `active/enabled`。

`.140` 固定调用脚本 SHA256 为 `c176bfec61e16232071d3a2a4b3c6be18dbd37a5523bdff3bba0a0eebcdf7478`，专用密钥留在该主机。2026-12-08 已由 `.110` root 控制台完成一次性注册，安装器返回 `CFIP_ROOT_CHANNEL_KEY=installed`、`CFIP_ROOT_CHANNEL_INSTALL=PASS`、`CFIP_ROOT_CHANNEL_RESTARTED=0`。随后本机通过固定链路实测 `CFIP_ROOT_CHANNEL=active`、`CFIP_ROOT_CHANNEL_UID=0` 和 `CFIP_ROOT_CHANNEL_SELFTEST=PASS`，当前状态为 `ACTIVE`。

## 一次性注册

由 `.110` 已登录的管理员在 `root@ollama-server` 控制台执行经 SHA256 校验的 `tools/cfip-110-root-maintenance-bootstrap.sh install`。使用本次发布的完整提交固定下载地址和随包指纹。早期 `b78a746` 的 bootstrap 已替换，应使用新版。安装器先检查本机配置和 timer，备份保存到 `/var/backups/cfip-root-maintenance/bootstrap-*`，最后原子追加受限公钥。成功标志为 `CFIP_ROOT_CHANNEL_INSTALL=PASS`。

## 平时由维护端执行

在项目目录运行以下 PowerShell 命令。

```powershell
.\tools\Invoke-CfipReadonlyAudit.ps1
.\tools\Invoke-Cfip110RootMaintenance.ps1 -Status
.\tools\Invoke-Cfip110RootMaintenance.ps1 -SelfTest
```

当状态返回 UID 0 且自检返回 `CFIP_ROOT_CHANNEL_SELFTEST=PASS`，维护通道视为 `ACTIVE`。本次实测还确认 `.110` 未重启任何服务；Sidecar timer 保持 `active/enabled`，Sidecar 服务按现有 timer 设计在无任务时为 `inactive`。SSH 密钥要求固定来源 `.140`，登录执行固定 sudo 命令。密钥、密码及业务配置留在各自宿主机。

## 2026-12-08 验收记录

- `.110` root 通道：`ACTIVE`；`UID=0`；`SelfTest=PASS`。
- `.110` 只读审计：Sidecar `SERVICE=success`，timer `active/enabled`，报告和三条候选导出存在；Sub2API、PostgreSQL、Redis 均 healthy；无 Xray 残留、瞬时容器或 `cfip-direct` 附着。
- VM36：唯一 `04:35` cron 保留，四把项目锁空闲，Xray 四监听正常，五槽在本地网关、VM36 与 `1.1.1.1` 三路一致；Google/YouTube 默认与 SOCKS 探测均为 HTTP 204。
- 当前自然周期状态：`awaiting_primary_baseline`，原因是主槽尚未完成连续三日同路径基线；本次没有手工同步、DNS 写入、服务重启或门槛修改。
- `.110` 直连 Google/YouTube 探测本次出现连接重置，仅作为该出口的瞬时观测异常；不能覆盖 VM36 代理路径已通过的 204 证据。
- Notion 同步页：`CFIP .110 受限维护通道与项目验收`，页面 ID `430e3468-562d-81eb-aa78-f6cbc23ed5f6`；已通过 OpenClaw Notion MCP 创建并读回验证。

## 发布 Sidecar 修复

1. 在仓库中提交并测试 `sidecar/cfip-sidecar.sh` 和 `sidecar/export-reserve-candidates.py`。Linux CI 通过后，将批准版本的完整提交号及两份文件的 SHA256 写入 `sidecar/approved-release.txt`，按发布流程推送 `main`。能修改该清单的仓库维护者拥有这两个程序的发布权。
2. 由维护端运行 `.\tools\Invoke-Cfip110RootMaintenance.ps1 -DeploySidecar`。`.110` 从固定 HTTPS 仓库读取批准清单，按固定提交取回两份文件，核对 SHA256 和语法，取得 Sidecar 运行锁后才执行替换。`already_current` 表示线上内容与批准版本一致。
3. 重跑 `-Status` 和 `-SelfTest`。替换备份见 `/var/backups/cfip-root-maintenance/deploy-*`。替换后检查失败时恢复原文件；若出现 `ROLLBACK_FAILED`，保留输出中的备份目录供管理员恢复。

如遇 `Permission denied (publickey)`，检查是否已完成一次性注册、公钥与 `.140` 身份是否匹配。主机密钥异常时，在控制台核验指纹。操作窗口内服务或锁忙时，等待任务结束。现有只读审计和 VM36 定时导入继续使用原入口。
