# CFIP 优选 IP 运行审计与日历连续资格修复

日期：2026-11-30（Asia/Shanghai）

## 结论

已修复并部署路由候选资格统计中的日历连续性缺陷。变更限定在 `router-candidate-gate.sh`、对应回归测试和部署器；没有手工启动测速或同步，没有修改 Cloudflare、DNS 五槽、cron、PassWall 或服务状态。

生产脚本 SHA256：

```text
router-candidate-gate.sh 9bf42ab79245c8f6058cfc508bb4d75884ca54dc638477e2874f369bad2e1b4c
```

VM36 root-only 回滚备份：

```text
/root/openwrt-backup/cfip-router-calendar-fix-20261130-161843-22990
```

## 发现与修复

旧逻辑按历史文件中的记录顺序推进连续天数，未验证相邻通过日期是否真的是相邻日历日。因此乱序历史可能错误影响资格，缺失自然日也可能未被可靠识别。测试夹具还使用 GNU `date -d`，不能在 VM36 BusyBox 环境运行。

修复后按真实公历日计算日序，先验证日期格式和年月日边界，再从最新合格日向前逐日核对连续通过天数；缺少任一日期即中断连续资格。闰年按公历规则处理。测试夹具改为固定日期，不再依赖 GNU 日期扩展。

新增或强化的回归场景覆盖：重复使用同一导出时间不能累计多日资格、失败日中断、缺失日期中断并可在补齐后恢复、闰日有效、非闰年 2 月 29 日/4 月 31 日/年份 0000 无效，以及主槽基线的连续日资格。

## 部署及生产后验

- 先通过 `.140` 上既有受保护维护入口执行 VM36 BusyBox 隔离测试，再原子部署单个生产脚本；部署器保留 root-only 旧文件备份并在后验失败时恢复。
- 部署后哈希与目标文件一致；PassWall/Xray PID 和四监听未变，PassWall 配置及 cron 哈希未变，最新同步报告和 DNS 快照未变。
- 未重启 PassWall、Xray、DNS、Sidecar、Docker 或 VM；未手动运行同步；Cloudflare 写入数为 0。
- `.110` 最近一次自然 Sidecar 报告成功，定时器 active/enabled，导出 3 个候选；必要容器 healthy，Ollama idle，无 Xray 残留或瞬时 CFIP 容器。
- VM36 自然同步状态为 `awaiting_primary_baseline`：当前缺少该候选的连续三日同路径主槽基线，因此没有主槽更新。这是设计门控结果，不是任务失败，也未触发 Cloudflare 写入。
- 主槽自动晋升开关当前读数为 `1`，本次未修改。由于基线未满足，当前候选不会因此直接晋升；达到连续资格后仍需满足既有质量、改善幅度、去重和单记录更新门控。
- 唯一自然同步 cron 为 `04:35`，旧 `06:30` cron 不存在；四把项目锁空闲。PassWall 一个有效 Xray 进程承载 `1070`、`1041`、`11400`、`15353`；VM36 代理默认及 SOCKS 路径 Google/YouTube 验收均为 HTTP `204`。
- 五个 DNS 槽在 VM36、本地网关和 `1.1.1.1` 的解析一致，当前没有重复槽。
- `.110` 宿主机直连 Google/YouTube 为 HTTP `000`，属于已知直连出口限制；不能据此推断 VM36 代理故障。

## 测试

通过：

- `tests/test-router-candidate-gate.sh` 目标测试；
- `tests/run-all-regression-tests.sh` 全项目回归，包含路由候选、Sidecar 计划和 Sidecar 测试；
- VM36 BusyBox 隔离测试；
- `git diff --check`。

Windows Git Bash 不提供 Linux 真实 `flock`。因此本机完整回归明确跳过锁竞争测试；该结果不代表真实锁语义通过。仓库的 Ubuntu GitHub Actions 工作流会以 `CFIP_REQUIRE_REAL_FLOCK=1` 运行严格锁测试及全套回归。

## 未改动与后续

- 未改 Cloudflare、五槽 DNS、候选门槛、订阅、PassWall、cron 或定时器；未补跑历史任务。
- 保持自然周期运行。后续资格只能由不同日的真实隔离测量形成；不要为制造候选或消除 `awaiting_primary_baseline` 人工补历史、降门槛或手动同步。
- 本报告记录代码与生产后验；GitHub 提交和远端 CI 结果以本次收口后的提交/工作流状态为准。
