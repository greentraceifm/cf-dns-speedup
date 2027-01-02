# V3 运行及对账

CFIP-20270102-001：按需预检新增 PassWall 27.1.1-r1（上游 27.1.1-1，`b68d07151acf7ececda2e00194d337a77bdf3562`）与 Xray 26.12.31 的独立组合。两个防火墙出站须同为 `direct`，且拒绝出站必须是唯一无条件阻断规则。旧组合继续按原布局校验，不能拼接版本或文件。Linux 断网路由实验新增对应官方二进制，校验压缩包和解包摘要。升级后重新核对实际映像、原厂文件、环境指纹、静态投影及临时副本恢复。不得复用原指纹或续期旧样本。回退配套工具和工作流至 `50ee7ef` 会拒绝新版，不回退原厂软件，不启用轮测或接管。

CFIP-20261220-001：隔离初测首段现役 HTTP 200 部分接收后超时，执行器允许再测试候选。若第二段完整传输但未生成样本，`failed_leg=1` 与 `observed_legs=2` 可以同时成立。仅在 v1 意图、终态、资格回执一致，退出码 1、四段预扣、两段角色、计时、实收及私有观察匹配且样本数为零时，按已结束的 `transfer_failed/NONE` 处理。无法从第一段错误推断第二段未生成样本的原因。清理异常、回执缺失或矛盾仍停。保留原失败、预扣和后续被拦截的记录，不补跑。下个自然窗口另查清理和环境。回退先暂停任务，恢复上一版检查器与批准基线，不改历史。

CFIP-20261219-039：`cfip_dispatch_evidence.py` 的 `timing` 独立于执行结果。调用与回执核对后，意图在第 0 至 59 秒为 `first_minute`；调用已到第 60 至 299 秒为 `late_start`；调用准点但意图跨过首分钟为 `late_intent`。仅这三类显示 `start_to_intent_s`，不能据此把耗时归给某次网络操作。后两类仍不算准点匹配。`no_start` 无调用也无回执，`start_only` 仅有启动，`no_intent` 有终态而无可核对意图，`orphan_intent` 仅有回执，`outside_call_window` 意图越窗，`unverified_timing` 缺少对应终态或需要复核。缺启动不等于调度器未触发。只读对账，无自动补跑。

CFIP-20261219-037：`python -B tools/cfip_dispatch_evidence.py --joint-pin ENV_SHA256 --since FIRST_TICK --windows-power` 仅在本地按 Windows 实际计划时点读取两套预测。两份分别核对旧调度模块和严格组合模块摘要、执行器、环境、输入和预算。同输入却出现不同 Windows 选择时拒绝。区别 `version_drift`、`missing_projection`、`different_inputs` 和 `no_common_task`，保留各自未选原因。只有两套都选同一任务，才核对同一份调用、意图、终态及回执。时点和字节仅统计一次，分开报告候选与校准。没有预测不等于没有执行，没有调用不等于测速失败。不替换现有任务。

CFIP-20261219-033：`strict_shared` 仅用于独立对账。用 `python -B tools/cfip_dispatch_audit.py --strict-shared --record --environment-pin ENV_SHA256` 在当前批准环境中核对下一半小时预测，不自动采信指纹。只在 Windows 共同窗口选任务，校准窗只取单对校准，候选窗按续测、初测排序。独立保留侧车预算、保护时段、冷却和忙时限制，不复制 Windows 选择。旧 `shared_only` 保持续测优先供比较。合成连续续测压力下，旧策略校准 0 次，新策略 7 次、续测 6 次，共 520 MiB；未选的紧急任务不能假定已续期。不可据此迁移。

两端运行相同计划模块，只在本机私有 `dispatch-strict-shared` 留存不可覆盖的预测，不写入旧目录。复核五槽、环境、预算、库存、执行历史和截止时点；不授予下载或写入权限。`python -B tools/cfip_dispatch_audit.py --strict-shared` 仅看本地预测及回执，`receipt_only` 不代表已确认执行。用 `python -B tools/cfip_dispatch_evidence.py --strict-shared` 关联窗口调用、终态及回执；缺少调用记录不得计入。`both_idle` 不计共同执行。截止时间沿用 Windows 原计划，之后只查历史。回退停用新参数，保留原始私有预测和现有任务。

CFIP-20261219-031：`python -B tools/cfip_dispatch_evidence.py --days 2 --windows-power` 只读回看最多七个北京自然日。可加 `--since` 指定已知调度版本生效的 Unix 秒，不指定时只按当前时刻表回放，不能据此计算旧版本漏跑率。`coverage` 和预测比较分别统计。仅当系统唤醒事件覆盖整个 `[40:00,45:00)` 且没有调用或回执时标记 `sleep_covered`。`unknown_gap` 不能断言未唤醒；`unlinked_receipt` 不归给当前计划。窗口内无记录先记 `window_open`，缺终态须核查。无任务身份的桌面事件不参与归因。不可补跑、退款、授权迁移或晋级。回退只恢复审计工具及测试。

CFIP-20261219-025：四段隔离初测出现 `calibration_byte_attribution/counter_read`，表示连接字节计数不可核实，不表示生产同址校准。只有 v1 回执一致、退出码 1、完整预扣、至少两帧、每段私有观察及完整传输顺序和字节一致、最后一段未获归属时，检查器才将其视作已结束的失败。仍为 `rejected/NONE`，不退额度、不补跑、不晋级。退出码 90、清理异常、缺少回执或其他无法解释的拒绝仍须复核。下一自然时点须另核验清理与环境，回退时恢复旧检查器并暂停，不改写原始历史。

CFIP-20261219-024：同次 TLS 首条响应的 `OUTBOUND_EARLY_` 拒绝原因按现场证据区分。`TRANSITION` 为过渡连接，`IDENTITY_REUSED` 为身份复用，`BASELINE_LOST` 为原有连接记录缺失，`OTHER_ADDED` 为新出现其他连接，`NO_NEW_EDGE` 为未发现新目标连接，`UNREADABLE` 为快照不可用，`SOCKET_UNCONFIRMED` 为单连接身份或双向进展证据不足。`CONFLICT`、`UNCONFIRMED` 保留原义。任何此类结果均不发内层 HTTP 请求，不证明候选失效或路径等价。不得倒推旧记录。回退须同步恢复诊断脚本、客户端、解析器和依赖清单。

CFIP-20261219-023：`python -B tools/cfip_dispatch_evidence.py` 仅从本机核对北京当日已到的 Windows 时点。分别列出预测分歧、调用状态、意图与调用延迟、预扣和已知实收。意图延迟 60 秒起不算准点。旧预测匹配但缺少完整调用记录时标记 `unconfirmed_invocation`，不追改原始历史。`no_invocation_record` 不表示测速失败，也不能证明未唤醒。缺失字节不是零，结果不授权迁移、补跑或晋级。

014 在 `python -B tools/cfip_path_review.py --environment-pin ENV_SHA256` 后加 `--dispatch-trial`，核对本机与 `.110` 对同一批需求的计算。保留核准的环境指纹。默认关闭，不创建预测文件、调用记录或执行任务。回退时省略此参数。若需恢复程序，将本次工具及测试一起还原到 013。路径报告的 `BLOCKED` 仍按原规则返回退出码 1。

只回放本北京日剩余的半小时时点，最迟为原 Windows 任务截止时间。按每个时点重建队列和库存有效期，以稳定编号代替地址。以实有预扣和上次开始时间为起点，五种方案分别记账，各方案每地址最多规划一次候选测试或续测。假定时点准时、无额外负载，保留全部预扣，不预测新成绩或新发现。`planned_bytes` 仅含新增计划量。`missed_urgent` 按有待续测但未安排续测的非保护时点计数，同一地址可涉及多个时点。

核对两份模块、输入、每一时点的选择摘要及输出。`runtime=MATCH` 只表示试算一致。`shared_calibrations` 和 `shared_candidates` 是各策略与模拟 Windows 同时选中同一任务的次数。原始 `matched_calibration` 和 `matched_execution` 仍由独立预测与真实回执核对。版本不符、快照变动、首个时点已到、原任务已截止或旧池保护生效时停止试算。保留现有唯一执行方。

011 只在 `TLS_CLIENT_VERIFIED` 之后细分出站拒绝原因。握手后与末次复核使用同一判定。拒绝时不返回连接行，资格和校准样本增量始终为零。

