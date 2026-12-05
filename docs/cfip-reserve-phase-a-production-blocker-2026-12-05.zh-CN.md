# CFIP 应急备用池阶段 A 生产验证记录（2026-12-05）

## 结论

当前状态：`PARTIAL_VM36_RECEIVER_DEPLOYED_SIDECAR_BLOCKED`。

本记录最初形成时，生产部署被 `.110` 缺少受限部署/导出入口阻塞。随后用户授权了最小阶段 A 部署：VM36 接收端脚本已安全部署并通过后验，但 `.110` 导出端尚未部署，VM36 备用导入开关仍为 `0`。因此备用候选不会进入自动周期，备用池资格也不会自然累积；完整备用池链路仍未打通。

不得将本阶段描述为完整生产链路已部署或备用池已启用。

## 本地验证

- `tests/run-all-regression-tests.sh`：通过，输出 `all project regression tests passed`。
- `sidecar/tests/run-tests.sh`：通过。
- 应急备用池、PassWall 路径审计和 router candidate gate 专项测试：通过。
- 相关 Bash/Python 语法和 `git diff --check`：通过。
- Windows Git Bash 缺少真实 Linux `flock`，锁竞争测试按设计跳过；真实竞争语义仍须由 Linux CI 验证。
- 修正了 router gate 测试断言：允许其新增的 Cloudflare 只读 GET，并仅拦截显式 DNS 写请求/PassWall 配置变更。专项测试复跑通过。

## 生产只读证据

通过本机 -> `.140` 固定维护入口取得，VM36 只读审计时间为 2026-12-05 09:18 CST：

- `.110`：固定审计返回 Sidecar `SERVICE=success`，service 当前 inactive（一次性任务已退出），timer active/enabled；报告 5 行，正式导出 3 行。该审计没有给出报告时间戳，因此不据此断言它属于 2026-12-05 当天自然周期；无 Xray 残留、无瞬时 CFIP 容器；Sub2API、PostgreSQL、Redis 均 healthy。
- `.110` 直连 Google/YouTube 此次均为 HTTP `000`（连接被重置）。这不是 VM36 代理路径结果，也不能单独判定 CFIP 故障；本轮未改网络或服务。
- VM36 最近自然同步为 `awaiting_safe_competition_transition`，原因是合格竞争候选已出现在五槽中；没有记录变更。
- VM36 唯一 CFIP cron 为 `04:35`，项目锁空闲；一个 PassWall Xray 进程及 `1070/1041/11400/15353` 监听正常。
- `auto..auto4` 在 VM36、网关和 `1.1.1.1` 三路答案逐槽一致；默认及 SOCKS 的 Google/YouTube 均 HTTP `204`；无 CFIP 残留进程。
- 只读审计显示 `CFIP_AUTO_SYNC_APPLY=1` 和 `CFIP_AUTO_SYNC_PRIMARY_PROMOTION_APPLY=1`。这是已有生产配置，本轮未更改；当前同步因安全门控未写 DNS。

## 尚未打通的链路

1. VM36 `sidecar-auto-sync.sh` 当前只调用受限远端命令 `read-cfip-export`，并导入正式候选文件；没有拉取 `reserve-candidates.latest.tsv` 的步骤。
2. VM36 现有 `emergency-reserve` 与 `reserve-canary` 是独立命令，未被现有 `04:35` 自然周期调用。因此本地备用池历史不会自行累积，三日资格不会自然形成。
3. `.110` 现有固定维护入口只提供 root-owned 只读审计。本轮没有发现可部署 Sidecar 文件或更新受限导出命令的 root-owned allowlisted 工具。
4. Sidecar 示例配置中的 `SIDECAR_RESERVE_ENABLED=0` 是默认值；实际生产配置未读取或更改，不能声称备用观察已启用。

因此，单独把 VM36 消费脚本部署上去会形成未连接的消费者；单独部署 Sidecar 导出器也不会让 VM36 自动收到文件。不得这样做来满足形式上的部署要求。

## 生产变更与后续门槛

阶段 A 部署后验时间：2026-12-05 10:40 CST。VM36 仅替换三个兼容接收端脚本，并建立 root-only 回滚备份；未改 `.110`、DNS/Cloudflare、PassWall 配置、cron、凭据、配置开关或服务，也没有手动启动 Sidecar、同步、测速或 canary。

- `cf-dns-speedup.sh` SHA256：`ff135c70018cfcc4d4687570184771e607fc77eda7f34906fa1caf610709d15a`
- `router-candidate-gate.sh` SHA256：`70c22067c456abcb9f659625b1012cd68cbdff086b74661fa700cb7bb926793b`
- `sidecar-auto-sync.sh` SHA256：`00f3b9258f6c90e0d74345ab2d4ff6115fa493f4709f3b715b887db6a0eb5f4e`
- root-only 回滚目录：`/root/openwrt-backup/cfip-throughput-reserve-phase-a-20261205-103626`
- `CFIP_AUTO_SYNC_RESERVE_ENABLED=0`，未启用备用观察或备用导入。
- 后验：唯一 `04:35` cron、项目锁、PassWall 单 Xray 与四监听、五槽三路 DNS、Google/YouTube 默认和 SOCKS HTTP `204` 均通过；Cloudflare 无写入。

以上为 2026-12-05 阶段 A 后验，不代表新的自然 Sidecar 周期或备用导出已验证。

继续实施前需要完成并评审以下最小安全集成：

1. 在现有 `.140 -> .110` 维护链路上提供 root-owned、最小权限、可回滚的 Sidecar 部署入口；不得用任意 root shell 替代。
2. 为 VM36 专用受限 SSH 身份增加一个只输出 reserve TSV 的固定只读命令，严格限制路径、大小、格式和主机密钥；不改变现有正式导出命令。
3. 将 reserve 文件拉取及 `emergency-reserve` 导入接入现有 `04:35` 任务，使用隔离错误记录，不增加 cron，不触发 Cloudflare 写入，也不把备用候选送入生产槽。
4. 补充导出缺失、陈旧、畸形、SSH 失败、只读 Cloudflare 失败、锁竞争和主同步不受影响的回归测试；Linux CI 通过真实 `flock` 后，再用受保护工具分阶段部署和验收。

在这些条件满足前保持现状。用户授权不替代 `.110` 缺失的受保护部署能力，也不构成绕过既有维护入口的许可。下一步需先审核并建立 `.110` 最小权限、root-owned、可回滚的 Sidecar 部署与只读 reserve 导出入口，再按新 Action Gate 单独部署；在此之前不得开启 VM36 备用导入开关。
