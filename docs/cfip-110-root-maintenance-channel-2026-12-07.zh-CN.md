# `.110` CFIP 固定维护手册

维护路径为本机 → `192.168.1.140` OpenClaw → `192.168.1.110`。自然采集与 VM36 导入另走已有生产链路。

## 2026-12-13 生产 v2 签名升级已验收

正式签名清单经 PR #3 合并至 `24492fe`，三文件清单经 PR #4 合并至 `1875673`。固定源版本为 `8ef95eeea7af3cfbd30c65b2d4a49c915eb7d82f`。发布器自检通过，`CFIP_CHANNEL_VERSION=2`，未决事务为零。文件名保留 `cfip-root-maintenance-v1`，核对版本时使用状态输出。

| 对象 | SHA256 | 备份 |
|---|---|---|
| `.110` 发布器 | `f9d54e0a9bda4e5d08ff322d45520701fe6bfc4c4b82fa00fbbb297d2586664a` | `/var/backups/cfip-root-maintenance/channel-5tnbyvle` |
| `.140` 调用端 | `54fdb1b5ed828e2f6dd390fd2db076e7390920395da7a99a490a2d648c9589b8` | `/home/ubuntu/.openclaw/tools/cfip-110-client-R5WMsgpb/previous` |
| `.110` 库存模块 | `358f60e578b0c100be5e70733c38fc130c08c5034b4c1b636ee041c3bffcba99` | `/var/backups/cfip-root-maintenance/deploy-cmsEEuAk` |

Windows PowerShell 中，给 `ssh-keygen -Y sign` 传入清单文件名时，签名写到同目录的 `approved-channel.txt.sig`。不要追加 `> "$sig"`，这会创建或截断另一个文件。若已经发生，请保留签名原件，按工具输出的路径核对清单原文和非空签名，经正式公钥和专用命名空间验签后按字节复制，复核提交文件与原件摘要。此次签名为 314 字节，大小仅用于排错。

### 管理员首次引导记录（历史 v1）

管理员已完成一次性登记和升级。线上 v1 对应 `10b3f1443348b242bc1eed918857bc3b41883f2f`，入口摘要 `d58633c53d14948043051f3faffda0a3e27c18b85574c2608890d534f1a45af3`，备份 `/var/backups/cfip-root-maintenance/upgrade-ai8NQOBq`。信任文件与本机登记公钥匹配，未决事务为零。下次直接执行后续发布流程，无需再登记。

`.140` 调用端 v1 摘要 `02ce5a660233ad955b9740301f0c81c4238e36139d4bbba9f78b21c930b71569`。替换后的检查段曾报告 `unexpected end of file`，独立重连复核了文件、备份、权限、语法和两端状态、自检。原件在 `/home/ubuntu/.openclaw/tools/cfip-110-client-rtqnorpt/previous`。

### 库存操作（v2 已启用影子库存，待自然交付）

1. 验收 v1 到 v2 的生产签名升级及 `.140` 调用端后，确认 `CFIP_ROOT_CHANNEL_READ_INVENTORY=supported`。单独审核 `approved-release.txt` 的四行内容，在原三行后加入同一提交的 `cfip_inventory.py` 摘要及文件名。用 `-DeploySidecar` 发布并核对三份文件摘要和备份。
2. 保持原应急导出启用，使用默认目录。`-EnableInventory` 仅创建 root 所有的空开关文件。显式 `SIDECAR_INVENTORY_SHADOW` 值优先，配置冲突时停止，避免误报已启用。`-DisableInventory` 只移除受管标记，即使模块缺失也可关闭。显式配置须单独核查。
3. 等待自然任务成功，六小时内用 `-ReadInventory` 取最新交付包。仅在开关有效、服务空闲且上次成功时读取，遇到锁忙或最新包异常不得回退。原始包按字节接收，禁止用 Windows PowerShell 文本重定向重编码。另取独立调度证据核对周期和来源。此入口仅供维护验收，生产调度不依赖 `.140`。

