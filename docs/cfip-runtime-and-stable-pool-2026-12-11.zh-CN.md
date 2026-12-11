# CFIP 生产验收和稳定替补核验

本报告创建于 2026-12-11，续验采样跨至北京时间 2026-12-12 01:00 至 01:05。状态为 **PARTIAL**。VM36 修复、`.140` 调用器和 `.110` 备用读取器已核验，VM36 备用观察导入已启用。真实 PassWall 路径稳定替补仍为 0，新增发布清理加固代码仍待部署。

## 自然周期与出口

| 项目 | 当天实测 |
| --- | --- |
| `.110` Sidecar | 定时器 active/enabled，上次 success，当前 inactive。Sub2API、PostgreSQL、Redis 均 healthy。自然观察 12 个不同 IP，正式导出 3 行。 |
| 备用供给 | 03:46:20 出口文件为 15 列表头、0 行。对应周期日志包含一次完成事件。12 个 IP 的双轮最低速全部 ≥3.5 MiB/s，落入 2.0 至低于 3.5 档的为 0。12 条日志的综合状态均为 low。原始 CSV 和逐轮字节文件对维护账号不可读，直连扫描行数及双轮完整字节通过数为 unknown。 |
| `.110` 到 VM36 | 续验中两路读取退出码均为 0。正式导出 559 字节、14 列、3 行，备用导出 155 字节、15 列、0 行。VM36 的 `CFIP_AUTO_SYNC_RESERVE_ENABLED=1` 已设置。 |
| 自动同步 | 04:36:28 成功，仅更新 auto3 为 172.67.74.75。唯一同步 cron 为 04:35。 |
| 实际出口 | 通过运行配置映射到 auto.greentraceifm.top，真实 SOCKS 路径完整下载 20 MiB 用时 4.633417 秒，HTTP 200，4.32 MiB/s。此前另一时段 Cloudflare 5 MiB 为 1.97 MiB/s，OVH 1 MiB 为 0.25 MiB/s。各目标及大小不同，瓶颈位置及 X App 视频恢复情况仍待验证。 |

五槽依次为 `162.159.237.251`、`104.26.1.38`、`104.17.129.81`、`172.67.74.75`、`104.17.131.246`。VM36、本地网关和 1.1.1.1 三路 DNS 一致。部署前后 Xray PID、四个监听、PassWall 配置、cron、同步历史和最新报告、观察历史及冠军池一致。四把项目锁在任务结束后全部释放，Google 和 YouTube 的默认及 SOCKS 四项探测均为 204。

本轮 `.110` 审计仍显示 Sidecar `Result=success`、`ExecMainStatus=0`，服务空闲，timer `active/enabled`。三个业务容器 healthy，Xray 残留、瞬时容器、`cfip-direct` 附着均为 0，Ollama 加载模型数为 0。`.110` 直连 Google/YouTube 本次连接重置，与 VM36 默认及 SOCKS 四项 204 分别记录。

## 稳定替补为何为零

VM36 实际运行 `bash ./cf-dns-speedup.sh passwall-stable-pool-audit`。10 条冠军记录中有 9 个通过初步排除和占槽检查，这 9 个全部因冠军记录过期淘汰。真实 PassWall 历史涵盖 14 个 IP，14 个的最新记录全部过期。冠军池最后更新时间为 7 月 29 日 10:30:32，真实出口历史最后记录为同日 09:05:03。目前认可的真实路径稳定替补为 **0**。

隔离 Xray 竞争池有两个候选，连续 4 日最低速度分别为 4.25 和 4.22 MiB/s。其中 4.22 的 IP 已占 auto3。两个候选均不能凭隔离测速获得主槽真实路径资格。降低合格数要求或增加扫描量，都不能补齐现有记录的时效与路径证据。

## 修复与评审

