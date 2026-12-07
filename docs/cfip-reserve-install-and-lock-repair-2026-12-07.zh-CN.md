# CFIP 备用观察安装与锁协议修复记录（2026-12-07）

## 结论

`.110` 的 CFIP 备用观察端已由 root 控制台安装成功，但 VM36 备用导入端暂不启用，先修复主同步链路的锁协议缺陷并完成 Linux `flock` 验证。

`.110` 安装终态：

```text
CFIP_RESERVE_INSTALL=PASS
CFIP_RESERVE_ENABLED=1
CFIP_SIDECAR_STARTED=0
CFIP_CRON_CHANGED=0
CFIP_DNS_CHANGED=0
CFIP_PASSWALL_CHANGED=0
CFIP_INSTALL_RC=0
```

安装器输出的 root-only 备份目录为：

```text
/var/backups/cfip-sidecar/reserve-phase-a-2aAsdkTV
```

安装器已迁移受限导出授权条目，并没有启动 Sidecar、重启 Docker/Ollama、修改 DNS/Cloudflare、PassWall 或 cron。

## 安装后只读验收

2026-12-07 20:10（北京时间）通过固定维护链路完成只读验收：

- `.110` `cfip-sidecar.timer` 为 `active/enabled`，服务当前为 `inactive`，符合按 timer 等待自然周期的模型。
- `.110` 正式导出存在，3 条候选；容器 `/sub2api`、PostgreSQL、Redis 均为 `healthy`。
- VM36 的 PassWall 单 Xray、`1070/1041/11400/15353` 四监听正常。
- `auto` 至 `auto4` 在 VM36、本地路由器和 `1.1.1.1` 三路答案一致。
- Google 和 YouTube 默认路径及 SOCKS 路径均返回 HTTP 204。
- 四把项目锁在验收时均为空闲。

`.110` 直连 Google/YouTube 在本次只读审计中出现连接重置；该路径不是 VM36 PassWall 代理路径，不作为 CFIP 生产代理故障判断。

## 发现的老代码缺陷

VM36 在 2026-12-06 和 2026-12-07 的 04:35 自然同步均在 canary 开始前失败：

```text
sidecar auto-sync lock is busy; canary stopped before start
```

根因是 `sidecar-auto-sync.sh` 已经持有自己的 `/tmp/cfip-sidecar-auto-sync.lock`，随后调用 `router-candidate-gate.sh`；候选门控又把同一把由父任务持有的锁误判为外部竞争。结果是自然同步无法进入真实候选测速，报告停留在 2026-12-05。

这不是备用观察安装器造成的新故障，而是安装前已经存在、连续两个自然周期暴露的主同步锁协议缺陷。

## 最小修复

修复只包含三部分：

1. 候选门控支持一个明确的内部嵌套标记 `CFIP_ROUTER_CANARY_PARENT_LOCK_HELD=1`。
2. Sidecar 在调用竞争 canary 和主槽 canary 时设置该标记。
3. 主项目锁和 PassWall 观察锁仍然无条件检查；独立调用或并发调用仍会被阻断。侧车锁路径改为可测试的环境变量默认值，生产默认值不变。

未修改 DNS 五槽、Cloudflare、cron、PassWall 配置、timer 或候选质量门槛。

## 测试

- Bash 语法检查通过。
- Windows Git Bash 全量回归通过。
- Windows Git Bash 没有真实 Linux `flock`，锁竞争测试按设计跳过。
- GitHub Actions Linux 执行了真实 `flock` 锁竞争、锁桥接回归和全项目回归，运行 `47831795038` 通过。

## 锁修复部署结果

2026-12-07 21:35（北京时间）通过受保护 VM36 部署入口完成原子部署：

```text
VM36_THROUGHPUT_RESERVE=PASS
VM36_PASSWALL_RESTART=0
VM36_DNS_CHANGED=0
VM36_CRON_CHANGED=0
VM36_CLOUDFLARE_WRITE=0
VM36_RESERVE_ENABLED=0
```

部署后只读验收确认四把项目锁空闲、Xray 四监听正常、五槽三路 DNS 一致、Google/YouTube 默认及 SOCKS 路径均为 HTTP 204。

## 后续观察门槛

1. 等待下一次自然 Sidecar 周期，确认 VM36 主同步实际进入 canary，而不是再次被自身锁阻断。
2. 只读确认 `.110` 产生新鲜的 `reserve-candidates.latest.tsv`，并通过正式受限读取器验证表头、时间戳和候选数量。
3. 只有自然导出成功且新鲜，才启用 VM36 备用导入；备用导入本身不直接写 DNS。

