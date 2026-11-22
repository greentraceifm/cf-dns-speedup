# CFIP 竞争槽重复计划修复报告

日期：2026-11-22（Asia/Shanghai）

## 一、结论

本次发现的是一个**本地代码层面的旧逻辑缺陷**，不是已确认的线上新故障。
缺陷会在没有安全竞争候选时反复生成无效的稳定镜像计划。现已在本地修复并通过专项、回归和全量回归测试。

本次修改已按授权部署到 VM36。部署没有运行 Sidecar 或自动同步，没有修改 Cloudflare/DNS，也没有重启任何生产服务；自然周期效果仍需由后续 04:35 周期只读确认。

## 二、根因

旧逻辑在竞争候选不足时，会把主槽 IP 生成 `stable_mirror` 计划。该计划有三个问题：

1. 目标选择只比较竞争槽，未执行五槽全局去重检查。
2. 空字段在 TSV 读取时发生错位，可能把镜像来源误解释为可写候选。
3. 即使当前候选已被 `auto`、`auto1` 或 `auto2` 占用，也可能反复形成待写计划。

现有写入守卫能够拒绝其中一部分危险更新，但每天仍会产生错误的计划和误导性的同步报告。

## 三、修复内容

修改文件：

- `sidecar-auto-sync.sh`
- `tests/test-sidecar-auto-sync-plan.sh`

修复行为：

- 没有未占用且合格的竞争候选时，`auto3`、`auto4` 保持当前值，计划来源标记为 `retained`。
- 移除稳定镜像绕过全局去重检查的例外。
- 写入前和写入后都强制检查五个槽位的全局唯一性。
- 保留每周期最多更新一条 Cloudflare 记录的限制。
- 增加当前生产状态的复现用例，验证已占用候选不会再次生成无效更新计划。

修复后的安全行为是：没有安全候选就保持原值并等待下一自然周期，而不是为了凑满竞争槽强行镜像主槽。

## 四、验证结果

使用 Git Bash 执行：

- `bash -n sidecar-auto-sync.sh`
- `bash -n tests/test-sidecar-auto-sync-plan.sh`
- `bash tests/test-sidecar-auto-sync-plan.sh`
- `bash tests/run-regression-tests.sh`
- `bash tests/run-all-regression-tests.sh`
- `git diff --check`

结果：全部通过。

生产部署结果：

- VM36 `sidecar-auto-sync.sh` 已原子替换，生产哈希为 `19657248a418f4fd8a532983c579d5bfd612526aac34f74900c475c28a0b78b0`。
- 旧脚本哈希为 `d9b825afd2853f5fdaf5ea1ffe9d47c1a4261fcd2034bf42d1f6a2b5d54087c3`，已保存 root-only 备份：`/root/openwrt-backup/cfip-competition-dedupe-20261122-105521`。
- VM36 脚本语法、cron、PassWall 配置、Xray PID/监听、项目锁和无残留进程检查通过。
- Cloudflare 五条记录只读 GET 全部通过且内容摘要未改变；Google/YouTube 直连与 SOCKS 检查均返回 HTTP 204。
- 部署标记确认：`VM36_PASSWALL_RESTART=0`、`VM36_CLOUDFLARE_WRITE=0`、`VM36_DNS_CHANGE=0`、`VM36_CRON_CHANGE=0`。

专项测试确认：

- 无候选时两个竞争槽均为 `retained`。
- 候选已被五槽其他记录占用时，不生成待写计划。
- 已存在重复时，只允许选择未占用且通过门槛的候选。
- 安全单记录过渡仍可执行，交换型过渡仍被阻止。
- Cloudflare API 重试、HTTP 门控重试和失败闭锁测试均通过。

本机 PowerShell 的 `bash` 命令实际指向 Windows 的 WSL 占位程序，直接调用会误报环境错误；改用已安装的 Git Bash 后测试正常。这是本地测试入口问题，不是项目脚本问题。部署入口另修正了 BusyBox `sh` 不支持 `trap ... RETURN` 以及大 payload 管道提前关闭的问题，未改变生产逻辑。

部署入口前两次尝试均在脚本替换前退出；只读哈希确认生产仍为旧版本，后续只读预检也确认服务与 Cloudflare 状态正常。修正部署入口后，第三次部署通过完整前后门控。

## 五、生产边界

本次未执行以下操作：

- 已通过既有维护链路部署 `sidecar-auto-sync.sh`，并完成只读后验。
- 未手动运行 Sidecar 或 04:35 自动同步。
- 未写入 Cloudflare，五条 DNS 记录内容保持不变。
- 未重启 PassWall、Xray、DNS、VM 或容器。

因此当前正确状态是：**代码已部署，生产即时后验通过，线上行为待下一自然周期确认**。

## 六、最短后续路径

1. 等待下一次自然 04:35 周期，不手动补跑同步。
2. 只读确认报告不再出现无效 `stable_mirror` 计划；若没有安全候选，预期状态为保留或等待安全过渡。
3. 若自然周期通过，本次修复收口；若失败，只按备份恢复脚本，不手工修改 DNS。

在自然周期验证前，不应手工消除重复槽，也不应降低候选质量门槛。