- 复现了“7 月退化记录加上 12 月新鲜替补可触发更新”。修复后，该用例返回 `skip_not_degraded`。稳定池仅统计新鲜、唯一、未占槽并通过既有门控的候选。诊断可独立运行，无需触发同步或发布历史报告。
- 11 月 29 日观察任务的原始标准输出指向空的 UCI `tcp_node`。旧日志只收集标准错误。本轮从正常检查命令验证了运行配置回退。失败日志现在保留非零退出码和节点映射原因。
- 实际节点测速验证 TLS、curl 退出码及已知请求长度。DNS 多答案或空答案时，观察器不为某个 IP 记功。
- 发布清单使用独立固定 SHA256，读取器仅允许已知版本间原子替换。已测共享锁、服务忙、摘要错误、坏导出、回滚、重复执行。隔离容器用真实 `visudo` 和 `sudo` 验证固定入口为 UID 0，额外参数和其他命令均被拒绝。
- 三项独立工程复核覆盖迁移边界、发布回滚和候选证据。旧观察 cron 已有意停用。原观察时段用于审核历史连续性，每时段最多记一次；历史数据缺少来源字段，时段内手工观测可能计入。没有恢复旧 cron。
- 代码发布版本 `329a1fb1fe4d0121848bc084ff2c5aee5d54c643`。GitHub Actions `48716496805` 全部通过。此前两次 CI 揭示宿主机生成的测试样本在容器中的访问和所有权问题，已在测试夹具修复。
- 续验提交 `c7a7bd3792ca74027fe54e0850e71016ab5ebffd` 修正 EXIT 清理状态、备份内容与元数据核验、部分备份清理及回滚结果传播。GitHub Actions `48830054248` 全绿，覆盖完整回归、原生 `flock`、嵌套锁桥、隔离 reader/channel 升级和真实 sudo。独立工程复核通过了该代码及本轮观察开关启用方案。清理单独失败时，目标文件可能已是新版本且返回非零，重试前须核验实际摘要和备份。备份删除失败、dispatcher 回滚复制失败仍有额外测试覆盖空间。

## 生产发布与回滚位置

| 目标 | 结果 |
| --- | --- |
| `.140` | 调用器 SHA256 `66d9cc8803f72b00a576e1426afa0eba2c9f3a1acf3dd60d4f384423066ae276`。固定入口返回 UID 0，自检通过。备份为 `~/.openclaw/tools/cfip-110-maintenance-on-openclaw.sh.pre-20261211-yqORYFpb`。 |
| VM36 | 主脚本 SHA256 `2684b490d8f2bdad49d633eb9fd159fff44b4b87a8ba603c8de0f1b7b8c43e6c`，观察器 `cb3742b581960cb13d555869b3c863a01edc57139ff19a9db684f90c4f584a4b`。备份目录 `/root/openwrt-backup/cfip-stable-reader-review-XXcKACco`，含原文件及原摘要。 |
| `.110` | 管理员已完成 `329a1fb` 通道升级，备份 `/var/backups/cfip-root-maintenance/upgrade-F7DmSif7`。线上 dispatcher SHA256 `4eddd599a6748aef5e64bf3974bcf2128b699cdb650e46deb8547ed73c529293`，支持 `deploy-reader`，状态 UID 0，自检 PASS。 |
| VM36 观察导入 | 2026-12-12 01:00:31 设置 `CFIP_AUTO_SYNC_RESERVE_ENABLED=1`，备份 `/root/openwrt-backup/cfip-reserve-import-XXnhBMkN`。配置维持 root:root、0600，语法通过，除新增开关外配置内容核对一致。 |

## 读取器续验结果

此前“一次性管理员升级待执行”状态已由用户提供的成功控制台输出和后续固定入口实测更新。维护端已执行以下既有命令。

```powershell
.\tools\Invoke-Cfip110RootMaintenance.ps1 -Status
.\tools\Invoke-Cfip110RootMaintenance.ps1 -SelfTest
.\tools\Invoke-Cfip110RootMaintenance.ps1 -DeployReader
```

读取器命令返回 `CFIP_READER_DEPLOY=already_current`，发布版本 `21864781e990ab2c40d56afcc4e48fd4a08e6a21`，读取器摘要 `684eda232072d3679dc88f43d23bae775289142bb7b9172e42d8ddfffd8b2a59`。该结果证明批准文件已在位，首次安装时点及首次读取器备份目录仍为 unknown。

从 VM36 以原导出身份分别读取后，正式内容摘要为 `e06de69ac5807b9371979a6c89abce559ded399f59615417188aa78d6865c0a9`，备用内容摘要为 `4b322556336266dc6eeef811a12855878bac68381232381779f9b9c4a87b58b9`。备用空表可正常读取，表示当前没有备用候选。

导出文件已知时间为 2026-12-10 19:46:20 UTC，即 12 月 11 日 03:46:20 北京时间。续验时距该时点已超过 21 小时，下一次导入仍须遵守 21600 秒逐行新鲜度门控。空表没有候选行时间戳。维护账号不能独立读取 `.110` 的 root 配置与运行锁，本轮没有新增这两项独立证明。