### 首次启用

1. 发布负责人单独保管 Ed25519 发布签名密钥，独立核对公钥的 SHA256 指纹。私钥留在签名端。禁止用 SSH 登录密钥充当发布签名密钥。签名权等同于发布特权代码的权限。
2. 在空闲窗口由管理员确认线上旧摘要、无并行发布、定时器正常，核对批准的 bootstrap 完整提交和文件摘要。通过既有管理员通道放置经核准的公钥 `/root/cfip-release.pub` 及脚本 `/root/cfip-110-root-maintenance-bootstrap.sh`。先运行 `--self-test`，再运行 `enroll-signer <独立取得的完整SHA256指纹>` 和 `upgrade-channel`。只升级现有入口，不重新执行 `install`。不改原有 SSH 授权和 sudoers。登记公钥独立生效，即使后续升级失败也应保留登记结果供核查。
3. `enroll-signer` 仅在管理员本地可用。信任文件 `/etc/cfip-sidecar/channel.allowed_signers` 固定为 root 所有、0600。已有公钥冲突时停止。撤销或轮换由独立管理员处理。重复登记相同公钥不改文件。
4. 记录 `CFIP_CHANNEL_BACKUP` 和 `CFIP_ROOT_CHANNEL_UPGRADE=PASS`。核对 `.140` 调用脚本的旧摘要并备份，再部署同一审核版本的调用脚本，属主 ubuntu，模式 0700。用 `-Status` 和 `-SelfTest` 复核版本、入口摘要、签名文件摘要、`UPGRADE_SIGNED=supported`、`SIGNERS=present`、`PENDING=0` 和原有四项功能。`present` 仅表明文件存在。首次正式签名升级需单独验收。

### 后续发布

1. 递增 `CHANNEL_VERSION`，审核变更和 Linux 回归，保留固定命令、恢复逻辑、事务格式及签名协议。使用两个完整提交号运行 `python3 tools/cfip_channel_manifest.py <当前版本提交> <目标提交> <新目录>/approved-channel.txt`。首版管理员引导无须签名清单。工具仅生成待审材料，不会批准或发布。
2. 核对五行 LF 文本中的协议 `cfip-110-channel-v1`、目标版本、40 位提交、线上入口 SHA256、目标入口 SHA256。后两项对应 `WRAPPER_BODY` 的原始字节。确认第四行与独立读取的线上值一致。签名负责人用 `ssh-keygen -Y sign -f <专用签名身份> -n cfip-110-channel-v1 <新目录>/approved-channel.txt` 对审核后的原文签名。清单和 `.sig` 通过发布审核后一并进入 `main/sidecar/`，签名文件不包含私钥。
3. 维护端调用 `tools/Invoke-Cfip110RootMaintenance.ps1 -UpgradeSigned`。仅接受预设来源和命令，不接受自定义 URL、提交、脚本、签名者或命令参数。该动作按需触发，不新增定时任务。升级和日常发布互斥，锁忙时等待自然任务结束。执行后独立读取状态并自检。`already_current` 表示相同版本和摘要已通过复核。
4. 本机制覆盖发布器本身。现有 Sidecar、读取器清单和对应发布权限仍需分别管理。固定 `main` 清单可能因缓存暂时不一致。签名验证失败时先核对原文及签名，禁止跳过验证。

### 异常恢复

`/var/backups/cfip-root-maintenance/` 保存 `channel.audit`、`channel-*/` 下的旧入口及签名材料和未完成事务 `channel.pending`。先核对日志与实际摘要。替换后验收失败时校验归属并恢复，恢复后再次从受限身份验证入口。遇到未决记录时，下一次 `-UpgradeSigned` 仅尝试恢复，不下载或继续发布。`rolled_back` 返回非零，重新发布需单独发起。`manual_review`、入口无法启动、签名信任异常、未知摘要或备份损坏时，保留现场，由管理员核实并恢复。禁止手工删除未决记录来继续发布。机器断电、发行密钥丢失及无法执行的入口仍可能需要管理员。

