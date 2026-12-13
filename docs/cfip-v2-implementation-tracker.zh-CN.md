# CFIP V2.1 实施与验收记录

## 2026-12-13 周期包与正文验证（研发，PARTIAL）

开启库存影子开关后，在私有 observations 目录另产出 `delivery-周期.json`，包含清单和两份原始 TSV。仅完整包可交付。传输中断或内容冲突应重取该轮完整包，不得从旧包补齐。接收示例（归档目录须预建且私有）：

```bash
python3 -B tools/cfip_v2_shadow.py --slots slots.json --as-of "$EPOCH" \
  --receive "$PACKAGE" "$INDEPENDENT_CYCLE" "$ARCHIVE"
```

历史参数可传更早的 `delivery-*.json`。接收仅在校验成功后按周期原子归档，不执行网络传输，不授予资格。现有生产发布器未含库存模块，受限读取器仍只交付 TSV；没有三个自然周期证据。下载函数新增全量请求、HTTP/1.1 200、长度及固定摘要验证，命令入口仍仅 8 MiB；未取得生产配对。五槽复核仍为 DNS only、TTL 60、互不重复，外部排他未证实。

## 2026 年 12 月 13 日 V2.1 增量（优先于下方历史指引）

- `PARTIAL`，研发分支，不替代生产。09:19 北京时间 VM36 原自动同步开启、稳定修复写入关闭。随后经 `Invoke-CfipReadonlyAudit.ps1 -DnsMetadataOnly` 直接核实五条 A 记录、五个不同地址、DNS only、TTL 60。未核实所有外部写入者及 Zone 权限。保持外部排他拦截；新增锁内五槽身份、代理、TTL 和非目标版本复核。两次读取之间仍可发生外部改值。
- `.110` 受限入口返回 active，服务上次退出 0，timer active/enabled。当前版本固定发布文件列表不含 `cfip_inventory.py`。未启用库存或更改维护权限。先在独立评审的受限发布包中纳入库存、只读交付和还原验证，再连续验收三个自然周期。Sub2API 完整恢复不再阻塞离线开发。
- V2.1 的 `--evidence` 必须配合 `--delivery EXPECTED_CYCLE FORMAL RESERVE`。周期来自独立可信采集状态，两个 TSV 来自该轮受限读取。未提供交付绑定时仅回放初筛，不能生成接管建议。`strategies` 比较 A/B/C 初筛，沿用相同稳定门控；各组共享样本，不能将流量相加。缺少真实数据时吞吐为 null。库存短缺按当轮有效初筛计算，不等于热备数量。
- 现有手动 8 MiB 探针不能提供完整 20 MiB 资格。缺少经恢复演练的独立现场观察路径。尚未获得首组可信实测、三周期交付或七日监测证据。P6 至 P8 未放行。禁止通过重启、放宽资格或手工写 DNS 达成验收。

2026 年 12 月 12 日，北京时间。研发批次 `CFIP-V2-SHADOW-20261212`，基于 `d11ed34`，分支 `review/cfip-v2-shadow-20261212`。当前 `PARTIAL`。评审结论 `APPROVED_WITH_CONDITIONS` 适用于路线图，尚无外部真人审批或生产接管授权。

## 2026 年 12 月 13 日增量验收

`CFIP-V2-20261213`，`PARTIAL`。仅研发分支，禁止直接替换生产同步器。未调整 DNS、调度、门槛或服务。以下时间为北京时间。