| 回执 | 本次观察的限制 |
|---|---|
| `OUTBOUND_POST_UNREADABLE` / `OUTBOUND_FINAL_UNREADABLE` | 握手后或末次无法取得完整、可核验的进程快照，包括读取超时和进程身份核验失败 |
| `OUTBOUND_TRANSITION` | 进程持有非监听、非已建立的 TCP 连接 |
| `OUTBOUND_SAME_PEER_CONFLICT` | 新增多个连接指向同一目标对端 |
| `OUTBOUND_IDENTITY_REUSED` | 新行使用了基线中的文件描述符或 inode |
| `OUTBOUND_BASELINE_LOST` | 至少一条基线连接已消失或变化 |
| `OUTBOUND_OTHER_ADDED` | 存在预期新增连接以外的行，可能包含入站 |
| `OUTBOUND_NO_NEW_EDGE` | 基线未变且未见新的目标连接 |
| `OUTBOUND_FINAL_CHANGED` | 两次选出的唯一连接身份不一致 |

复合异常只返回一个原因。快照校验优先，集合比较依次判断输入异常、同址竞争、身份复用、基线变化、其他新增和无新增。无法分类时保留 `OUTBOUND_DELTA_AMBIGUOUS`。旧回执不补推原因。多次诊断不能合并为一次证据。回退时停用 `--observe-tls`，必要时一并恢复 010 的驱动、两份辅助程序和依赖清单。

010 在 TLS 诊断取锁前用 2,048 字节合成数据核验编解码，输出写入 `/dev/null`。`TLS_CODEC_UNAVAILABLE` 表示本机工具检查未通过，尚未创建目录或连接。检查 Bash、`base64`、`wc`、`tr` 及脚本摘要。VM36 的正则重复次数上限为 255，较大的长度约束使用整数比较。要求 Base64 规范编码、解码后 6 至 2,048 字节，拒绝截断、额外字符及异常填充。校验失败时不写入 SOCKS 连接。停用 `--observe-tls` 即可回退。

009 可在 `--observe-tls` 后附加 `--align-health`。预检后，VM36 仅被动读取已公布的健康记录，最多等待 60 次一秒间隔。记录须完整、五槽首测正常且年龄小于 90 秒。记录年龄不超过 25 秒时结束等待，给回程和锁内复核预留四秒。时间回退、异常记录或下一帧到达过晚时跳过。`health_phase=skipped` 时没有发起握手，`ready` 仍需核对实际诊断回执。等待结束后再核对保护时段和 120 秒预检有效期。五锁仍只尝试一次，原来的锁内 30 秒健康限制及 20 秒执行上限不变。停用该参数即可回退，未修改定时任务。

CFIP-20261219-007 的只读复测回放先核对完整跨日复测是否有可用时点。排除保护期、校准时点、库存截止前不足 350 秒或仅剩 350 秒的窗口，并保留当日后续校准预算。次日只核对时点，不预支额度。若同一候选无法安排完整复测，当前仍有续测窗口和预算，可规划一次两段试验。`renewal_only` 表示已规划试验但跨日验证仍缺失。已有 `inventory_deadline` 的记录保留原原因。每次回放按当前快照估计，未来任务竞争仍会影响排期。

008 的 `python -B tools/cfip_path_shape.py --environment-pin ENV_SHA256 --observe-tls` 单独运行一次，沿用 006 的五锁、时间保护、固定地址与清理要求。维护机需要 Python 3.10 及以上、TLS 1.3、ALPN 和 Ubuntu CA 包，VM36 需有 `hexdump`。仅在内存中核验握手，不记录握手数据，不加入定时任务。006 和 008 的 `http_requested=false` 只描述测速站内层请求。生产预检会读取 Cloudflare API，外层 WebSocket 建连也可能产生 HTTP Upgrade。健康文件须为单条完整换行记录，额外内容、空字节及截断均跳过。

驱动先校验 Shell 和 TLS 客户端的固定摘要，再绑定当次传输摘要。取得五把锁后检查 VM36 本机最近一次五槽健康记录。仅当五槽首次检查均正常且记录年龄在 0 至 29 秒内才进入临时准备阶段。远端执行上限为 20 秒。遇 `INGRESS_LOCK_UNAVAILABLE` 或 `HEALTH_WINDOW_UNAVAILABLE` 即跳过。通道退出等待上限为 5 秒，必须确认无额外输出且已到文件末尾。

`client_tls_verified` 仅表示客户端在原回环连接上完成 TLS 验证。`peer_acceptance_verified` 始终为假。`TLS_UNCONFIRMED` 无法核实握手。`OPEN_COUNT_AMBIGUOUS` 表示全机打开计数偏离预期。`LOCAL_TLS_DELTA_OBSERVED` 也不能确认外层请求归属或出口。异常时复核两端临时目录及五槽，禁止用另一次运行补证。回退时停用该参数，必要时将驱动与 Shell 一起恢复至 007。

CFIP-20261219-006 的 `python -B tools/cfip_path_shape.py --environment-pin ENV_SHA256 --observe-connect` 仅用于单次诊断。先核对环境、五槽及原有任务时间保护。沿用入口检查的五把锁及临时目录清理。请求限于现役回环 SOCKS 和项目固定下载域名的 443 端口，发出一次 CONNECT 后不发送内层 TLS 或 HTTP。不得作为自动重试或其他目标的通用入口。

`LOCAL_CONNECT_DELTA_OBSERVED` 表示本机观测到与预期相符的连接变化。`PRECONNECT_UNSTABLE` 在请求目标前停止，`CONNECT_UNCONFIRMED` 表示回复或入口计数不符，`OUTBOUND_DELTA_AMBIGUOUS` 表示进程连接变化不唯一或无法复核，`OUTBOUND_TUPLE_UNCONFIRMED` 表示内核身份、标记或跟踪信息不完整，`OPEN_COUNT_AMBIGUOUS` 表示存在未解释的打开计数。全部结果对资格贡献为零。回退时停用该选项并一起恢复 005 版客户端与诊断脚本。

CFIP-20261219-005 的 `python -B tools/cfip_dispatch_replay.py` 仅在本机计算合成北京日，无网络和文件读写操作。空队列、持续初测、每半小时有一个 15 分钟后过期的续测，分别从当日零消耗开始。各策略独立记账，假定每次计划均扣足费用且无冷却以外的竞争。`calibrate` 是午夜起算的分钟列表。`shared_calibrations` 和 `shared_candidates` 只计同一时点与模拟 Windows 的计划完全一致的次数。`missed_urgent` 仅指非保护时段未选中的模拟紧急续测。

`sidecar` 沿用当前半小时计划。`aligned` 在共同窗口调整初测和校准顺序，仍优先续测。`shared_only` 只在共同窗口采用此顺序。`reserved_slots` 保留校准时点并为后续每个共同窗口预留校准 40 MiB 或候选 80 MiB，取现有分时余量和预留后余量的较小值。共同校准窗口优先校准，其他窗口按续测、初测顺序使用余额。该策略可能放弃即将到期的续测。停用回放工具即可回退。原始预测、正式调度和迁移验收均不使用模拟结果。

CFIP-20261219-003 的 `python -B tools/cfip_path_shape.py --environment-pin ENV_SHA256 --observe-ingress` 为可选的本机主动协商。沿用已核准的环境、制品和时间保护。执行前按先后顺序非阻塞取得健康监测锁和四把项目锁，缺锁或遇忙返回 `INGRESS_LOCK_UNAVAILABLE`，不暂存程序。只向 VM36 的 `127.0.0.1:1070` 发送方法协商，不发目标或 CONNECT。`LOCAL_GREETING_OBSERVED` 只核实这次调用端和入站，`INCONCLUSIVE` 表示未能证明。异常退出时检查临时目录。此前的被动检查不启用此选项。回退时停用该选项并同时恢复 002 的审计脚本和驱动。

CFIP-20261219-001 让 `python -B tools/cfip_dispatch_audit.py` 在原有 `history.counts` 旁列出 `selection_gaps`。每行给出两个调度器当时存下的选择或跳过原因和次数。`both_idle` 表示双方都跳过，`windows_skipped` 和 `sidecar_skipped` 表示只有一方跳过，`different_layout` 表示任务类型不同，`different_identity` 表示同类型任务编号不同。各行之和等于 `no_common_task`，仅覆盖近七天已到时的有效预测。缺少执行回执的共同任务仍按 `missing` 统计。这个明细不推断调度器是否实际唤醒，也不修改原预测或历史资格。

