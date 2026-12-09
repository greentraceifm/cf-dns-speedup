# CFIP 优选 IP 项目整体运行审计（2026-12-09）

## 结论

本轮状态：`AUDIT_COMPLETE_WITH_KNOWN_RUNTIME_DEGRADATION`。

生产链路当前没有崩溃；三个 resolver 的五槽答案一致，未发现 DNS 分裂或污染证据。未发现需要立即部署的代码缺陷。主要问题是：

1. PassWall 当前实际运行时路径落在 `auto1`，20 MiB 只读下载约 `4.67 MiB/s`，低于项目 `6.5 MiB/s` 质量目标；
2. 主槽真实隔离基线只有 2026-12-08、2026-12-09 两个连续有效自然日，尚未满足三日门控；
3. 两个已取得三日资格的竞争候选已经占用 `auto3/auto4`，全局去重保护正确拒绝了无安全替代候选的 DNS 写入；
4. 12 月 6、7 日的 `sidecar-auto-sync lock is busy` 属于此前锁协议缺陷留下的历史失败记录，12 月 8、9 日已进入正常 canary，当前没有再次复发。

本轮没有修改代码、DNS/Cloudflare、PassWall、cron、timer、门槛或生产服务，也没有手工运行自然同步、Sidecar 或 canary。

## 最新只读证据

审计链路：

```text
本机 -> 192.168.1.140 OpenClaw -> 192.168.1.110 / VM36 192.168.1.254
```

审计时间：

- `.110` 固定审计：2026-12-09 08:11:44（北京时间）
- VM36 运行态审计：2026-12-09 08:11:45（北京时间）
- VM36 PassWall 只读吞吐复测：2026-12-09 08:18 左右（北京时间）

### `.110` Sidecar 与容器

- Sidecar Result：`success`
- Sidecar service：`inactive`
- Sidecar timer：`active/enabled`
- 正式报告：存在，12 行
- 正式候选导出：存在，3 行
- Xray 残留：0
- `cfip-direct` 附着：0
- 瞬时 CFIP 容器：0
- Sub2API、PostgreSQL、Redis：`healthy`

`.110` 直连 Google/YouTube 返回 HTTP `000` 且连接被重置。这是 `.110` 直连出口现象，不是 VM36 PassWall 代理路径的故障证据。

### VM36 服务与锁

- Xray：单进程
- 监听：`1070`、`1041`、`11400`、`15353` 全部正常
- 四把项目锁：均为 `free`
- Google 默认路径：HTTP `204`
- YouTube 默认路径：HTTP `204`
- Google SOCKS 路径：HTTP `204`
- YouTube SOCKS 路径：HTTP `204`
- 唯一自然同步 cron：

```text
35 4 * * * timeout 1800 /root/cf-dns-speedup/sidecar-auto-sync.sh run >> /root/cf-dns-speedup/sidecar-auto-sync.log 2>&1
```

旧 `06:30` cron：未发现。

### 五槽 DNS

VM36 本地 resolver、`192.168.1.1` 和 `1.1.1.1` 三路结果一致：

```text
auto  = 162.159.237.251
auto1 = 104.26.1.38
auto2 = 104.17.129.81
auto3 = 104.26.7.141
auto4 = 104.17.131.246
```

未发现三路答案分裂。此次未直接调用 Cloudflare 权威 API，因此不对 Cloudflare 权威记录状态作新的独立断言。

## 自然周期判断

最新报告：

```text
2026-12-09 04:36:17
status=awaiting_primary_baseline
reason=primary_records_need_three_distinct_days_on_router_isolated_xray
task_id=20261209T043500-19503
```

12 月 8 日和 12 月 9 日的三个主槽均完成真实隔离 Xray 双轮测试并通过；12 月 6、7 日在 canary 前因旧锁协议问题失败，没有形成有效主槽样本。因此当前只有连续两日有效基线，等待状态符合设计，不是同步程序崩溃。

下一次自然周期为 2026-12-10 04:35（北京时间）。若第三日样本也通过，主槽资格才会进入后续安全评估；仍不会绕过质量、HTTP、去重和回滚门控。

## 候选池与去重状态

### 当前三日竞争资格

```text
104.26.7.141   min=4.40 MiB/s   avg=4.51 MiB/s   path=router_isolated_xray
104.17.131.246 min=4.31 MiB/s   avg=4.41 MiB/s   path=router_isolated_xray
```

这两个地址当前分别占用 `auto3` 和 `auto4`。同步器检测到它们已暴露在五槽中，因此不会重复写入，也不会为了消除形式上的重复而降低门槛。

### 当前观察队列

```text
104.21.37.100   consecutive=2   min=4.25 MiB/s   avg=4.43 MiB/s
172.67.74.75    consecutive=2   min=4.22 MiB/s   avg=4.57 MiB/s
```

