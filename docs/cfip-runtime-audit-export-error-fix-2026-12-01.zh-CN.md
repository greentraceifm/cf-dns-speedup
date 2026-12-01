# CFIP 最新运行审计与导出失败可观测性修复（2026-12-01）

## 结论

本次真实生产审计确认 CFIP 数据面正常运行，没有发现需要修改 DNS、Cloudflare、PassWall、Sidecar、Docker、Ollama、路由或 cron 的运行故障。

发现并修复了一个历史审计缺陷：同步在导出阶段失败时，历史只记录 `stage=export`，无法区分 SSH 失败、空导出、导出过大或 known_hosts 配置错误。修复只增加固定原因码，不记录 stderr、密码、Token 或完整配置，不改变成功路径和任何候选门控。

最终状态：`CLOSED_WITH_KNOWN_ISSUES`

## 当前生产证据

- `.110` Sidecar：最近任务 `success`，timer `active/enabled`；报告 5 行，导出 3 行。
- `.110`：无 Xray 残留、无瞬时 CFIP 容器、`cfip-direct` 附着数为 0；Sub2API、PostgreSQL、Redis 均 healthy；Ollama 无驻留模型。
- VM36 最新同步：`awaiting_primary_baseline`，原因是主槽候选尚未完成三个不同日的同路径连续基线；没有 Cloudflare 写入，这属于正确门控结果。
- VM36 唯一同步任务仍为 `04:35`；旧 `06:30` 任务不存在。
- 四个项目锁均空闲；一个 Xray 进程承载 `1070`、`1041`、`11400`、`15353`。
- 五槽当前为 5 个不同 IP；VM36、`192.168.1.1`、`1.1.1.1` 三路 DNS 一致。
- 默认路径及 SOCKS 路径 Google/YouTube 均返回 HTTP `204`。
- Cloudflare 五条记录只读 GET 全部 HTTP `200`，内容与本地三路 DNS 一致。

`.110` 宿主直连 Google/YouTube 仍可能超时，这是已知直连出口限制，不代表 VM36 代理数据面故障。

## 候选池

- 竞争资格池：2 个候选，均为 `competition_qualified`，最低速度约 `4.29 MB/s` 以上。
- 主槽基线资格池：当前 0 行；主槽历史仍在累计，未达到三个不同日的连续资格，不是池耗尽。
- Sidecar 每周期仍导出 3 个观察候选。
- 旧 `champion-pool.tsv` 和 `observation-history.tsv` 属于迁移保留的历史辅助资产，不是当前 VM36 自动同步的实时资格来源。

## 历史失败复核

同步历史累计包含少量历史失败和回滚事件；最近连续自然周期已恢复正常。2026-11-27 的失败为 `stage=export`，此前记录没有更细原因，因此不能从旧记录反推具体网络或凭据原因。当前没有复现导出失败，也没有触发生产回滚。

## 修复内容

修改文件：

- `sidecar-auto-sync.sh`
- `tests/test-sidecar-auto-sync-plan.sh`
- `tools/Deploy-CfipExportAuditReason.ps1`

导出失败现在记录以下固定原因之一：

- `export_ssh_key_missing`
- `export_known_hosts_missing`
- `export_known_hosts_path_invalid`
- `export_ssh_failed`
- `export_empty`
- `export_too_large`

原因码只进入失败历史的 `detail` 字段，不改变 `failed`、`failed_rolled_back`、`rollback_failed` 等终态语义。

## 部署与回滚

- VM36 新脚本 SHA256：`d67a851ff6bc853fc97c33357d58170fa935810d334e6a3a1e7ea71faffcd351`。
- root-only 回滚备份：`/root/openwrt-backup/cfip-export-audit-fix-20261201-084022`。
- 备份脚本哈希与部署前生产脚本一致：`cd4572f6918072d8fa9a48470b0bfa14b9cddb0f6c85b3b92dfb6745501a9fba`。
- 部署采用固定 `.140 -> VM36` 入口、隔离测试、root-only 备份和原子替换。
- 未重启 PassWall、Xray、DNS、Sidecar、Docker、Ollama 或 VM。
- 未手动运行 Sidecar、自动同步或 Cloudflare 写入。
- cron、DNS 快照、同步报告、PassWall 配置和 Xray PID/监听在部署前后保持不变。

## 测试

- Bash 语法检查通过。
- PowerShell 部署器语法检查通过。
- Sidecar 自动同步定向测试通过。
- 全项目回归和 Sidecar 测试通过。
- VM36 BusyBox 隔离测试通过。
- 部署后固定链路只读验收通过。

Windows Git Bash 仍因缺少 Linux 原生 `flock` 跳过真实锁竞争测试；该限制不影响 VM36 生产锁后验，真实锁测试应继续由 Linux/Ubuntu CI 执行。

## 后续

保持自然周期运行。不要为了填充主槽资格而降低门槛、补造历史、手工同步或手工改写五槽。下一周期只需确认新失败事件若发生时是否带有 `reason=` 原因码，以及主槽三日基线是否自然形成。