055 在只读路径评审的 `calibration_attempts.seven_day_monitor_waits` 中细分七天内的 `health_lock`。只解释与当前执行器相同、未预扣、无传输且回执一致的校准。错峰等待满 52 秒、取锁等待 0 秒记为 `health_phase_deadline`，此时尚未尝试取锁。取锁重试满 20 秒或已重试且合计达到 52 秒记为 `health_lock_deadline`。旧执行器、缺计时或计时相互矛盾记为 `health_wait_unknown`。三项都属于原 `busy` 计数。保留原始回执、等待上限及冷却时间。

054 只在下一计划窗口重新检查传输前检失败或库存周期过旧的情况。原窗口必须没有轮测意图、结果或资格记录。同一时点禁止重试。`requires_review` 表示该次调用仍需复核。原始记录缺失、清理异常、环境指纹变化或身份冲突时暂停后续调用。

兼容旧格式时仅接受新版记录之前的连续历史。后续须有同一核准环境、当前执行器的完整四段隔离复测或完整校准回执才能继续。旧记录不补写资格，后续成功也不能消除新版异常。已核实的失败仍保留预扣和原始原因。切换前先对账，保持唯一执行方。

053 的 `python -B tools/cfip_rotation_watch.py` 默认只读北京时间当天的调用记录。切换现有唯一 Windows 任务时，核对包装程序、原轮测及其依赖的核准版本，使用 `--scheduled ENV_SHA256 --once`。包装程序在同一进程内调用原版 `cfip_rotation.run` 一次，沿用其预检、互斥、资格与预扣。此前的旧命令不再单独执行。最后窗口为北京时间 2026 年 12 月 20 日 21 时 40 分，第 45 分钟起跳过。

每个时段在本地私有 `CFIP-110/invocations` 只发布一次开始和结束记录。`no_invocation_record` 只能说明缺少本地启动记录。`no_terminal_record` 表示已启动，结束状态未确认。`blocked` 配合固定原因区分历史、前检和执行异常。跨日核对历史时，开始和结束记录缺任一份均暂停新调用。未确认或清理异常先独立检查，禁止重试当次。与 `rotation` 的下载意图、结果及资格回执分开对账，不补写过去的时段。回退仅在下一未使用的窗口恢复原任务入口，保留全部记录。

052 修复了 051 通过常规 Linux 测试后在 VM36 上检查失败的问题。现场 `jq 1.8.1` 未编入 Oniguruma。接收端检查只使用基础字符串、字符码和长度运算，仍拒绝非法标签和重复 Host 来源。复核时先用虚构域名覆盖通过和拒绝两种结果，再读取固定环境。无需安装正则库。失败时保留原有静态检查，接收端状态记为未知。

## V3.4 只读路径复核

051 可选执行 `python -B tools/cfip_path_shape.py --environment-pin ENV_SHA256 --receiver`。沿用已核准环境，前后核对配置、进程和五槽。仅在 VM36 内比较 WebSocket Host 的默认域后缀、它与 TLS SNI、拨号域名及测速对象主机名是否相同。重复 Host 来源、格式异常、字段多余或环境变化须停止。结果为布尔值，禁止记录主机名、路径、标识符、密钥或代理配置。检查不发起测速，仍包含原有业务状态和 DNS 只读查询。省略该参数即可回退。

两项后缀均为假时，需在管理端核对自定义域、路由与当前生产部署。即使后缀匹配，也不能确认项目所有权、生产版本、实际拨号 IP 或下载归属。保留 `deployment_verified=false` 与 `request_binding_verified=false`。此项不会更改轮测、资格或接管。

050 起仅完整的 `LOCAL_TUPLE_OBSERVED` 回执返回 `local_reverse_tuple_matched=true`。其他情形返回 `null`，用 `status` 区分未检查、证据不足或套接字标记异常。049 及以前的 `false` 也不能作为地址不符的依据。

两份 Linux 日志分别核对直连和网桥的 `socks_stage`，各须同时出现 `caller_verified=1 accept_only=1 new_edge=1 peer_matches=1 swapped_callers_rejected=2`。它与 `ambient_marked_veth` 共用一次请求，不能重复计数。另检查并发拒绝、错误设备与端口、背景流、清理回执及生产配对零增量。回退时同步恢复 049 的断网实验、核验模块、测试及诊断读取逻辑。

048 以 `python -B tools/cfip_path_shape.py --environment-pin ENV_SHA256 --observe-local-tuple` 单次核对现有连接。沿用 042 的制品摘要、受保护时段和清理要求。额外读取两次 VM36 本机连接跟踪表，须具备双向计数。仅 `LOCAL_TUPLE_OBSERVED` 表示观察到对称记录。`INCONCLUSIVE` 无法判断具体原因，不得据此断言存在地址转换。旧 `--observe-socket` 的 `local_reverse_tuple_matched` 为空。退回 047 时同步还原驱动和 Shell 文件。该选项不接入轮测或资格账本。

047 在每份 Linux 日志中分别核对 `topology=direct` 和 `topology=bridge`，每组应有五个对端匹配、三个接口计数样本、六项实验和清理回执。两组均需 `production_pairs=0`。一组缺失时禁止采用另一组代替。回退到 046 的直连实验即可，无生产操作。

046 要求 `link_counts` 同时出现 `same_peer_background=2 paused_delta=0 caps_dropped=1 raw_send_denied=1`。计数上限和零丢包要求在每次内核统计读取时核验。任一值缺失时检查计数进程退出码和断网拓扑，不能跳过控制项。回退时将 045、046 的实验改动一起撤回。

045 的 `link_counts` 仅在 Linux CI 的 `test-cfip-marked-route.sh` 内执行。在两个 Linux 日志中检查普通入口、受限入口、同址背景流三个场景均完成，错端口、错设备及观察丢包均为零，保留原有 `device_witness` 和接收端核验。清理顺序为独立计数容器、客户端、接收端。回退时整体撤回本次实验改动。VM36 无需安装或启动该程序。

044 起先检查 `status` 和 `trusted_reasons`。v1 观察器无法签发会话级证据，结构完整的阻断报告输出 JSON 并返回 1。若只收到 `CFIP_PATH_REVIEW=BLOCKED invalid or unstable snapshot`，丢弃本轮，不能把缺失快照计成零样本。`legacy_status`、`legacy_reasons`、`legacy_pairs` 和 `legacy_missing_pairs` 单独描述旧统计。`trusted_pairs` 和 `trusted_missing_pairs` 才用于可信进度。`review_snapshot_changed` 要求重新核对新增材料。来源真实性和独立性均须另行核实。

CFIP-20261219-013 起，`legacy_hot` 保留 VM36 原有稳定池的 `final`，`verified_hot` 只统计有会话级证据的热备，v1 无法签发此资格。旧报告缺少 `legacy_hot` 时，原 `verified_hot` 只能作旧池记录。`windows_legacy_hold=true` 表示按当前快照旧池达到三个，原 Windows 计划调用将因 `reserve_target_met` 暂停。核对实际调用回执后再记录跳过。此标记不证明热备验收通过，也不用于提前结束任务或补跑下载。计划容量仍为假设上限。

`windows_capacity.minimum_shortfall` 假设以后所有可用时点都能产生可信配对。`legacy_minimum_shortfall` 仅供对照。现有观察器下可新增可信对数看 `trusted_additional_pairs_with_current_observer`，实际仍缺的数量看 `trusted_shortfall_with_current_observer`。不以日程容量推断资格或延长计划。回退时停用新版只读报告，保留账本，旧版状态与退出码禁止用于准入。

042 仅在单次人工诊断中运行 `python -B tools/cfip_path_shape.py --environment-pin ENV_SHA256 --observe-socket`。默认关闭。先核对固定环境、五槽及原厂配置投影。在 `.140` 临时编译固定摘要制品，经本机再次校验后传送到 VM36 私有 tmpfs 目录。目标主机检查内核和挂载选项，逐次复核制品。只读现有一个 IPv4 套接字，检查后立即删除制品和空目录。禁止加入定时任务。该选项会写入临时文件，不变更安装目录或持久配置。

`SOCKET_OBSERVED` 表示内核身份及标记可核实。`MARK_ABSENT`、`MARK_MISMATCH` 或 `INCONCLUSIVE` 分别表示缺标记、标记不一致或检查无定论。检查中断、异常输出或退出失败时不采信结果。检查 `.140` 的 `/tmp/cfip-compat.*` 和 VM36 的 `/tmp/cfip-kdiag.*` 有无本次遗留。确认临时目录归属及摘要后仅移除本次文件及空目录。停用该参数即回退，保留原始账本和所有保护。