## 当前进度

2026-12-07，`.110` 备用观察安装器返回 `CFIP_RESERVE_INSTALL=PASS`、`CFIP_RESERVE_ENABLED=1`、退出码 0。已有只读入口实测返回 `SERVICE=success`、`SERVICE_STATUS=inactive` 和 timer `active/enabled`。

`.140` 当前固定调用脚本 SHA256 为 `66d9cc8803f72b00a576e1426afa0eba2c9f3a1acf3dd60d4f384423066ae276`，专用密钥留在该主机。2026-12-08 已由 `.110` root 控制台完成一次性注册，安装器返回 `CFIP_ROOT_CHANNEL_KEY=installed`、`CFIP_ROOT_CHANNEL_INSTALL=PASS`、`CFIP_ROOT_CHANNEL_RESTARTED=0`。12 月 11 日续验至 12 月 12 日凌晨再次实测 `CFIP_ROOT_CHANNEL=active`、`CFIP_ROOT_CHANNEL_UID=0` 和 `CFIP_ROOT_CHANNEL_SELFTEST=PASS`，并确认 `CFIP_ROOT_CHANNEL_DEPLOY_READER=supported`。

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

## 备用读取器发布

2026-12-10 复核时，线上入口仍使用 `650d5a5f1a8ab5ff11db5a085a692ab136d0bd0f27bc9a8deadcdb9c9c6f0fc8`，可执行 `status`、`self-test`、`deploy-sidecar`。`-Status` 返回 UID 0 表示该固定命令以 root 运行。升级后的入口会另外输出 `CFIP_ROOT_CHANNEL_DEPLOY_READER=supported`。

该段为历史状态。管理员已成功执行 `329a1fb1fe4d0121848bc084ff2c5aee5d54c643` 的 `upgrade-channel`，备份目录为 `/var/backups/cfip-root-maintenance/upgrade-F7DmSif7`。当前线上入口摘要为 `4eddd599a6748aef5e64bf3974bcf2128b699cdb650e46deb8547ed73c529293`。维护端执行 `-DeployReader` 返回 `already_current`，读取器批准版本为 `21864781e990ab2c40d56afcc4e48fd4a08e6a21`，摘要为 `684eda232072d3679dc88f43d23bae775289142bb7b9172e42d8ddfffd8b2a59`。后续日常读取器维护可直接复用固定命令。