它们尚未完成三日资格，当前不能进入竞争槽或主槽。

### 备用层

`.110` 备用观察端于 12 月 7 日安装记录显示曾启用；本轮固定审计没有暴露当前 reserve 开关或 reserve 导出新鲜度，因此不把它记为今日已验收。VM36 的 `CFIP_AUTO_SYNC_RESERVE_ENABLED` 未设置，脚本默认值为 `0`，备用层不会进入 DNS 同步计划。这与阶段 A “先隔离观察、不接入生产 DNS 计划”的设计一致。

## PassWall 实际路径

当前运行态不是简单按 `auto` 记录名判断，而是：

```text
topology_status=runtime_fallback
address=auto1.greentraceifm.top
```

20 MiB 只读复测：

```text
HTTP=200
bytes=20971520
speed=4.67 MiB/s
status=degraded
```

结论：

- 代理链路可建立 HTTPS 并完整返回数据；
- 当前吞吐低于 `6.5 MiB/s` 质量线；
- 这是 PassWall 实际上游路径吞吐退化，不是 DNS 污染或 Xray 监听故障；
- 不能据此宣称 `auto` 已经获得最佳节点；
- 也不能仅凭一次低速结果直接手工切换 DNS。

稳定修复只读计划：

```text
stable_candidates=0
min_required=3
updates=0
status=dry_run
```

因此当前没有满足真实 PassWall 路径、连续稳定历史、HTTP 门控和全局去重的候选可供安全替换。

## 代码与测试复核

本轮静态复核确认以下保护仍然存在：

- 运行态 Xray fallback 映射必须唯一，歧义时失败关闭；
- 原始 PassWall 全局节点为空时，只读 benchmark 可以观察，应用型 benchmark 拒绝执行；
- Sidecar 嵌套 canary 使用明确的父锁标记，不再把自身持有的锁误判为外部竞争；
- 候选已占用五槽时，竞争更新失败关闭；
- 稳定候选不足 3 个时，稳定修复只生成阻塞报告，不写 DNS；
- 每个自然周期最多执行一条 DNS 记录写入。

本地验证：

- Bash 语法检查：通过；
- `tests/run-all-regression-tests.sh`：通过；
- PassWall 路径审计专项测试：通过；
- 备用池状态与同步集成测试：通过；
- router candidate gate、自动同步计划、Sidecar 测试：通过；
- `git diff --check`：通过；
- Windows Git Bash 的真实 `flock` 竞争测试按设计跳过，需由 Linux CI 验证。

工作区状态：

```text
main 与 origin/main 一致
无未提交代码改动
```

## 本轮处理决定

本轮不部署生产修复，理由是：

1. 当前生产服务、DNS、锁和自然周期均处于可控状态；
2. 发现的是实际路径质量不足和资格数据不足，不是已确认的代码错误；
3. 直接改 DNS、降低 `3.5/4.0/6.5 MiB/s` 门槛，或在未核验 `.110` reserve 新鲜度及 VM36 消费链路前开启备用导入，都会绕过现有安全设计；
4. 应用型 PassWall 节点比较会重启 PassWall，必须另设维护窗口，不能在本轮只读审计中执行。

## 最小优化方案

### 立即保持

- 保持现有 DNS 五槽不变；
- 保持 `04:35` 唯一 cron；
- 保持 `3.5 MiB/s` 观察底线、`4.0 MiB/s` 主槽最低线和 `6.5 MiB/s` PassWall 质量线；
- 等待 2026-12-10 04:35 自然周期；
- 不手工补写 12 月 6、7 日历史样本。

### 后续维护窗口

在明确可接受短暂代理中断的窗口内，单独执行已存在的应用型 PassWall 节点比较，记录所有配置节点的真实端到端吞吐，再决定是否有资格更换当前 `auto1` 路径。该操作会重启 PassWall，必须单独授权。

### 结构性优化建议

1. 扩大观察队列和独立备用池的容量，但仍保持备用候选只能进入 `awaiting_passwall_gate`，不能直接写 DNS；
2. 将候选级真实 PassWall 测试结果与隔离 Xray 结果分开记录，避免把约 `4.3–4.6 MiB/s` 的隔离结果误认为当前代理路径达标；
3. 为视频场景增加第二个独立大文件/分段式 HTTP 观测目标，降低单一 Cloudflare 下载目标的代表性偏差；
4. 继续用 Linux CI 执行真实 `flock` 竞争测试，Windows Git Bash 只作为语法和模拟锁回归环境。

## 最终状态

`PRODUCTION_HEALTHY_WITH_RUNTIME_THROUGHPUT_DEGRADATION`

当前没有需要立即修复的代码缺陷。下一次有意义的动作是读取 2026-12-10 自然周期结果；如果主槽三日基线完成，再根据候选是否满足全部门控决定是否进入安全更新，而不是提前人工改槽。