041 在 `cfip_path_review.py` 上新增 `--witness PRIVATE_JSON --witness-pin OBSERVER_SHA256`，可先对首组校准独立核对。文件保存在仓库外。摘要按 `cfip_inventory.encode` 生成的规范 JSON 计算，经独立渠道核准，禁止从待验文件自动接受。两项必须同时提供。材料缺段、重复、环境不符、出口变化、来源不明时停止评审。工具可验证摘要及字段一致性，来源真实性和独立性另行人工核验。

| `cfip.path.witness.v1` 字段 | 私有材料约定 |
|---|---|
| `schema`、`environment_sha256`、`evidence_sha256` | 版本、获准的现场环境和本次完整评审快照 |
| `sources` | `binding` 与 `egress` 分别填写经核准的观察来源标识摘要，须能追溯不同来源。禁止用全零、环境、执行器、配对、账本或流摘要代替 |
| `legs` | 按快照中有效校准回执和每次的原始采样顺序列出每一段。每段包括 `binding`、`egress` 两份观察 |
| 两份共有字段 | `task_id`、`observation`（响应摘要加冒号及从零开始的段号）、`peer`、`epoch`、`role`、`matches`（整数 1）、`socket_sha256`（含命名空间、进程代次、连接端点与内核 cookie 的同一身份摘要）、`raw_sha256`（各自原始记录的不同摘要） |
| `binding` 专有 | `flow_sha256` 对应账本中的流，`request_sha256` 对应独立观察到的请求身份，`reused` 为布尔假 |
| `egress` 专有 | `path_sha256` 描述实际出口和转发条件，排除单次连接的动态字段。整批校准必须一致，含四段中的两对及不同任务。按连接计算的增量 `rx_bytes` 至少覆盖正文，`tx_bytes` 为正。完整正文仍由原回执独立验证 |

`cfip.path.review.v2` 在下述 v1 格式上增加 `witness_sha256`，同时传入评审与观察文件和各自的外部摘要。工具只比对批准时的材料，新增数据单列。`legacy_metadata_only` 表示旧版评审仅回放元数据。`CONSISTENT_ONLY` 只说明逐段比对一致，不授权调整静默条件或晋级。回退时恢复上一版只读工具和测试，保留原始私有记录。

即使两份材料一致，`source_authenticity_verified` 和 `independence_verified` 均为假。评审人需要分别核验来源身份、原始记录和采集边界。若出口变化，应核实变化原因，按新的转发条件重新校准。禁止挑选原系列中的部分记录凑数。

040 增加 `--windows-through 2026-12-20 --windows-since 1797535650`。第二项是本轮已核对的配置更新时间，单位为 Unix 秒。它只限定当日历史统计，不改变冷却、预算、未来容量或原截止时间。下一版按实际更新时间核验后另行指定。省略 `--windows-since` 可回放全天。回退时恢复路径评审工具与对应测试，保留原始账本。

`today_elapsed` 对已关闭的五分钟窗口逐项分类。`in_window_intent` 表示时间和模式相符，`other_in_interval` 表示同一半小时内有窗外意图，`mode_unverified` 表示任务类型不符或未知。无意图时仅在既有记录能覆盖全部五分钟时标为 `cooldown_entire_window`，其余为 `unexplained`。各类均无法证明调度器曾经唤醒。判断实际下载须另查完整回执。禁止根据缺项补跑。

039 在双端断网实验中检查 `post_binding_open`。核对独立持有两个端点、主动和被动各新增一次、旧连接拒绝、中段复核、接收端匹配、清理成功和生产配对零增量。需与 `ambient_marked_veth` 的短连接拒绝及 `device_witness` 的双向计数同时通过。只在隔离 CI 中运行，回退时一并恢复实验客户端、核验模块、负例及断言。保持生产观察器不变。

038 在 `cfip_path_review.py --environment-pin ENV_SHA256` 上增加两个可选项。`--observe-hooks` 使用 VM36 现有的 `timeout`、`nft -j list chains` 和 `jq`，只返回 `netdev` 收发钩子数量。缺少 `nft` 时报告 `UNAVAILABLE`，缺少任一方向时报告 `MISSING_HOOK`。即使 `PRESENT_UNVERIFIED` 也不能确认请求或出口。格式错误、读取失败和数量漂移会阻断检查。数量相同无法检测同数量的规则替换。

`--windows-through 2026-12-20` 按北京时间估算截至指定日的单对校准上限，最长覆盖含今天的七个自然日。扣除已占用的半小时、已过 45 分及冷却后无机会的时点，按当日预扣和 780 MiB 计划限额限制。后续日期按满额度估算，未预判其他任务占用、失败、证据过期或环境变化。`minimum_shortfall` 仅是数量缺口下界。`today_windows_without_intent` 只表示没有对应半小时意图，无法判定调度原因。两项均不参与证据摘要、下载、调度或审批。移除参数即可回退。

037 的 `device_witness` 只运行在 Linux CI 的断网实验。需要 `nft` 的 JSON 输出和内核 `netdev` 收发计数支持。只把工具复制到实验目录，计数表随实验结束清除，失败时销毁独立网络命名空间。核对 3 条受测连接、两类错误对照零字节、独立源站匹配、生产新增样本为零及容器清理结果。缺工具或计数不可用即阻断。不要在 VM36 上运行这组测试。回退时同步恢复实验脚本、验证函数、工作流及 CI 依赖登记。

036 的 `python -B tools/cfip_path_shape.py --environment-pin ENV_SHA256 --observe-accounting` 在已核准的环境下进行一次被动核对。需要支持 `pipefail` 的 shell、`cat`、`awk`、`timeout`、可读的 `/proc` 表及已开启的 `nf_conntrack_acct`。工具不会开启内核选项或修改服务。两帧各读四遍连接跟踪表，约间隔两秒。只回传计数。不要接入生产定时器。

`warmup_gaps` 统计每帧前两次读取至少缺过一次的同址连接数。`missing` 统计后两次的同类缺口。存在后两次缺口时 `complete=false` 且 `moving=null`。`moving` 只比较两帧中端点及 inode 都相同的连接，双向任一计数增长即计入。不同端点的新增与消失单列。数据冲突、端点复用时 inode 变化、进程变化、计数倒退或读取失败则拒绝整次检查。`complete` 仅表示计数可对照，不证明请求归属、套接字 cookie 或出口。移除该参数即可停用检查。

035 的 `ambient_marked_veth` 是 Linux 断网用例。检查两条背景连接传输、一次新请求独立匹配、一次短连接干扰拒绝及清理。接收端须等客户端确认后退出。任一检查失败时保留日志，暂停采信实验结果。回退需一起恢复实验脚本、下载夹具、观察模块和单测。无需更新生产轮测组件。

033 在 `cfip_path_shape.py` 增加可选参数 `--observe-shared`。与 `--environment-pin` 合用，前后复核 `26.12.13-1` 的三个原厂文件、进程代次、环境和五槽。VM36 读取 `/proc` 并仅返回两帧汇总与命名空间打开计数增量。需要 `awk`、`sha256sum`、`timeout` 及可读的进程描述符信息。`DIAGNOSTIC_ONLY` 始终不允许下载、晋级或变更服务。摘要不符、读数缺失或计数倒退时阻断本次观测，按发布标签重新审核，不自动接受新值。停用该参数即可恢复原静态核对。不得把该选项加入下载调度。

032 的 `shared_marked_veth` 只在 Linux 断网测试运行。两条已分别绑定的连接必须各完成 20 MiB，随机回执与远端接收端逐条一致。另两条同时拨号要在发送 HTTP 前终止。原有 `marked_native_veth` 两条独占连接也须全部通过。无独立旧连接证据时保留现有生产保护。回退时一起恢复实验脚本、离线观察模块和对应测试。对生产无需操作。

031 起 `cfip_path_review.py` 在 `calibration_attempts` 中分别报告七日尝试、执行器版本数、当前连续序列和其中缺少完整环境的尝试数。失败回执只按可重新核对的任务、结果和摘要归类，不赋予环境或成绩。执行器或已核实环境变化后重新累计。保留旧版账本，按完整历史检查流量证据重复、预扣和冷却。回退时一起恢复只读评审和复测模拟工具，重新核验评审摘要。

