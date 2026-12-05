# CFIP 吞吐观察与应急备用池阶段 A 收口（2026-12-05）

## 最终结论

状态：`PARTIAL`。VM36 接收端阶段 A 已部署且后验通过；Sidecar `.110` 备用导出端未部署，VM36 备用导入保持关闭。不得称为完整备用池链路已上线。

## 已完成

- 完成当前真实 PassWall SOCKS 路径低吞吐审计：Cloudflare 10 MiB 下载约 `1.08 MiB/s`，OVH 10 MiB 下载约 `0.31 MiB/s`。两个不同目标低速更支持 PassWall 上游/代理路径退化，不足以证明 DNS 是根因；没有 X 视频真实分段 URL 证据。
- 保持生产候选门槛不变：观察最低 `3.5 MiB/s`，优秀标志 `6.5 MiB/s`。
- 新增独立 reserve 观察协议，范围 `[2.0, 3.5) MiB/s`、最多 12 个候选、连续三日后只标记 `awaiting_passwall_gate`。它不得直接进入稳定池、竞争槽或 Cloudflare。
- 加固 reserve 导出校验、三日资格时间窗口、坏批次原子拒绝、当前 Cloudflare 活动槽排除及只读失败关闭。
- VM36 阶段 A 替换并部署以下脚本：
  - `cf-dns-speedup.sh`: `ff135c70018cfcc4d4687570184771e607fc77eda7f34906fa1caf610709d15a`
  - `router-candidate-gate.sh`: `70c22067c456abcb9f659625b1012cd68cbdff086b74661fa700cb7bb926793b`
  - `sidecar-auto-sync.sh`: `00f3b9258f6c90e0d74345ab2d4ff6115fa493f4709f3b715b887db6a0eb5f4e`
- VM36 回滚备份：`/root/openwrt-backup/cfip-throughput-reserve-phase-a-20261205-103626`。
- `CFIP_AUTO_SYNC_RESERVE_ENABLED=0`。未执行 Cloudflare 写入、DNS 五槽修改、cron 修改或服务重启。
- VM36 后验通过：04:35 唯一 cron、锁空闲、一个 Xray 与 1070/1041/11400/15353 四监听、五槽三路 DNS 一致、Google/YouTube 默认与 SOCKS HTTP 204。
- `.110` Sidecar 最近任务与 timer 正常，三个必要 Docker 容器 healthy；`.110` 直连 Google/YouTube HTTP 000 属于其出口限制，不能作为 VM36 代理故障证据。

## 未完成阻塞

`.140` 当前只提供 `.110` root-owned 固定只读审计入口，没有受限 Sidecar 部署或 reserve TSV 导出命令。本次没有绕过维护白名单，也没有使用任意 root shell。

因此 `.110` 未安装备用导出器，VM36 自动同步也没有接收到 reserve TSV；自然周期不会积累备用历史，三日备用资格无法形成。VM36 的受限 SSH 身份还需一个只输出 reserve TSV 的固定只读命令，并在 `04:35` 现有同步流程中安全拉取/导入；不得新增 cron、触发 DNS/Cloudflare 写入或影响正式导出。

后续必须先通过安全审核，建立 `.110` root-owned、最小权限、格式/大小受限、可回滚的部署与导出入口，再独立部署验证。保持 VM36 reserve 开关为 `0`，直到 `.110` 自然导出、VM36 导入、锁和错误隔离均通过验收。

## 测试与限制

- `tests/run-all-regression-tests.sh`：Git for Windows Bash 下通过，输出 `all project regression tests passed`。
- Sidecar、备用状态、reserve 同步集成、真实 PassWall 路径、路由候选门控和 canary 计划测试通过。
- 两项真实 `flock` 锁竞争测试在 Windows Git Bash 按设计跳过；本次部署准备阶段在 VM36 Linux 上已通过真实 `flock` 锁竞争测试。GitHub Actions Linux workflow 仍应执行仓库 CI。
- 首次调用 Windows `bash.exe` 被系统转发到未启用的 WSL，因此那次调用失败；随后明确调用 Git for Windows Bash 的完整套件通过。

## 变更边界

没有手动启动 Sidecar、自然同步、scan、canary 或测速；没有停止/重启 PassWall、Sidecar、Docker、Ollama、DNS 或 VM；没有改 Cloudflare、DNS 槽位、门槛、订阅、路由、防火墙、cron、timer 或凭据。
