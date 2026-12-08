# auto 访问缓慢审计与运行态节点映射修复（2026-12-08）

## 最终结论

当前 `auto` 的主要问题是 **PassWall 实际代理路径吞吐退化**，不是 DNS 污染、Cloudflare 记录错误或 Xray 监听故障。

本轮已完成一个最小代码修复并部署到 VM36：

- 当 `passwall.@global[0].tcp_node` 为空，但活动 Xray runtime JSON 有唯一可识别节点时，诊断 benchmark 现在会按 runtime tag 和地址映射到已配置的 PassWall section。
- 映射不唯一时失败关闭，不猜测、不切换节点。
- `CFST_PASSWALL_NODE_APPLY=1` 且原始 UCI 全局节点为空时直接拒绝，避免 benchmark 后无法精确恢复原配置。
- 只读 benchmark 不修改 UCI、DNS 或 PassWall 服务。

这次修复恢复了可追溯诊断能力，**没有把当前低速伪装成已解决**。当前仍没有满足全部门控的候选可安全替换生产节点。

## 新鲜生产证据

### VM36 真实 SOCKS 路径

部署前只读复测：

```text
passwall-node-check:
HTTP 200
20 MiB
0.33 MiB/s
```

同一时段路径审计：

```text
https://speed.cloudflare.com/__down?bytes=10485760
HTTP 200
10 MiB
1.07 MiB/s

https://proof.ovh.net/files/10Mb.dat
HTTP 000
0 bytes
failed
```

这组结果说明代理路径能建立 HTTPS 并返回数据，但完整下载吞吐显著退化；两个目标没有形成正常的稳定高速路径。它不能单独证明 X 视频 CDN 的端到端性能，但足以解释 `auto` 视频缓冲和网页访问缓慢。

### DNS、Xray 与服务状态

- `auto` 至 `auto4` 在 VM36、本地网关和 `1.1.1.1` 三路解析一致。
- Xray 保持单进程，`1070/1041/11400/15353` 四监听正常。
- Google 与 YouTube 默认路径、SOCKS 路径均返回 HTTP `204`。
- 项目锁均为空闲。
- 唯一自然同步 cron 仍为 `04:35`，没有新增或修改 cron。
- `.110` Sidecar timer 为 `active/enabled`，容器健康；`.110` 直连 Google/YouTube 的连接重置属于独立出口现象，不能作为 VM36 代理故障证据。
- 自动同步报告仍为 `awaiting_primary_baseline`，原因是主槽尚未完成三日同路径基线；不是同步程序崩溃。

## 运行态节点映射结果

部署后只读 benchmark 输出：

```text
section=4gimRsru
address=auto.greentraceifm.top
HTTP=200
speed=0.39 MiB/s
source=runtime_mapped
status=readonly_current_only
```

PassWall topology：

```text
global=runtime_fallback
address=auto.greentraceifm.top
ACL1 source=192.168.1.110
status=runtime_fallback
```

稳定修复 dry-run：

```text
stable_candidates=0
min_required=3
updates=0
status=dry_run
```

因此当前不能安全执行 DNS 槽位替换。降低 `3.5 MiB/s`、`4.0 MiB/s` 或稳定池门槛会绕过项目的真实路径保护，不能作为修复。

## 代码变更

修改文件：

- `cf-dns-speedup.sh`
- `tests/run-regression-tests.sh`
- `tools/Deploy-CfipPasswallRuntimeMapping.ps1`

测试覆盖：

- runtime tag 与 UCI section 唯一匹配；
- runtime 地址唯一匹配；
- tag 与地址不一致时不映射；
- 地址对应多个 section 时失败关闭；
- 空 UCI 全局节点的只读 benchmark 不改配置；
- 空 UCI 全局节点的应用型 benchmark 被拒绝；
- 原有最快节点选择和 ACL 保留逻辑不回归。

## 验证结果

- `bash -n cf-dns-speedup.sh`：通过。
- `bash -n tests/run-regression-tests.sh`：通过。
- PowerShell 部署脚本解析：通过。
- `git diff --check`：通过。
- `tests/run-regression-tests.sh`：通过。
- `tests/run-all-regression-tests.sh`：通过。
- `tests/test-passwall-path-audit.sh`：通过。
- GitHub Actions `Linux lock tests`：提交 `422d0d8495692820b76d2feab3e5d236440dd2ba` 通过，包含 Linux 原生 `flock` 测试。
- Windows Git Bash 中真实 `flock` 竞争测试按设计跳过；GitHub Actions Linux workflow 负责执行真实 `flock` 测试。

## 生产部署结果

VM36 已通过固定维护链路完成原子替换：

```text
VM36_RUNTIME_MAPPING=PASS
VM36_RUNTIME_MAPPING_SHA=1d081f9ec00b98d2fdc4b1ef3dc4d990adb869f08f748958120445e419cd2972
VM36_PASSWALL_RESTARTED=0
VM36_DNS_CHANGED=0
VM36_CRON_CHANGED=0
VM36_CLOUDFLARE_WRITE=0
```

回滚目录：

```text
/root/openwrt-backup/cfip-passwall-runtime-mapping-20261208-211913
```

部署后完整只读后验通过：Sidecar、VM36、Xray、DNS、HTTP、cron、锁状态均保持正常。

## 后续优化建议

1. 保持现有生产门槛，不手工切换五槽。
2. 在维护窗口使用新的 runtime 映射能力对现有 PassWall 节点做候选比较；应用型 benchmark 仍会重启 PassWall，必须单独确认中断窗口。
3. 只有候选通过完整下载、HTTP 门控、真实 PassWall 路径和稳定历史后，才允许替换。
4. 当前稳定池为 0，优先补充经过真实 PassWall 路径验证的合格候选；不把 `0.33 MiB/s` 的当前节点当成“auto 稳定”。
5. 如果所有现有节点均低速，应继续检查上游代理链路、出口拥塞、连接复用和 MTU，而不是先修改 DNS。

本轮状态：`PARTIAL_REPAIR_WITH_PRODUCTION_HEALTHY`。