028 的 `tests/test-cfip-marked-route.sh` 在 Linux CI 使用固定摘要镜像和原版 Xray，需 `ip`、`nsenter`、`openssl`。仅在两个新建且与主机隔离的网络命名空间之间建立临时 veth。客户端受限于 `NET_ADMIN`，不挂载生产资料。检查 `marked_native_veth` 的两端回执、错误标记拒绝、生产配对零增量和清理结果，并核对无特权组的 `missing_mark_rejected`。回退时一并撤回测试、依赖及观察器变更，无需操作生产服务。

027 的 Linux 断网检查在 `shared_native_tls` 中输出同址竞争的 HTTP 请求字节数、独立握手核验、漏观测拒绝及源站差异数。三次使用独立进程，只有已核实握手的实验允许保留观察结果。生产配对增量须为零。回退时一并撤回离线观察器及对应测试，无需调整定时任务或生产程序。

`python -B tools/cfip_path_shape.py --environment-pin ENV_SHA256` 核对已审核的轮测程序、环境、五槽和生产配置，使用 VM36 本机 `jq` 在内存中比较受限原生直拨方案。`ip -j -4 route get` 只查询当前地址的标记与无标记路由。`SAME` 和 `DIFFERENT` 均只说明两次复核的选路结果，不能替代真实连接。`STATIC_ONLY` 不启动执行器、不下载、不晋级。环境漂移、配置结构不符、选路不稳定或输出不完整会阻断本次核验。停止使用该命令即可回退。

在具备现有受限读取权限的维护机运行 `python -B tools/cfip_path_review.py --environment-pin ENV_SHA256`。使用独立核准的环境摘要，禁止从本次输出自动更新。工具读取原有生产审计、库存、资格和预算。前后快照不一致时丢弃本轮。命令不调用下载、修改仓库外账本或签发资格。

`coverage` 表示样本或时段覆盖不足，`deviation` 表示偏差或趋势超限。`legacy_status=PENDING_REVIEW` 仅表示历史统计条件已满足。`session_pairs=null` 表示当前来源无会话级观察能力。`other_reserved_bytes` 是总预扣减去本机可核对预扣。`forecast` 仅模拟当天剩余时段，不承诺待测任务已经执行。

评审人从独立来源取得原始材料，检查[八项条件](cfip-v34-path-review.zh-CN.md)，按 `cfip.path.review.v1` 提供 `schema`、`evidence_sha256`、`checks` 和 `review`。内层 `cfip.review.v2` 绑定批准时间、有效期、环境、校准回执和配对。使用 `--review PRIVATE_JSON --review-pin APPROVED_SHA256` 同时传入文件和独立渠道已核准的规范摘要。`REVIEW_ONLY` 只确认材料一致。`newer_evidence=true` 时核对新增样本，不把历史审批扩大到新材料。

回退时停止使用新报告与离线规划工具，保留原始回执。无需修改 VM36、`.110`、PassWall、Xray 或 DNS。登记文件位于 `docs/releases/`，每次登记触发两套 CI，记录实际提交和 PR 两种事件的结果。失败记录不得用后续通过的编号替换。

## V3.3 跨机排队核对

CFIP-20261218-012 的 `cfip_dynamic.py --audit --compare-sidecar --check-environment` 从资格账本的当前 L2 明细重建隔离分档和续测回放。只有匹配当前环境、父回执及有效期的四段成绩能进入两段试验计划。未复核环境时 `isolated_environment_checked=false`，顶层隔离分档不计数。历史查询和调度输入保留，队列中的提议不代表资格。实际续测仍须通过 VM36 预扣前环境核验。

现场 Xray 26.11.9 未启用 API。核对原厂 `XTLS/Xray-core` 的 `v26.11.9` 中 `app/router/command/command.proto` 及 `app/stats/command/command.proto`，路由目标和出站标签无法单独证明实际拨号套接字归属。VM36 未发现 `conntrack`、`ss`、`tcpdump` 命令。`/proc` 快照存在观测间隙，维持同址活动、观测缺失及全局计数异常拒绝。`window_changed` 发生在预扣前时不产生测速结果，不补跑、不退款。

CFIP-20261218-002 在同址生产段下载前核对两次连接跟踪表，并在结束后复查两次。仅接受已存在的 `TIME_WAIT` 消失、本次两条连接正常结束。新增已关闭连接、复用、读表失败或终态不符时拒绝。`scope_unverified` 表示终态无法核实。`dial_counts.target` 和 `other` 仅在相加等于新出站总数、其他连接数等于异常数时报告。旧回执不补填。快照通过不能解除全局计数保护。回退时等当前组结束，按登记恢复同版本四个模块，保留原预扣和回执。

062 的 `qualification.current_calibration` 仅统计最近一次明确环境中断之后的本环境样本。未检查实时环境时为空。`missing_pairs`、`missing_periods`、`missing_peak` 指明距 20 对、三个时段和晚高峰的缺口。`first_expiry` 为最早一组样本的七天截止时间。空集偏差为空，全部统计只供评审。`calibration` 仍是按指纹分组的七天历史，可能包含配置恢复前的样本。环境核验明确失败即使没有新指纹，也中断当前覆盖、隔离成绩和续测比较，已批准的评审需重新核验。

061 仅在现役同址校准中识别已完成的回环连接。采样前正文必须完整，调用方、实际出站和回环至少有两帧一致进度。仅当原回环端口出现唯一无队列的 `TIME_WAIT`、旧连接完整且无新增活动连接时允许正常结束。终止帧不增加证据，重新出现连接、空表、同址竞争、所有者缺失和计数异常继续拒绝。最终仍核对全机计数、对端、字节、摘要与环境。下载前的忙碌判断保持原样。

060 的 `CFIP_DYNAMIC=BLOCKED stage=...` 仅报告失败阶段。`slots_start/end` 和 `environment_start/end` 分别为前后读取，`environment_changed`、`slots_changed_or_stale` 表示复核不一致或超时。`budget`、`inventory`、`rotation`、`sidecar`、`sidecar_projection`、`legacy`、`qualification` 分别检查预算、库存、轮测历史、实时计划、预测、旧资格和新账本。失败时不产生审计结果，不消费测速预算，不自动重试。

059 的 `qualification.candidates` 按有效库存顺序列出五日内最后一次非跳过的测量、库存截止和 L2 原始截止时间，时间均为 Unix 秒。`unmeasured` 仅表示新账本缺少该次测量，`test_failed` 表示未取得 L2。`gaps` 与各档 `replay[].gaps` 需合看。`reviewed_until` 是库存、成绩、评审及绑定校准样本中最早的截止时间，后续失败、环境漂移或换槽可提前失效。各档回放布尔值求和应与汇总一致。此报告不签发生产资格。

056 的 `qualification.renewal_followup` 对照两段试验与其后首个实际复测。须有同环境、同现役、未过期的四段父记录，后续独立四段须在试验到期前完成。分别统计各档持续达标、跌破、改善和持续未达标，单列中断、过期、缺少父记录、环境变化和待验证。已确认的预扣前跳过不算实测。延时复核受时段影响，不能替代同时段独立验证或授予生产资格。传入 `--check-environment` 时，`qualification.isolated` 只保留最近一次环境变更后与当前环境一致的有效成绩。顶层 `isolated` 自 012 起采用文首的账本口径。

058 的 `transfer_phases` 按段号与角色列出 TLS 就绪时间（含 SOCKS）、首字节时间及两者之差。响应阶段从首个响应头字节计至结束，`response_MiBps` 使用实收正文计算，仅用于查找瓶颈。矛盾、缺失、额外字段或无法核实的数据不采纳。历史回执不补填，残缺正文不进入资格或配对统计。

057 只允许隔离初测、隔离续测及被动观察与健康快照共享已有的同步读锁。其余三把锁独占。生产校准仍独占监测锁及四把项目锁。同步写入、重复测速冲突时跳过。锁缺失或异常时停止隔离任务。按需执行器回退前等待当前任务退出。

055 的 `private_opens` 仅记录独立测试前两次生产快照之间的全机 TCP 新建数，不能证明某个请求的归属。独立进程每个有效帧需在文件描述符清单前后确认同一对已建立 TCP 连接，不允许额外非监听 TCP 套接字。生产入口和同址校准仍需原有全机计数、一致快照和字节证明。执行器摘要改变时重新校准，禁止从旧回执回填。

