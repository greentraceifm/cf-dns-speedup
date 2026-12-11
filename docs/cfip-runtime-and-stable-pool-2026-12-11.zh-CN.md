# CFIP 生产验收和稳定替补核验

2026-12-11，北京时间 12:57 完成 VM36 后验。状态为 **PARTIAL**。VM36 修复和 `.140` 调用器已部署，`.110` 的首次读取器发布授权仍待管理员控制台执行。

## 自然周期与出口

| 项目 | 当天实测 |
| --- | --- |
| `.110` Sidecar | 定时器 active/enabled，上次 success，当前 inactive。Sub2API、PostgreSQL、Redis 均 healthy。自然观察 12 个不同 IP，正式导出 3 行。 |
| 备用供给 | 03:46:20 出口文件为 15 列表头、0 行。对应周期日志包含一次完成事件。12 个 IP 的双轮最低速全部 ≥3.5 MiB/s，落入 2.0 至低于 3.5 档的为 0。12 条日志的综合状态均为 low。原始 CSV 和逐轮字节文件对维护账号不可读，直连扫描行数及双轮完整字节通过数为 unknown。 |
| `.110` 到 VM36 | VM36 正式读取成功，14 列、3 行。相同机器和身份调用备用读取器返回 1。VM36 的备用导入开关未设置。 |
| 自动同步 | 04:36:28 成功，仅更新 auto3 为 172.67.74.75。唯一同步 cron 为 04:35。 |
| 实际出口 | 通过运行配置映射到 auto.greentraceifm.top，真实 SOCKS 路径完整下载 20 MiB 用时 4.633417 秒，HTTP 200，4.32 MiB/s。此前另一时段 Cloudflare 5 MiB 为 1.97 MiB/s，OVH 1 MiB 为 0.25 MiB/s。各目标及大小不同，瓶颈位置及 X App 视频恢复情况仍待验证。 |

五槽依次为 `162.159.237.251`、`104.26.1.38`、`104.17.129.81`、`172.67.74.75`、`104.17.131.246`。VM36、本地网关和 1.1.1.1 三路 DNS 一致。部署前后 Xray PID、四个监听、PassWall 配置、cron、同步历史和最新报告、观察历史及冠军池一致。四把项目锁在任务结束后全部释放，Google 和 YouTube 的默认及 SOCKS 四项探测均为 204。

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

## 生产发布与回滚位置

| 目标 | 结果 |
| --- | --- |
| `.140` | 调用器 SHA256 `66d9cc8803f72b00a576e1426afa0eba2c9f3a1acf3dd60d4f384423066ae276`。固定入口返回 UID 0，自检通过。备份为 `~/.openclaw/tools/cfip-110-maintenance-on-openclaw.sh.pre-20261211-yqORYFpb`。 |
| VM36 | 主脚本 SHA256 `2684b490d8f2bdad49d633eb9fd159fff44b4b87a8ba603c8de0f1b7b8c43e6c`，观察器 `cb3742b581960cb13d555869b3c863a01edc57139ff19a9db684f90c4f584a4b`。备份目录 `/root/openwrt-backup/cfip-stable-reader-review-XXcKACco`，含原文件及原摘要。 |
| `.110` | 线上 dispatcher SHA256 `650d5a5f1a8ab5ff11db5a085a692ab136d0bd0f27bc9a8deadcdb9c9c6f0fc8`，现有命令无 `deploy-reader`。未取得独立管理员控制台。 |

## 一次性管理员步骤

在 `.110` 已登录的 `root@ollama-server` 控制台粘贴下列命令。固定发布件已下载并独立核验过摘要。`upgrade-channel` 识别原有 dispatcher、备份并替换单个文件，随后通过真实受限账号自检。出现 `CFIP_ROOT_CHANNEL_UPGRADE=PASS` 后，维护端即可接手。

```bash
f=/root/cfip-reader-channel-329a1fb.sh
curl -qfsS --proto '=https' --connect-timeout 8 --max-time 60 https://raw.githubusercontent.com/greentraceifm/cf-dns-speedup/329a1fb1fe4d0121848bc084ff2c5aee5d54c643/tools/cfip-110-root-maintenance-bootstrap.sh -o "$f" && echo "a63bc272f4bbe8be3ebc32bf922131c26d064767c86bcc459abf833bc9c9612a  $f" | sha256sum -c - && bash "$f" upgrade-channel
```

维护端随后依次验证 `-Status` 中的 `CFIP_ROOT_CHANNEL_DEPLOY_READER=supported`，执行 `-DeployReader`，从 VM36 验证正式及备用各自的表头、内容和时间。空表没有逐行导出时戳，应与同一周期的文件时间和日志交叉验证。通过后再独立启用观察导入，检查下一自然周期。

## 后续优化顺序

1. 恢复可读的备用导出，区分 `no_candidates`、读取失败及过期。按每周期记录发现数、代理实测数、双轮完整数、备用区间数和未占槽数。
2. 优先验证尚未占槽的隔离候选。设计不会改变生产出站的验证路径，先证明它与真实 PassWall 链路可比，并记录候选 IP、路径、任务来源、HTTP、完整字节和有效期。在可比性得到证实前维持独立资格，不将其标为真实出口历史。
3. 对多日已留存的扫描 CSV 离线回放固定预算的轮换抽样，比较每个新增未占槽合格 IP 所需的探测量和字节数。有增益后再考虑扩大生产发现面。当前主槽 6.5 MiB/s、稳定替补数量 3 和备用观察下限 2.0 MiB/s 维持既有值。
