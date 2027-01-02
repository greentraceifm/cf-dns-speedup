# VM36 独立配对探测器部署记录

变更编号：`CFIP-20261219-016`

## 目的

为 VM36 提供按需运行的独立候选探测入口。入口只启动临时隔离 Xray 和临时 SOCKS 端口，结束后清理，不修改 PassWall 源代码、启动脚本、临时 runtime JSON、DNS 或资格账本。

## 运行绑定

- 生产 Xray：沿用当前 `/tmp/etc/passwall/bin/xray`。
- 生产 runtime：沿用当前 `/tmp/etc/passwall/acl/default/global.json`。
- 临时探测端口：`127.0.0.1:19080`。
- 固定执行目录：`/opt/cfip-vm36-probe-v1`。
- 固定入口：`/usr/local/sbin/cfip-vm36-paired-probe-v1`。
- 固定入口显式绑定上述版本目录，不根据 `/usr/local/sbin` 的父目录推导代码位置。
- 会话观察库：`/opt/cfip-vm36-probe-v1/lib/cfip-observer-v1.sh`，只供校准和恢复演练使用。
- 运行模式：按需执行，不安装 systemd 或 init 服务，不加入定时任务。

## 保护条件

- 既有项目锁和 sidecar 互斥锁必须可取得。
- 候选必须仍为空闲 Cloudflare IPv4，且不在五个现役槽位。
- 生产 socket 表、Xray PID、监听、runtime 摘要和五槽占用变化时拒绝发布有效结果。
- 生产路径无法逐流归属时停止下载或把该段标记为拒绝。
- 观察库无法加载或无法核对连接归属时，演练失败并保持现有生产状态。
- 隔离成绩不会直接进入真实热备资格。
- DNS 自动接管保持关闭。

## 部署与回滚

部署使用 `.140 -> VM36` 固定 root 维护入口。文件逐个校验 SHA256，旧目录存在时先归档到 `/var/backups/cfip-vm36-probe/`。回滚只恢复本次入口和目录，不触碰 PassWall、Xray 服务或 DNS。

## 验收顺序

1. 本地 Bash 语法、配对探测器离线测试和 Linux 严格 CI。
2. VM36 目录、入口、权限、摘要和运行绑定只读复核。
3. 隔离恢复演练通过后，才执行一组真实配对。
4. 首次真实结果必须同时具备唯一实际对端、HTTP 200、完整 20 MiB、正文摘要和六小时有效期。

本次部署本身不授予 L3 资格，也不宣称已取得稳定热备。

## 回执登记修正

`CFIP-20261219-018` 初始登记中的 VM36 manifest 摘要有误。经独立读取
`/opt/cfip-vm36-probe-v1/manifest.sha256`，实际摘要为
`6f94dd6d1dd55bc47cf499c3860173e53c8379bfb2782c4806e0b9b09c799288`。
该登记修正由 `CFIP-20261219-019` 追踪。此修正不代表隔离成绩或真实热备资格增加。

018 的原登记保留。019 指向原始提交、设备及原摘要。使用 Git 原始文件字节按打包顺序重建清单，
再通过固定维护入口回读清单和四个实际安装文件。打包名 `vm36-paired-probe-entry.sh` 对应
`/usr/local/sbin/cfip-vm36-paired-probe-v1`。直接在安装目录执行 `sha256sum -c manifest.sha256`
会因入口已移位而报缺失。使用下列只读核验，无需复制入口或重写生产清单。

```powershell
python -B tools/cfip_reconcile.py --vm36-probe 90daf4fb1b906c70c4e12c713f123bf07a0758ae
```

`MATCH` 仅说明该提交对应的清单和安装文件匹配。离线历史回执应另附 `correction_sha` 绑定
更正提交，原提交登记摘要保持不变。缺件、重复记录、清单漂移、错误映射均不能通过。

`CFIP-20261219-021` 增加固定路径逐级检查。目录须由 root 拥有，模式为 700 或 755。
脚本和清单须为 root 拥有的普通文件，模式分别为 700 和 600，路径不可使用符号链接。
任一条件不满足即停止核验，不自动修改文件。离线核对更正回执时需要 `components` 的四项实际摘要、
`checked=5`、`permissions_checked=true`、`state=MATCH` 和空的 `mismatches`，并保留原有
变更编号、提交、登记摘要、安装摘要及独立验证结果。缺失字段必须重新回读，不得手工补为成功。