054 的 `CFIP_ROTATION=BLOCKED preflight=...` 表示任务意图登记前未通过。`layout_unverified` 需要核对入口，`audit_*` 需要检查旧资格审计及其维护通道，`slot_dns_*` 需要核对该槽三路解析，`snapshot_*` 需要检查快照和维护通道。出现重复审计字段时拒绝整次读取。不得据此补跑或推断在用地址失效。

053 只允许观察器完整、双向队列为零、远离目标和 1070 的既有关闭连接按原状态留在快照中。端点或状态变化、缺失、新连接和同址竞争仍须拒绝。052 的 `common_tick_projection` 是冻结当前输入重新计算当日下一次共同选单，`projected=true` 不得替代实际调度验收。过了当日最后一次共同选单返回空值，次日须重新读取预算。

050 起，`rejected_windows` 按顺序列出本组预扣前丢弃的窗口。`transient_scope` 中 `edge` 为所测对端，`inlet` 为本地 1070 入站，`other` 为其余同进程连接。三类合计必须等于该帧过渡连接数。`other` 仍可能与业务相关，不能作为放行依据。观察失败不计入校准、续测或正式资格。回退时一并恢复 049 的 Shell 执行器和 Python 解析器，保留历史账本。

049 起，现役校准和被动检查在预扣前遇短暂连接或字节变化时可丢弃旧窗口并重新取样。最多八次尝试，重试须在十五秒内开始。最后一次仍需完成全部观测，持续繁忙或必要计数缺失时退出。此机制不会重试已开始的下载，不能消除同址竞争。全局连接变化仍参与保护，直至有独立的逐请求归属证明。

048 起用 `python -B tools/cfip_dynamic.py --audit --check-environment --compare-sidecar` 核对实时环境。前后两次读取 VM36 指纹并复核五槽，不下载测速对象，不建立代理入口。`pending_pairs` 为七天内所有环境的历史配对，`current_pairs` 只统计最后一次观测到环境不一致之后的同环境配对。未检查环境时后者为空。期间未被观测到的短时变更仍需结合升级审计核实。

只读评审回放同时提供 `--review FILE --review-pin SHA256`，摘要须来自独立评审方，使用项目规范 JSON 计算。上次批准前的旧成绩不追认。评审缺项、指纹或五槽变化、评审过期均阻止回放。`review_checked=true` 仅表示回放校验通过，不签发生产资格。回退 048 时一起恢复同一提交的执行器、解析器和审计工具，并重新校准。

047 被动窗口遇到 `opening`、`closing`、`reuse`、`lost`、`competing` 或 `activity` 时丢弃该窗口。短暂异常后必须重新获得完整连续观测；同址竞争和归属不明仍拒绝。046 已部署的监测循环独立管理。回滚时停止该循环并等采样锁、循环锁释放，核对备份清单，按受限发布流程恢复并复核五槽。无需重启 PassWall 或 Xray。

043 起按门槛拆开初筛达标数 `screened`、初筛至少两天且全通过数 `inventory_stable`、原策略独立评审后稳定数 `reviewed_stable`。`targeted_only` 是跨日定向复测实验的净新增数，`targeted_replay` 是去重合计，两项均不下发资格。

定向复测实验须满足初筛成功率 100%，同一库存有效期内，独立批准后至少两次完整四段测试，环境及现役一致。前一次完成和后一次开始分属不同北京时间自然日，首次与末次开始至少相隔六小时。中间任何有效测试失败、降速不达标或仅两段续测都不能用来拼接两次成功。旧记录只参与稳定性比较，最近一次实测六小时过期即移出。该策略仍待生产数据比较。

041 起，`.110` 影子预算预测保留故障 200 MiB 和其他 44 MiB，另为尚未进入的早上、下午、晚高峰各留 160 MiB。每个时段开始后释放对应预留，续测仍优先。正式同步保护时间及跨日限制同样用于续测预测。`coverage_replay` 从当日零消耗模拟 48 个时点，固定有或无初测需求，每次计划均计费，不假定成功。它只检验排队容量，无法保证忙时获得样本。现行 Windows 执行器和 VM36 实际预算账本未改。

035 的 `--window` 使用前后两份 TCP 表核对同址连接及 inode。中间首次读取只做预读，后两份必须分别覆盖所有既有同址连接，每份都有唯一双向计数，所有可见计数一致。禁止跨表拼接或沿用上一帧。`counter` 表示必要读数缺失，`duplicate` 表示重复，`invalid` 表示连接状态、反向地址或计数字段异常，`activity` 表示计数变化。出现任一异常即丢弃该帧。通过被动检查仅表示可以重新检查主动校准条件，不授予资格。观察器随任务通过标准输入运行，无常驻安装。

033 引入只读评审格式 `cfip.review.v2`。独立评审绑定已完成的校准账本摘要、原始配对和六项环境指纹，同时设置批准及失效时间。评审摘要由评审方通过独立渠道固定，执行器不得自行生成批准。批准后产生的完整四段候选回执可参与认证策略回放，无需预先知道未来候选回执摘要。批准前成绩和两段续测均不晋级，期间环境改变即要求重新校准。该接口仍只输出回放，`production_authorized=false`，尚未接入生产资格或 DNS 写入。

`python -B tools/cfip_dynamic.py --audit --compare-sidecar` 先读取 VM36 五槽和预算、有效库存及历史意图，再由本机与 .110 对相同输入计算三个队列。只通过标准输入加载已核对的计划模块，不写文件，不启用定时器，不执行下载。检查 `sidecar_audit.runtime`、模块摘要、两端时差及 `selection`。`both_idle` 不计有效选单，`same_task` 表示同一时点选择一致，`different` 对照 `dispatch.choices` 核查周期与优先级差异。该操作验证计算一致性，无法证明 .110 已具备独立采集和下发能力。

迁移前核对签名安装范围、数据交付、VM36 受限任务接口、单执行方、跨日账本和故障回退。禁止直接增加第二个下载定时器。预扣前发现同目标连接时保留忙时跳过，仍需独立验证原厂路径归属。

## V3.2 五槽直连观察

`python -B tools/cfip_health_release.py FULL_SHA` 只在 VM36 临时目录复核四文件和五个 HEAD。首次安装增加 `--install`，校验制品登记、Git 树及两项 CI。安装前基线为目标目录、服务和临时状态均不存在，冲突时退出。首次启动后独立核对清单、进程、至少两次连续记录再启用开机启动。

`/etc/init.d/cfip-health` 独立运行。每分钟检查五槽三路解析和固定 HTTPS 目标，超时上限 52 秒。`/tmp/cfip-health/latest` 记录最近一轮，每槽为结果及尝试数。`history` 与 `previous` 各约 1 MiB，状态切换写系统日志。读数超过 120 秒视为未知。`check_monitor` 查监测器及 DNS，`verify_forwarding` 复核真实转发，`check_shared_upstream` 查共享出口。均无换槽权限。

撤回前核对 `/etc/init.d/cfip-health` 链接目标及 `/root/cfip-health/manifest` 摘要。仅对本服务执行 `disable`、`stop`，确认进程退出，再归档本次安装文件与回执。若安装中断，先检查文件归属，不覆盖同名目录。无需重载 PassWall、Xray 或同步任务。

开发机执行 `python -B tools/cfip_doctor.py dev`。Linux 使用 `ci` 或 `sidecar`，VM36 运行 `sh tools/vm36-doctor.sh`。检查只反映所列依赖的可用性，发布仍需独立核实安装摘要、生产状态及恢复能力。

## 预算及校准

038 的 `loopback` 代表本机连接计数缺失、不唯一、倒退或落后于已写入正文。`CFIP_LOOP_V1` 仅在生产段生成，按段号置于传输记录和流证据之间，记录共同增长帧数及最后观察到的本机回包字节。校准失败保持隔离等级，不回填旧回执。回退时一并恢复观察器、执行器及解析端，保留原始账本并按执行器摘要分组。

核对 XTLS/Xray-core `v26.11.9` 的 `app/router/command/command.proto`、`command.go` 和 `app/stats/command/command.proto`。路由上下文有入站、原始目标及出站标签，当前服务注册时传入的路由统计通道为空。统计接口缺少本次请求到已建立上游套接字的直接关系。VM36 未启用 API。不得据此打开生产接口或放宽全局连接保护。

037 起，`edge_issues` 的 `counter` 表示最后两次读取至少有一次未覆盖全部同址既有连接。`activity` 表示观察到计数变化。前两次预读可以缺行，不能与后续证据冲突。无论窗口是否安静，均不得直接授予资格。

