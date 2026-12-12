# CFIP V2.0 实施与验收记录

2026 年 12 月 12 日，北京时间。研发批次 `CFIP-V2-SHADOW-20261212`，基于 `d11ed34`，分支 `review/cfip-v2-shadow-20261212`。当前 `PARTIAL`。评审结论 `APPROVED_WITH_CONDITIONS` 适用于路线图，尚无外部真人审批或生产接管授权。

## 状态

本批次没有部署、主动同步、DNS 变更、服务重载或调度修改。[上一轮实测](cfip-paired-path-followup-2026-12-12.zh-CN.md)中，能确认生产拨号对端的未占槽候选配对和稳定热备均为 0。没有新增生产样本，X 视频改善仍待验证。

| 阶段 | 已有证据 | 仍需完成 |
| --- | --- | --- |
| P0 | 共享写锁、独占声明、持久停写、待处理事务、单次 PATCH、回执和版本复核、完成事务归档。离线模拟通过 | 排除外部并发改值，验证异常断电后的审计持久性，验证独立管理通道、Sub2API 恢复及生产迁移 |
| P1 | 新增本地影子清单，保留双轮结果和原因。模拟 12 个中速 IP 全部留存 | 受限发布包、只读跨机传递和本轮来源核验，跨日复测及实际每 GiB 增益 |
| P2 | 离线校验配对、对端、20 MiB 正文、连接冲突、时间和配置指纹 | 生产三个入口共用出站，仍需逐请求可信观测与独立候选选择。先演练恢复再安排窗口 |
| P3 | 复用实际资格算法，合成历史依次产生 0、1、3、5 个热备 | 生产从空历史逐级确认。排名缺少延迟输入，暂以成功率、最低、平均、时效和地址排序 |
| P4 | 模拟 1 GiB 上限及忙时跳过。五热备空闲日计划 1440 次轻测、240 次筛查、120 次轮测、5 组晚高峰配对，约 295.6 MiB 正文 | 落实实际流量计量、并发控制、超限告警和 7 天只读观察 |
| P5 | 可指定五槽中任一目标回放，多个现役同时低速时暂停计划。`0.52 → 2.00` 两组独立配对在绝对增益 1.5 时留任，降至 1 时进入预演 | 单点失效复核、跨运行冷却、正常留任策略联调及实际收益。原日常竞选草稿保持独立 |
| P6 至 P8 | 未启动 | 单槽批准、逐步放量、14 天观察及四处版本核对 |

## 离线复现

在隔离 Linux 环境执行，使用真实 `flock`、Bash、jq 和 Python 3。测试使用临时目录与合成 DNS 记录，不需要生产配置。

```bash
bash tests/test-dns-write-safety.sh
CFIP_REQUIRE_REAL_FLOCK=1 bash tests/run-all-regression-tests.sh
python3 -B tests/test_cfip_v2.py -v
```

本地断网容器中 DNS 专项和全量回归通过，包括真实锁竞争、53 项中速回放、19 项应急回放及 Sidecar 回归。补充容量边界后单独重跑 9 项 V2 测试通过。异常测试覆盖无授权、停写、并发、前置版本变化、响应丢失、错误回执、第三方变更、其他槽变更、恢复失败和报告失败。强制结束测试进程后，下一任务因未决事务被拦截。正常提交与恢复均核对归档顺序和状态。尚未模拟主机断电。

## 输入和输出

`.110` 现有备用观测开启且 `SIDECAR_INVENTORY_SHADOW=1` 时，才在 `observations` 写入 `inventory-周期.json`。默认关闭。使用当前双轮明细和两个导出摘要，不改变正式前三与原应急 TSV。周期为源机本地时间，清单保存 UTC 偏移和 Unix 秒。没有成功生成本轮清单时不得用上轮替代。校验摘要不证明来源可信。

```bash
python3 -B tools/cfip_v2_shadow.py inventory-*.json \
  --slots slots.json --as-of "$EPOCH" --target auto3 \
  --evidence pairs.tsv cycles.tsv trust.json
```

`slots.json` 是从 `auto` 到 `auto4` 的五个唯一 IPv4 映射。无真实证据时省略整个 `--evidence`，不生成接管判断。`pairs.tsv` 为 `replay_emergency_decision.PAIR_FIELDS` 加 `body_sha256`、`peer_port`、`outbound_local`。`cycles.tsv` 使用 `CYCLE_FIELDS`。独立可信观察者提供 `source=vm36_production_forwarding`、`path_id`、`profile_sha256`、`evidence_sha256`、`cycles_sha256`。禁止由待验证数据自行签发可信结论。

输出 `offline_only` 和 `apply=false`。`retained` 最多 25 个未占槽候选，采用 5 日历史和 48 小时复测保留期。`available` 仅表示最近清单内六小时内的有效初筛。`hot` 还需通过真正的稳定资格算法。`retained_per_gib` 的分母为输入双轮实收字节，仅反映留存密度，不能当成每 GiB 新增合格热备。`retest` 仅为定向复测建议。默认不扩大扫描。

`fresh_before_capacity` 保留截断前所有本轮有效初筛地址，用于先计算热备资格再截取库存。当前有效地址优先于待复测历史地址，避免旧高速记录挤掉新候选。

## 下一次验收

先按[工程约束](cfip-engineering-constraints.zh-CN.md)完成 P0 外部写入控制及恢复演练。在现有发布工具确认基线之前不发布本分支。随后用自然周期验证清单交付，再取得首个可信完整生产配对。不得使用模拟数量、隔离测速或 HTTP 204 替代生产验收。长期目标见[路线图](cfip-roadmap-v2.zh-CN.md)。