1. 发布前核对维护包的完整提交、SHA256 和对应 Linux 回归结果。批准清单 `sidecar/approved-reader-release.txt` 的三行依次是读取器源文件所在提交、目标文件 SHA256 与文件名、允许替换的上一版 SHA256。入口内还固定校验清单摘要 `7da66a1af8722f399e0433264ec72d4ec567e2ed61ffb01e30f710f7b153ea67`；清单内容发生未经审核的变化时会在下载后立即拒绝，不会取得 Sidecar 锁或改写文件。发布清单属于生产发布权限，应按代码发布流程审核。
2. 首次扩展由 `.110` 已有管理员控制台对核验过摘要的 bootstrap 执行 `bash /root/cfip-110-root-maintenance-bootstrap.sh upgrade-channel`。这一步只替换分派脚本，保留 SSH 授权与 sudoers，执行 `status`、`self-test`。保存输出的备份路径和 `CFIP_ROOT_CHANNEL_UPGRADE=PASS`。在 `.140` 安装同一审核提交的 `tools/cfip-110-maintenance-on-openclaw.sh`，保留 `ubuntu:ubuntu`、模式 `0700` 和前一版备份。维护端再执行 `-Status` 和 `-SelfTest`。
3. 在自然任务结束后选空闲窗口发布。先确认 timer 为 `active/enabled`、Sidecar 空闲、上次自然采集成功，并避开北京时间 03:30 启动窗口及实际运行时段。维护端执行 `tools/Invoke-Cfip110RootMaintenance.ps1 -DeployReader`。命令在 `.110` 内部校验依赖与批准清单，共用 Sidecar 的运行锁，只原子替换 `/usr/local/libexec/cfip-sidecar/read-cfip-reserve-export`。遇到未知旧摘要、锁竞争或缺失导出，按错误返回处理。
4. 首次替换应返回 `CFIP_READER_DEPLOY=PASS`、备份目录和批准 SHA256。重复部署应返回 `already_current`。检查固定入口状态，以及 VM36 用既有导出身份读取正式和备用 TSV 的退出码、表头和摘要。备用表可只有 15 列表头，零行记为 `no_candidates`。自然报告时间及 `.110` 文件时间用于核对其新鲜度。
5. 替换后如后验失败，程序从 `CFIP_READER_ROLLBACK` 指出的备份恢复旧文件并核对字节、属主与模式。若出现 `ROLLBACK_FAILED`，暂停发布，由原管理员使用保留的备份恢复对应文件，再核对摘要和固定入口状态。恢复旧 wrapper 时使用 `CFIP_CHANNEL_BACKUP` 对应目录的 `wrapper`。已经验证过的 SSH 入口保留原授权。

固定入口升级一次后，后续同一读取器按第 1、3、4 步发布。VM36 的备用导入开关和真实路径候选资格分别验收。

## 续验及版本边界

2026-12-12 凌晨从 VM36 经既有生产身份读取，正式 TSV 为 14 列、3 行，备用 TSV 为 15 列、0 行，两路退出码均为 0。VM36 已启用 `CFIP_AUTO_SYNC_RESERVE_ENABLED=1`，备份 `/root/openwrt-backup/cfip-reserve-import-XXnhBMkN`，下一次 04:35 自然周期按既有门控导入观察数据。

VM36 使用 Dropbear SSH。在通过 `--stdin` 下发的维护脚本里读取远端导出时，为 SSH 显式附加 `</dev/null`，使其与脚本输入隔离。该客户端会忽略 OpenSSH 的 `-n`，应使用重定向。执行例子如下。

```sh
timeout 15 ssh -i /root/.ssh/cfip-sidecar-export \
  -o BatchMode=yes -o StrictHostKeyChecking=yes \
  ollama@192.168.1.110 read-cfip-reserve-export </dev/null
```

提交 `c7a7bd3792ca74027fe54e0850e71016ab5ebffd` 的备份与清理加固通过 Linux CI `48830054248`，生成入口摘要 `ed4a6ea9ad42f354a176f65b0c7fc8748d038e49b4bcb3d22598574428fd3587`。该版本尚未部署。现有 dispatcher 的固定白名单没有自升级动作，后续 dispatcher 升级仍须使用已获准的管理员执行入口运行经摘要核验的 `upgrade-channel`。本轮控制台接管因浏览器 URL 允许性校验失败而停止，当前线上入口继续提供已核验的四项能力。

发布命令出现清理错误并返回非零时，先通过状态及目标摘要确认是否已安装新版本，结合保留备份判断恢复或重试。已有加固代码在清理失败时抑制 PASS，回滚后验证内容和元数据，实际线上保障以线上版本为准。

本轮 Notion 续验记录已同步到原页面 `430e3468-562d-81eb-aa78-f6cbc23ed5f6`，唯一标记为 `CFIP-CLOSURE-20261211-C7A7BD3-RESERVE-IMPORT`，返回 `append_outcome=verified` 且写后分页回读找到标记。生产版本、测试版本及待验收项同时记录于 `docs/cfip-runtime-and-stable-pool-2026-12-11.zh-CN.md` 和本机、OpenClaw 对应记忆文件。