013–022 的流程先执行 `python -B tools/cfip_dynamic.py --audit`，核对 VM36 北京日账本、最后意图和两种调度的 `renewal_replay`。`next_day` 只说明次日存在时间窗口，届时重新读账。每条仅规划一次续测，计划不占额度，不代表已交付。`.110` 半小时方案仍为回放，Windows 继续负责原轮测。迁移时需签名发布、核对唯一任务执行方和实际回执。

预扣前 `busy` 或 `budget` 且确认无传输时保留原成绩和到期时间，全局冷却仍从意图起算。校准最多等监测锁 20 秒。首次测试和校准预扣 80 MiB，到期前隔离续测预扣 40 MiB。`observed_bytes` 仅统计已回报正文，不能用差额补测。清理异常、入口变化或额度不明时停止主动测试。

026 起，轮测自动选择续测模式，无需手工指定候选。核对 `renewal=true`、`RENEW_RESERVED=41943040`、两个候选样本、`timing=renew_v1` 和 `status=renewed`。回读下一次只读计划时检查隔离列表及新的到期时间。回退旧版前暂停轮测并核对最近六小时的续测记录，旧版无法识别新终态，不得据此重复下载。`--window` 仅诊断校准环境，`invalid_frame` 和 `transient_state` 分别描述快照异常和 TCP 过渡，出现时跳过。

`python -B tools/cfip_calibration.py --receipts FILE` 读取带 `now` 和 `records` 的 JSON。仅四段完整、环境一致、时序和流量一致的同址校准可生成两对待审样本。`unique=false` 和 `equivalence_reviewed=false` 由独立观察和路径评审另行确认。记录不授予生产资格。

CFIP-20261217-007 起，Windows 入口与影子库存共用排名。双测最低达 2 MiB/s 的候选在第五小时届满至第六小时届满前优先续测。其余队列在北京时间偶数小时优先回访当日或前一日达 3.5 MiB/s 的到期候选。旧成绩到期即失效。`minimum_gap`、`target_gap` 对应库存 10 和 20 的缺口，最大留存 25。跳过时看 `reason`，冷却期间 `pending=0` 不能用于判断库存耗尽。

`python -B tools/cfip_rotation.py --window` 在队列允许时做被动检查，无测速下载。042 起被动检查与监测共用同步读锁，不占监测锁，其他三把项目锁保持独占。健康检查产生的连接可能使被动检查返回忙。`quiet` 仅表示该时段稳定。`--once --calibrate-active` 会独占监测锁并重新检查，遇忙跳过。已登记意图的任务即使未预扣也占用半小时，避免与定时轮测重叠。

042 版监测循环在缺少五槽结果时区分 `monitor_lock`、`timeout`、`terminated` 和 `sample_failed`。后两种不能断言具体原因。旧版 `check_monitor` 无原因字段，不能根据时间重叠回填历史。监测循环需独立发布，更新工作区不会自动替换运行中的版本。

008 起，普通轮测遇首段现役传输超时等网络失败时，沿用已预扣的 80 MiB，继续两段独立候选测试，省去末段现役下载。末段现役失败时也保留中间两段。只接受可核对的传输错误与完整候选证据，保留忙时、清理、五槽和配置复核。`candidate_only` 表示隔离候选两次完成，生产资格仍为零。首段失败且未测到候选的旧记录只参与全局 30 分钟间隔。

`shadow_before` 和命令输出中的 `shadow_after` 按最低速度降序展示最近六小时双测通过的空闲库存，2、3.5、4.0、6.5 MiB/s 按累计数量统计。用最近一次有效尝试覆盖旧成绩，失败时移除。过期、占槽和校准样本均排除。仅 `production.final` 表示真实热备。禁止用超时残缺下载计算真实配对增益。

`python -B tools/cfip_rotation.py --calibrate-active` 只读预览。加 `--once` 执行最多一组同地址 ABBA，使用现役 auto，候选仅用于副本检查。与旧轮测共享半小时意图和 VM36 预算。`mode=calibration` 不计入候选复测次数或晋级。成功回执含六项环境摘要，`equivalence_reviewed=false`。升级后须重新审核版本与指纹，禁止混用不同环境的样本。

`reserved_bytes` 为预扣，`observed_bytes` 为有传输记录的字节数，`observed_legs` 表示已记录段数。传输中断时缺失部分保持未知，不退额度。遇清理失败时停止测量并核对远端状态。

每组必须提供采样时的六项 `environment` 指纹和现役快照中的 `active_ip`。两段独立观察均须匹配现役地址，采样时间不得重叠。旧记录缺少字段时不补填。离线比较不能替代对快照来源的独立核验。

两段配对 40 MiB，现有 ABBA 四段预扣 80 MiB，1 GiB 内最多 12 组完整 ABBA。账本与实际流量分别核算。旧版三文件发布包保留内联预算函数，测试比较其 Bash 定义与 `lib/shadow-budget-v1.sh`。新轮测载入整个模块。升级必须一起核对两份定义。

`python -B tools/cfip_calibration.py REPORT` 离线读取 `expected/current/now/pairs`，样例见 `tests/test_cfip_v3.py`。对照同一现役地址，使用七天内至少 20 组配对，覆盖三个北京时间段及晚高峰。按生产吞吐为分母计算绝对相对误差，中位数至多 15%，最近秩 P90 至多 30%。暂将同方向偏差达到 90% 标为待排查。独立评审还须核实原始观察、时钟、出口、目标、协议和配置来源。工具不验证来源真实性，不连接生产服务，不修改资格。

063 起，仅对未占槽候选的独立入口 19171 使用目标范围内的基线。预检两次核对监听入口和候选对端，再通过内核 TCP 表独立核对候选未占用。传输中同时验证私有进程的独占连接、实际对端与字节进度。结束时仍存活的同址连接必须匹配原元组及 inode。缺帧、竞争、端口复用及异常状态拒绝。现役副本 19170 与生产入口 1070 仍执行各自的现役保护。切换执行器后重新绑定环境指纹。

CFIP-20261218-009 将 064 的错峰窗口从 60 至 112 秒扩展到 30 至 112 秒。校准在取锁前等待新健康回执。`health_phase_s` 和 `health_lock_s` 分别记录错峰及锁重试的请求等待秒数。两项合计上限 52 秒，其中锁重试至多 20 秒，超过原 20 秒的部分从探测时间扣除。错峰等待满 52 秒直接让行。回执缺失或时间异常时仍需取锁。占锁超时跳过，不预扣、不重试本次任务。该策略减少临近健康检查时启动校准的情况，长任务仍可能跨越下一次检查。

065 起，校准开始前连续三个间隔内，若代理连接快照相同、目标套接字身份和双向计数稳定，主机全局 TCP 建连增量仅记为 `precheck_opens`。计数倒退、缺失、同址竞争或归属变化仍拒绝，重新观察时清空先前增量。下载前仍须另取两次一致的基线，生产传输仍核对主动 2、被动 1 和独立连接证据。预检通过不能证明传输归属。

CFIP-20261218-001 起，`counter` 拒绝可附带 `edge_gaps`。`total` 是扣除本次拨号后的同址连接总数，`missing` 依次记录四次读取各自缺失的连接数，`missing_both_final` 是最后两次都未找到的连接数。只统计身份稳定、归属完整且没有计数变化的快照。末两次中任意一次缺失仍拒绝。缺少该诊断字段不能解释为零缺失。不同轮次的计数不可相加推算唯一连接数。

## 三入口对照验收

056 沿用 GitHub Linux 断网测试。每个工作流都须有四组 `ambient_layout` 回执，覆盖 `single`、`triple` 分别配合 `direct`、`bridge`。每组核对 `background_verified=2`、`target_peer_matches=1`、`production_pairs=0`、`cleanup=ok`，同时复查原有 `socks_stage`、并发拒绝和设备计数结果。这些回执可能描述同一个请求，不可累加为多次独立配对。回退时一起恢复 055 的实验模块、夹具、断言和单测，无需操作生产设备。

## 变更与回读

CFIP-20261218-015 修正 `common_tick_projection` 漏报同址校准时点的问题。使用 Windows 现有时刻表查找本日下个共同计划时点，保留两端选择不一致的结果。半小时预测仍独立记录。