- 04:36 自然同步 `already_present`。07:45 至 07:52 只读核验五槽互异，三路解析一致，四次 HTTP 204。旧冠军数据全部过期，真实热备 0。旧数据与当前竞选表来源不同，后者可供复测。没有证据证明补充竞选表即可获得真实资格。
- P0 新同步器在缺少外部排他能力时拒绝写入，单独放置 owner 文件无法解除。开发分支没有可用的外部排他实现。已核查 Cloudflare Update DNS Record 接口说明，未确认可用的原子版本前置条件。现网版本未变，外部写入风险仍在。上线前需验证所有写入者必须经过同一排他入口，或以服务端原子条件写入替代，竞态测试须包含查询之后发生的第三方写入。
- VM36 项目目录 `fsync` 返回成功。离线测试覆盖意图、确认、归档持久化失败和排他条件丢失。断网容器 `--init` 强制中止退出 137，新容器挂载同卷后返回 `manual_review`，再次写入退出 1。未验证物理断电。PC 直接访问 .110 的健康端点返回 200。独立上游通信和真实 Sub2API 恢复仍待验证，不能据此重启生产。
- P1 `tools/cfip_retest.py` 读取当前竞选表、原始 canary 历史、五槽快照及本轮正式导出时间。用现场 387 条历史回放，连续 6 日的两条记录中 1 条已被 auto3 占用，另 1 条可复测，最低 4.22 MiB/s。此工具不接入写入端，输出 hot 为空。没有扩大扫描。
- P2 配对导入增加原生连接核验。尚未部署生产观测器，缺少生产实测配对，不能判断视频改善。保留原有门槛。
- 08:00 经 OpenClaw 固定入口查询 Sub2API health 返回 ok。在独立项目的本地维护脚本中复现恢复失败误报，已修改本地副本。断网模拟覆盖镜像配置失败、Compose 失败、健康失败、镜像不符及成功。没有部署该脚本，不能推断已安装版本行为。
- `a861702` 首次 CI 在 OpenWrt 45 项 APK 清单摘要检查时停止。后续 CI 固定使用 `48989938798` 留存的原始 tgz，先验 SHA256 后解包，仍核对全部原有清单和安装结果。每次成功验证材料后原样续存 90 天；长期停跑前需另存同摘要归档。所有归档过期时须从可信副本恢复或独立复审新版依赖，不能跳过校验。

```bash
python3 -B tools/cfip_retest.py router-candidate-competition-qualified.tsv \
  router-candidate-canary-history.tsv slots.json --as-of "$NOW" --export-epoch "$EXPORT"
```

`EXPORT` 须取自同次非空正式清单中唯一的 exported_epoch。输入由可信只读入口同轮取得。重测前重新确认占用、清单及时间。空清单不沿用上轮结果。

下文为 12 月 12 日基线。新版 `trust.json` 除下述字段外，还需独立观察者提供 `lanes` 和 `connections`。每条成功传输按 connection_id 查找同一任务、角色、观测秒、进程代次、调用端口、已建立连接和脱敏原生事件。精确字段见 `tests/test_cfip_v2.py` 中 `observer`。复用仓库内隔离实验的 `fixed_peer_evidence`，需完整可信检出。不得以测试生成器代替现场观察者，不保存完整代理日志。

## 12 月 12 日状态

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
  --delivery "$INDEPENDENT_CYCLE" "$FORMAL" "$RESERVE" \
  --evidence pairs.tsv cycles.tsv trust.json
```

`slots.json` 是从 `auto` 到 `auto4` 的五个唯一 IPv4 映射。无真实证据时省略整个 `--evidence`，不生成接管判断。`pairs.tsv` 为 `replay_emergency_decision.PAIR_FIELDS` 加 `body_sha256`、`peer_port`、`outbound_local`。`cycles.tsv` 使用 `CYCLE_FIELDS`。独立可信观察者提供 `source=vm36_production_forwarding`、`path_id`、`profile_sha256`、`evidence_sha256`、`cycles_sha256`。禁止由待验证数据自行签发可信结论。

输出 `offline_only` 和 `apply=false`。`retained` 最多 25 个未占槽候选，采用 5 日历史和 48 小时复测保留期。`available` 仅表示最近清单内六小时内的有效初筛。`hot` 还需通过真正的稳定资格算法。`retained_per_gib` 的分母为输入双轮实收字节，仅反映留存密度，不能当成每 GiB 新增合格热备。`retest` 仅为定向复测建议。默认不扩大扫描。

`fresh_before_capacity` 保留截断前所有本轮有效初筛地址，用于先计算热备资格再截取库存。当前有效地址优先于待复测历史地址，避免旧高速记录挤掉新候选。

## 下一次验收

先按[工程约束](cfip-engineering-constraints.zh-CN.md)完成 P0 外部写入控制及恢复演练。在现有发布工具确认基线之前不发布本分支。随后用自然周期验证清单交付，再取得首个可信完整生产配对。不得使用模拟数量、隔离测速或 HTTP 204 替代生产验收。长期目标见[路线图](cfip-roadmap-v2.zh-CN.md)。