## 观察导入启用与后验

变更先取得同步、主项目、候选 gate 和 PassWall 观察四把非阻塞锁，再备份配置并以同目录原子替换新增一个开关。前后快照覆盖 Xray PID 和监听、PassWall 配置、cron、生产脚本、配置、同步报告与历史、冠军池和观察历史，核对一致。Xray PID 保持 `27791`，四监听正常，变更前后默认及 SOCKS HTTP 四项均为 204。任务结束后四锁释放。

备用导入沿用唯一 04:35 自然同步任务。空表应记录 `no_candidates`，读取失败应记录明确跳过原因。观察池最高状态仍为 `awaiting_passwall_gate`，其资格与主槽真实路径资格分别保留。

续验曾因 SSH 消耗标准输入导致诊断脚本截断，改为远端 SSH 显式 `</dev/null` 后重新取得两路读取及运行状态。VM36 的 Dropbear 不接受 OpenSSH 的 `-n`，维护手册已记录兼容调用。五槽复验中 `auto4` 的一次 1.1.1.1 查询未取得答案，随后该上游连续三次均返回 `104.17.131.246`，保留为本轮查询异常。

## 尚未完成

1. 加固代码已提交且 CI 通过，生成的新 dispatcher 摘要为 `ed4a6ea9ad42f354a176f65b0c7fc8748d038e49b4bcb3d22598574428fd3587`。线上仍为 `4eddd599...529293`。当前固定命令支持状态、自检、Sidecar 和 reader 发布，尚无 dispatcher 自升级命令。控制台接管在浏览器 URL 允许性校验处停止，未能完成该加固版本的控制台发布。
2. 真实路径稳定替补为 0，冠军与实际路径观察历史停在 7 月。下一阶段须恢复新鲜路径证据并评估发现预算，单独定义与生产 PassWall 可比的候选验证路径。
3. 备用观察开关已启用，首次自然周期导入结果尚待验收。本轮没有补跑任务，也没有形成新鲜备用候选。

## 后续优化顺序

1. 在下一自然周期核验已恢复的备用导出及已启用的观察导入，区分 `no_candidates`、读取失败及过期。按每周期记录发现数、代理实测数、双轮完整数、备用区间数和未占槽数。
2. 优先验证尚未占槽的隔离候选。设计不会改变生产出站的验证路径，先证明它与真实 PassWall 链路可比，并记录候选 IP、路径、任务来源、HTTP、完整字节和有效期。在可比性得到证实前维持独立资格，不将其标为真实出口历史。
3. 对多日已留存的扫描 CSV 离线回放固定预算的轮换抽样，比较每个新增未占槽合格 IP 所需的探测量和字节数。有增益后再考虑扩大生产发现面。当前主槽 6.5 MiB/s、稳定替补数量 3 和备用观察下限 2.0 MiB/s 维持既有值。

## 文档与记忆同步

Notion 页面 `CFIP .110 受限维护通道与项目验收` 已追加本轮结果，页面 ID 为 `430e3468-562d-81eb-aa78-f6cbc23ed5f6`，标记为 `CFIP-CLOSURE-20261211-C7A7BD3-RESERVE-IMPORT`。返回 `ok=true`、`appended=true`、`marker_found=true`、`append_outcome=verified`，写后分页读取共 51 个区块。

本机 `openclaw-notion-sync` 工具此前将 `.140` 到 Notion API 的间歇连接失败表现为空 MCP 错误。本轮在该本机工具加入严格 SSH 参数、API 错误及分页校验、最多三次合格读取重试、单次追加发送与写后回读。49 个 Node 用例和 42 个 Python 断言通过，实际追加及回读也通过。工具变更位于本机技能目录，CFIP 仓库内的生产脚本版本见上文。

本机记忆为 `C:\Users\Leopold\.codex\memories\cfip-runtime-and-stable-pool-2026-12-11.md`，OpenClaw 对应文件为 `/home/ubuntu/.openclaw/workspace/memory/cfip-runtime-and-stable-pool-2026-12-11.md`。历史主体保留，当前事实追加到“跨日续验”及“最终同步与验收”章节。同步采用暂存后原子替换，并核对两端 SHA256。总体状态继续使用 `PARTIAL`，待办仍为加固 dispatcher 部署、新鲜真实路径稳定替补及首次自然周期验收。