手工只读诊断 `python -B tools/cfip_quiet_audit.py` 先后核对五槽。VM36 每隔约一秒比较目标为 `auto` 当前地址 443 端口的 IPv4 已建立连接及双向字节，共 61 帧，仅回传时间、计数与是否相同。输出 `changed_intervals` 和 `longest_unchanged_intervals` 均以采样间隔计。此处包含其他进程的连接，不能判断是否有其他请求竞争，也无法排除采样间隙的短连接。不得用它放宽逐请求观察或签发资格。工具不发起测速，不安装服务，不写远端文件。

CFIP-20261218-014 扩展同一个 Windows 轮测任务。按北京时间，在 06、09、12、15、18、21 时的第 40 分钟选择一次候选复测或续测，在 00、02、07、10、13、16、19 时的第 40 分钟仅选择一次同址校准。两类时间不互相补跑。定时入口 `python -B tools/cfip_rotation.py --scheduled ENV_SHA256` 默认预览，执行时追加 `--once`。ENV_SHA256 来自核实过的版本及两次现场回读一致的 `qualification.current_calibration.environment`，不得随每次调用自动接受新指纹。变化时停测，核验环境后重新校准。

第 45 分钟起拒绝迟到执行。仅计划分钟内登记的任务参与准点对账。候选和校准共享互斥、半小时间隔和北京日预扣。六次候选和七次单对校准最多计划 760 MiB。计划上限 780 MiB，VM36 最终强制上限 1 GiB。失败不返还。`matched_calibration` 只对照同一任务的 CAL 回执，`matched_execution` 只对照 L2。`.110` 仍只做内存评估。回退时将原任务恢复为六次候选和 `--once`，同步恢复上一版工具，不另建下载任务，不清除账本。

CFIP-20261218-013 在首次生产校准前将最后两个相隔一秒的静默采样同时用于基线核对。两帧前后全局建连计数须完全相同，目标归属、代理连接集合及双向字节必须稳定。窗口重启时重新取证。计数增加时仍单独建立基线。预扣前仍独立核实目标状态和观察范围，传输期间的保护不变。被动窗口、私有测速及末段不使用此优化。

CFIP-20261218-010 仅在独立复测 `--measure-retest` 的现役副本 `19170` 预检中排除其他目的地的连接变化。仍需两次现役目标连接集合一致，同址过渡、缺失归属、私有入口被占用和计数倒退均拒绝。两个私有入口都检查占用。传输期间继续核实独立子进程、独占套接字、对端和字节变化。生产 `1070` 和同址校准保留原检查。此调整只影响 L2 复测，不能用来证明生产等价。

CFIP-20261218-008 在生产校准段发现不可恢复的字节归属错误时立即退出。原清理流程核对父进程和启动时间后回收测速子进程。`observed_lower_bound=true` 时，`observed_bytes` 包含已报告段和中断时落盘的正文下限，`body_min_bytes` 仅指中断段，`observed_legs` 仅计有传输回执的段。清理期间可能仍有字节抵达。不得据此退还预扣、推算速率或授予资格。`cleanup_failed` 必须停止并复核。

CFIP-20261218-007 将实际校准的静默观察放到临时配置恢复演练之后。首段预扣前逐条比对静默窗口末帧与基线中的目标连接、套接字身份及双向计数。`window_changed` 表示两次观察之间发生变化或证据不完整，按遇忙跳过。窗口内没有连接是有效的空集合，缺少观察不能当作空集合。`--window` 只反映采样当时状态。预扣后仍须独立核对连接、传输及关闭，失败不退额度。更新按需执行器后须使用新环境指纹。

CFIP-20261218-006 使用 `python -B tools/cfip_dispatch_audit.py --record` 读取两端计划，向本地私有 `CFIP-110/dispatch-audit` 写入当天下一次 `:10` 或 `:40` 预测。相同内容保留首次采样时间，输入或选择变化时拒绝覆盖。仅摘要及状态落盘，摘要用于检错，不替代独立签名。不带参数时仅从本地回读近七天记录。`matched_execution` 要求两端选中同一任务、在计划分钟内启动且资格账本复核 L2、版本、环境和字节数通过。其他情况分别报告未到期、无共同任务、缺失、错时、任务不同、未完成或漂移。统计仅覆盖有预测的时点，不授权调度切换或接管。

CFIP-20261218-004 增加 `python -B tools/cfip_rotation.py --calibrate-pair` 预览。加 `--once` 只执行一对现役与同址隔离副本。任务先声明 `active_pair_v1`，沿用 `cal` 任务编号、半小时间隔、锁、配置指纹、两端归属和完整正文检查。VM36 独立预扣 `CAL_PAIR_RESERVED=41943040`，失败不返还。旧四段模式仍预扣 80 MiB，失败时禁止截取两段。审计按声明分别计一对或两对。固定先测现役可能带来顺序偏差，独立评审须对照 ABBA 的反向样本。校准不续期、不生成候选成绩或生产资格。

CFIP-20261218-005 的 `--audit --compare-sidecar` 默认预览单对校准。`sidecar_audit.layouts` 同时给出单对和四段模式的选择和容量回放。两种模式的任务编号相同，只允许择一。`choice` 使用现场预扣余额，`coverage` 从北京日零消耗开始模拟，`max_pairs` 仅表示所有尝试均成功时的上限。不得累加两种模式的配对数或预计流量。任一模式跨机结果不一致即阻止对账。旧 Windows 轮测继续只选候选，`.110` 不执行下载。回退时同时恢复计划和审计模块。

040 起，两段续测仅用于隔离试验。任务和结果的 `renewal_parent` 必须匹配最近有效四段回执的来源摘要。预扣前核对执行器和五项远端指纹，结束时复核父记录仍有效。旧历史、仅候选完成、旧执行器和两段续测均不能触发下一次两段续测，按完整 80 MiB 复测。复测期间到期或环境改变只记录拒绝，不返还预扣。切换旧版时保留原始回执并暂停续测，避免旧版解析丢失父记录关联。

`python -B tools/cfip_reconcile.py --github` 通过本机已授权的 gh 只读核对提交树、治理及 Linux 两条 push 工作流，按提交列出运行编号。缺少工作流时保持 PENDING。可同时传入其他端回执，任一应核对端未完成时整体返回非零。

提交关联 `CFIP-YYYYMMDD-NNN`，预先在 `docs/releases/` 登记同名 JSON。`python -B tools/cfip_reconcile.py --registration-only` 核对基线以来非合并提交。完整对账使用 `--receipts PRIVATE_JSON`，按提交 SHA、目标名分组。回读提供 `id`、`sha` 和规范摘要 `digest`，GitHub 另需 `ci`、`run_id`，部署端另需 `installed`、`verified`。未读到回执返回非零。回执须由可信采集者独立获取，禁止复制期望摘要充当回执。

发布前核对审批、备份、恢复演练、停写状态、制品及目标基线。只部署登记的目标。异常时先停止新增任务，核对归属及备份，使用对应受限发布器恢复原版本，复核服务、指纹、账本与未决事务。未知变更进入人工核对，禁止强制覆盖。不得改写旧账或补造自然周期。

CFIP-20261218-011 允许北京时间午夜后使用上一自然周期，与 `.110` 的最新周期和已有回执逐一核对。周期结束须不足 24 小时，单个候选保留 48 小时。凌晨缺失回执不得补造。03:30 至 05:05 保护发现与同步任务，开始前预留 350 秒，午夜前同样预留。远端快照时间与本地执行时间分别检查，命中 `protected` 时不提交下载。回退时一起恢复 `cfip_schedule.py` 和 `cfip_rotation.py`，不重置账本。

### CFIP-20261231-004：PassWall 升级后的按需验证

26.12.26-r1 仅按已核实的上游标签 `e32f9c4320fb316afb6c32cef9b5882f667a67f1`、启动脚本及生成器摘要、Xray 26.12.22 实际二进制、单条无条件阻断规则验收。缺省 mux 与明确关闭均可，拒绝空对象、启用或未审核版本。私有执行器仍显式使用 blackhole 兜底，不继承 freedom 默认出站。保留 26.12.13-r1 旧结构预检，四文件辅助诊断仅对新版开放。

升级后先执行无下载环境核对和静态投影，再用 `python -B tools/cfip_rehearsal.py` 在临时副本解析私有配置、验证损坏副本被拒及恢复。核对 PID、五槽、监听、预算及临时目录。新指纹需重新评审，不自动替换调度绑定、不继承旧隔离成绩或生产资格。回退 CFIP 工具时同步回退过滤器及测试，保留生产服务和旧回执。
