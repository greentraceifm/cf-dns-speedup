# V3 运行及对账

## V3.3 跨机排队核对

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

`python -B tools/cfip_rotation.py --window` 在队列允许时做被动检查，无测速下载，短暂占用项目锁和监测锁。`quiet` 仅表示该时段稳定。`--once --calibrate-active` 会重新检查，遇忙跳过。已登记意图的任务即使未预扣也占用半小时，避免与定时轮测重叠。

008 起，普通轮测遇首段现役传输超时等网络失败时，沿用已预扣的 80 MiB，继续两段独立候选测试，省去末段现役下载。末段现役失败时也保留中间两段。只接受可核对的传输错误与完整候选证据，保留忙时、清理、五槽和配置复核。`candidate_only` 表示隔离候选两次完成，生产资格仍为零。首段失败且未测到候选的旧记录只参与全局 30 分钟间隔。

`shadow_before` 和命令输出中的 `shadow_after` 按最低速度降序展示最近六小时双测通过的空闲库存，2、3.5、6.5 MiB/s 按累计数量统计。用最近一次有效尝试覆盖旧成绩，失败时移除。过期、占槽和校准样本均排除。仅 `production.final` 表示真实热备。禁止用超时残缺下载计算真实配对增益。

`python -B tools/cfip_rotation.py --calibrate-active` 只读预览。加 `--once` 执行最多一组同地址 ABBA，使用现役 auto，候选仅用于副本检查。与旧轮测共享半小时意图和 VM36 预算。`mode=calibration` 不计入候选复测次数或晋级。成功回执含六项环境摘要，`equivalence_reviewed=false`。升级后须重新审核版本与指纹，禁止混用不同环境的样本。

`reserved_bytes` 为预扣，`observed_bytes` 为有传输记录的字节数，`observed_legs` 表示已记录段数。传输中断时缺失部分保持未知，不退额度。遇清理失败时停止测量并核对远端状态。

每组必须提供采样时的六项 `environment` 指纹和现役快照中的 `active_ip`。两段独立观察均须匹配现役地址，采样时间不得重叠。旧记录缺少字段时不补填。离线比较不能替代对快照来源的独立核验。

两段配对 40 MiB，现有 ABBA 四段预扣 80 MiB，1 GiB 内最多 12 组完整 ABBA。账本与实际流量分别核算。旧版三文件发布包保留内联预算函数，测试比较其 Bash 定义与 `lib/shadow-budget-v1.sh`。新轮测载入整个模块。升级必须一起核对两份定义。

`python -B tools/cfip_calibration.py REPORT` 离线读取 `expected/current/now/pairs`，样例见 `tests/test_cfip_v3.py`。对照同一现役地址，使用七天内至少 20 组配对，覆盖三个北京时间段及晚高峰。按生产吞吐为分母计算绝对相对误差，中位数至多 15%，最近秩 P90 至多 30%。暂将同方向偏差达到 90% 标为待排查。独立评审还须核实原始观察、时钟、出口、目标、协议和配置来源。工具不验证来源真实性，不连接生产服务，不修改资格。

## 变更与回读

040 起，两段续测仅用于隔离试验。任务和结果的 `renewal_parent` 必须匹配最近有效四段回执的来源摘要。预扣前核对执行器和五项远端指纹，结束时复核父记录仍有效。旧历史、仅候选完成、旧执行器和两段续测均不能触发下一次两段续测，按完整 80 MiB 复测。复测期间到期或环境改变只记录拒绝，不返还预扣。切换旧版时保留原始回执并暂停续测，避免旧版解析丢失父记录关联。

`python -B tools/cfip_reconcile.py --github` 通过本机已授权的 gh 只读核对提交树、治理及 Linux 两条 push 工作流，按提交列出运行编号。缺少工作流时保持 PENDING。可同时传入其他端回执，任一应核对端未完成时整体返回非零。

提交关联 `CFIP-YYYYMMDD-NNN`，预先在 `docs/releases/` 登记同名 JSON。`python -B tools/cfip_reconcile.py --registration-only` 核对基线以来非合并提交。完整对账使用 `--receipts PRIVATE_JSON`，按提交 SHA、目标名分组。回读提供 `id`、`sha` 和规范摘要 `digest`，GitHub 另需 `ci`、`run_id`，部署端另需 `installed`、`verified`。未读到回执返回非零。回执须由可信采集者独立获取，禁止复制期望摘要充当回执。

发布前核对审批、备份、恢复演练、停写状态、制品及目标基线。只部署登记的目标。异常时先停止新增任务，核对归属及备份，使用对应受限发布器恢复原版本，复核服务、指纹、账本与未决事务。未知变更进入人工核对，禁止强制覆盖。不得改写旧账或补造自然周期。
