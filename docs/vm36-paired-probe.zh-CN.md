# VM36 单候选配对探测

手工执行一组 `A/B/B/A`。A 通过 VM36 既有生产 SOCKS `127.0.0.1:1070`，B 通过临时 Xray 的 `127.0.0.1:19080`。B 只保留选中的 VMess 出站，并把地址固定为传入的候选 IPv4。采样只写 `/tmp` 下独立的影子报告。生产资格表、冠军池和自动同步均不消费这份报告。

## 手工运行

先在本地执行 `bash tests/test-vm36-paired-probe.sh`。经固定 `.140` 维护入口，在 VM36 的私有临时目录按仓库相对位置放好 `router-candidate-gate.sh` 和 `tools/vm36-paired-probe.sh`。核对两文件 SHA-256。默认读取 `/root/cf-dns-speedup/config.env` 和活动 runtime；使用当前五个槽的权威 A 记录及 VM36 实际 DNS 答案核对候选仍空闲。仓库内的历史 IP 只供选择待核实目标。

```bash
bash tools/vm36-paired-probe.sh run 172.67.74.75
```

- 工具取得既有 gate 锁并与 sidecar 同步互斥，检查项目锁、残留、1070 监听 PID 与实际加载文件，逐个 GET 五个权威 A 记录。初始生产 socket 表忙或不可判读时，直接产出零段报告，跳过候选配置生成和进程启动。
- 各段启动前再检查 socket 基线。下载中检查所属 PID、curl 入站及出站 socket。生产段额外检查当前网络命名空间的 TCP opens。超过本段所需的一入两开预算即中止自己的 curl，跳过余段。候选段检查生产 Xray 是否出现业务连接；候选归属本身独立于全机 opens。单次执行不重试，操作员可以用 Ctrl-C 中断。
- 两侧通过 SOCKS5 远程解析，强制 HTTP/1.1、HTTPS 和 identity 编码，读取同一 `20mb.bin` 的字节 `0..8388607`。每段最多 8 MiB，四段合计最多 32 MiB 有效载荷。每次连接超时 8 秒、请求超时 40 秒、限速 12 MiB/s。候选继承 nice 10、单 Go 执行线程、64 MiB Go 软内存目标、256 个文件描述符及 60 CPU 秒限制。
- HTTP `206`、精确 Content-Range、本地及 curl 实收长度、curl 退出码与正耗时全部通过才标 `complete`。完整段的内容 SHA-256 必须相同。MiB/s 用实收字节除以 `1048576 × curl time_total`；包含建连。结束后复核生产 PID、监听、配置摘要和五槽权威占用。生产状态变化时不发布有效组。

## 输出约定

`shadow_report=` 给出本任务独有的 `samples.tsv`。同目录 `run-status.tsv` 记录任务 ID、`finished` / `skipped` / `stopped`、实际启动的下载数和原因。退出码 3 表示因保护条件跳过或中止；保留已启动段的观察值。初始跳过时 `samples.tsv` 只有表头。`finished` 表示四段均尝试，逐段仍需查 `transfer` 和 `attribution`。

以下是生产者的固定表头，字段之间为 TAB。

```tsv
task_id	sequence	path_mode	start_epoch	expires_epoch	requested_candidate	proxy_pid	socks_port	curl_local	outbound_local	actual_peer	attribution	profile_sha256	url	expected_bytes	http	received_bytes	elapsed_s	MiBps	body_sha256	curl_rc	transfer	corroborated_peer	corroboration
```

| 字段 | 判读 |
| --- | --- |
| `path_mode`, `sequence` | `production_socks_1070` 在第 1、4 段，`candidate_isolated_xray` 在第 2、3 段。候选报告始终保留独立路径身份。 |
| `curl_local`, `outbound_local`, `actual_peer` | 同一采样窗口中核对 curl PID 及其源端口、Xray 接收端反向元组、该 Xray 的唯一上游及端口。生产对端还须位于当期实际占槽集合。`actual_peer` 格式为 `IPv4:port`。无法逐流归属时填 `unknown`，`attribution` 给出原因。 |
| `corroborated_peer`, `corroboration` | 仅生产侧可得旁证。进程参数仅指定这一配置、配置变更时间早于进程启动、无动态 API、1070 只有一个有效固定 IP 出站，并见到同一 PID 连到该 IP 和端口时，可记 `literal_config_and_pid_socket`。缺少 `getconf`、`stat` 或任一证据时记 `unknown` / `none`。旁证可以与 `actual_peer=unknown` 同时出现。 |
| `profile_sha256`, `body_sha256` | 前者只指纹化协议、端口、传输、安全模式和 mux 开关；后者只在完整传输后计算。原始配置、令牌、其他业务连接表及下载实体不进入样本。 |
| `start_epoch`, `expires_epoch` | Unix 秒。失效时刻为本段结束后 21600 秒。读取时同时校验任务、顺序、时间、同一对象、四段完整性和逐流证据。单次影子样本不授予切换权限。 |

## 本次执行

2026-12-12 北京时间 10:05:56 至 10:06:13，经 `.140` 到 VM36 执行一次。五槽权威记录与 VM36 本机解析逐项一致，`172.67.74.75` 空闲。生产 Xray PID 为 `27791`，启动前的观察计到该 PID 的 48 条 TCP 记录。任务初始门控返回 `production_baseline_invalid`，启动 0 段。原始失败帧没有留存，无法进一步区分当帧是否存在缺失归属的行或采集错误。随后三次用同一解析器只读复核，均返回 `busy`，每次均见 38 条生产 TCP 记录。门控结果没有触发第二次测量。

前后生产快照和五槽权威记录相同，四把锁已释放，19080 监听及 canary 凭据目录残留均为 0。本次没有吞吐或逐流对端数据。见 [执行日志](evidence/vm36-pair-20261212-172.67.74.75/execution.log)、[任务状态](evidence/vm36-pair-20261212-172.67.74.75/run-status.tsv)、[样本表](evidence/vm36-pair-20261212-172.67.74.75/samples.tsv) 和 [只读 socket 后检](evidence/vm36-pair-20261212-172.67.74.75/socket-postcheck.txt)。
