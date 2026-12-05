# CFIP 最新运行审计与 auto 视频低速修复（2026-12-04）

## 结论

生产链路总体可用，但 `auto` 当前 PassWall 实际代理路径存在严重吞吐退化，近期测得约 `1.08 MiB/s`（Cloudflare 10 MiB）和 `0.31 MiB/s`（OVH 10 MiB），足以解释 1080p/4K 视频缓冲和 X App 视频播放不畅。本轮没有证据支持 DNS 污染，也没有合格且未占用的候选 IP 可安全替换当前 DNS；因此未改 Cloudflare、五槽、DNS 上游或 PassWall 节点。

本轮在本地完成两条受控改进：一是保留并强化 PassWall 实际 SOCKS 路径吞吐审计，要求 HTTPS、完整响应和最小字节数；二是增加默认关闭、独立于生产 v2 的应急观察池，允许记录 `2.0–3.49 MiB/s` 的低速但可用候选，保存失败事件以打断连续资格。备用池只输出 `awaiting_passwall_gate`，没有 Cloudflare 写权限，也没有被现有同步器消费。

最终判断：**CFIP/DNS 数据面没有被本轮证据判定为根因；PassWall 上游实际路径不达标；诊断归属缺陷已修复；备用池观察层已实现并通过回归，但尚未通过 VM36 实际路径门控，因此不能直接用于切换。没有生产部署、没有 DNS 写入、没有降低现有生产门槛。**

## 生产审计证据

- `.110` Sidecar 自然任务成功，timer 为 active/enabled；报告 5 行、导出 3 个候选。
- Sub2API、PostgreSQL、Redis 均 healthy；Ollama idle；没有 Xray 残留或瞬时 CFIP 容器，`cfip-direct` 附着数为 0。
- VM36 最近自动同步为 `awaiting_safe_competition_transition`，原因是符合资格的竞争候选已在五槽中暴露；没有发生 Cloudflare 写入。这是安全门控结果，不是同步失败。
- VM36 单个 Xray 进程正常，`1070/1041/11400/15353` 监听正常；四把项目锁空闲。
- 唯一 CFIP 同步 cron 为 `04:35`；旧 `06:30` 任务不存在。
- 五槽经 VM36、本地网关和 `1.1.1.1` 三路解析一致。初次抽查中 `1.1.1.1` 对部分记录出现过一次空答案，随后 VM36 对五槽及四个 resolver 连续复查均恢复一致；未复现持续 DNS 故障。
- Google/YouTube 默认路径及 SOCKS 路径均 HTTP `204`；`x.com` 首页 HTTP `200`，`api.x.com` HTTP `404`（主机可达、该路径无对应资源）。`video.twimg.com` 根路径 HTTP `400` 不是有效视频对象探测，不能据此判定 X 视频 CDN 故障。

## auto 吞吐与候选质量

通过当前 PassWall 实际代理路径下载完整测试数据：

| 测试 | 结果 |
|---|---|
| Cloudflare 10 MiB | HTTP 200，约 1.08 MiB/s |
| OVH 10 MiB | HTTP 200，约 0.31 MiB/s |

两次完整下载均明显低于项目 6.5 MB/s 的优秀候选目标，也低于当前稳定主槽应有的安全余量。两个不同目标都退化，证据更支持 PassWall 上游/代理路径吞吐瓶颈，而不是单一 DNS 解析异常；本轮没有从 iPhone/X App 捕获真实视频分段 URL，故不把速度测试表述为对 X CDN 的端到端专项证明。

当前三主槽真实 PassWall 基线最低速度约 4.04、4.32、4.09 MB/s；竞争资格池的两个合格候选最低约 4.31、4.29 MB/s，且均已位于五槽。生产稳定修复只读计划仍为 `blocked_insufficient_stable_pool`（合格稳定候选 0，最低要求 3）。因此当前没有符合全部门控且可安全去重替换的备用 IP。降低 DNS 门槛或手工改槽只会绕过真实路径和稳定资格验证，不能作为修复。

## 本轮新增的独立应急层

- Sidecar 新增独立 `cfip-sidecar-reserve-v1` 导出协议，最多 12 行，范围是 `2.0–3.49 MiB/s`；生产 v2 导出仍保持 `3.5 MiB/s` 底线、最多 3 行。
- 失败、HTTP 非 200、下载不完整或低于 2.0 MiB/s 的观察会持久化为失败事件，不会静默延续资格。
- VM36 `emergency-reserve` 只做历史与活动槽排除，活动槽必须通过 Cloudflare 只读 GET 获取；Cloudflare GET 失败或记录为空时失败关闭。
- 连续三日 Sidecar 观察后状态为 `awaiting_passwall_gate`，明确表示仍需 VM36 隔离 Xray/PassWall 真实路径复核；该状态不属于稳定主槽、不属于竞争槽，不得触发 DNS 更新。
- 活动槽排除来自 Cloudflare API，而非本地 resolver，避免缓存或污染导致备用池错误排除。
- 备用历史在有效期内不会因为本轮最多 12 个候选的采样截断而被删除；只有显式失败事件或过期才会打断/退出资格。

每 10 分钟执行的 `passwall-custom-proxy-host-ensure.sh` 近期没有触发 PassWall 重启；当前缺少自定义域名计数为 0，不是本次低速来源。

## 代码修复

修改 `cf-dns-speedup.sh`：

- 在 UCI 全局节点缺失但 Xray 运行配置仍有 endpoint 时，返回 `runtime_fallback` 历史身份。
- 当前地址从实际运行的 Xray JSON 获取。
- 对历史按 endpoint 地址关联，即便旧历史使用原 UCI section 名，也能接续计算；只统计当前 endpoint，不混入其他节点。
- 低速连续计数、最新速度/状态和稳定修复 dry-run 均使用相同 endpoint 过滤逻辑。
- 未改变 PassWall 重启、Cloudflare 写入、DNS 修改或节点应用开关。

### 本轮复核后补强

首次代码复核发现备用池三日资格窗口默认只有 48 小时。由于 Sidecar 自然采集、VM36 同步和时钟漂移的组合，第三个自然日到达时最早样本可能已经被过滤，导致备用候选无法完成三日资格。这是备用观察层的状态机缺陷，不影响当前生产五槽，但会削弱应急层的实际作用。

已在本地修正：

- 备用资格历史窗口默认改为 96 小时，覆盖三日连续资格并留出一个完整调度日容差；该窗口只作用于备用观察层，不改变生产 `3.5 MiB/s` 或 `6.5 MiB/s` 门槛。
- VM36 先完整校验整份备用导出，再追加历史，避免多行导出中前面的合法行被写入、后面的坏行才触发失败。
- 备用导入现在校验精确字段数、统一导出 epoch、合法日历时间、IPv4 格式、所有速度/字节/HTTP 字段、最小值与两轮速度的一致性，以及 `observation/failed` 与 tier 的对应关系。
- 备用观察层最低值被固定在 `[2.0, 3.5)` MiB/s；不能通过配置把应急层降到 2.0 以下，也不能把生产层的 3.5 MiB/s 混入应急层。

这组改动仍只存在于本地代码和测试，未部署到 `.110` 或 VM36。

部署后 VM36 识别结果为 `runtime_fallback`，端点 `auto.greentraceifm.top`，最近速度约 1.90 MB/s，连续低速计数 63，状态 `needs_maintenance`。这代表维护告警已能准确呈现，不代表系统自动切换了节点。

VM36 脚本 SHA256：

```text
2cef7a1c0ca37a1830eefc885c3ca583c418a4416cfb129e54609609667bf4ea
```

root-only 回滚目录：

```text
/root/openwrt-backup/cfip-runtime-health-fix-20261204-105026
```

部署前后确认：PassWall 未重启、DNS 未修改、cron 未改变、Cloudflare 零写入。

## 验证

- `bash -n`：`cf-dns-speedup.sh` 及新增测试通过。
- 全项目回归和 Sidecar 测试通过，输出 `all project regression tests passed`。
- 新增专项回归验证 runtime fallback 会按活动 endpoint 计数，且排除其他地址历史。
- 新增 PassWall 路径审计测试：HTTPS、完整下载、最小字节数和失败响应均正确区分。
- 新增应急备用池测试：三日连续资格、失败重置、活动 IP 排除、Cloudflare 只读失败关闭、历史保留/过期边界、HTTP 状态校验和 profile 字段不泄露均通过。
- 新增备用池三日窗口边界、非法日历日期、额外字段、多行坏导出不部分写历史、统计值不一致和配置下限回归；全部通过。
- 部署器 PowerShell 语法检查通过；`git diff --check` 通过。
- Windows Git Bash 缺少 Linux 原生 `flock`，真实锁竞争项跳过；该跳过不代表生产锁异常。此前 VM36 只读锁探测空闲。当前环境没有已安装/运行的 WSL Linux，不能在本机补跑原生 flock 测试；仓库现有 GitHub Actions Linux workflow 会在相关代码推送后运行真实锁测试。

## 后续建议与边界

1. 维持现有自然 CFIP 同步，不手动补跑，也不为了消除低速而降低候选门槛或改写五槽。
2. 在单独维护窗口中启用 Sidecar 应急观察层，但先保持 VM36 消费端只读；启用后只产生观察数据，不写 DNS。
3. 对 `awaiting_passwall_gate` 候选执行 VM36 隔离 Xray 的真实 PassWall 门控，至少两轮 HTTP 200、完整下载、连续三日、当前活动槽排除和失败回滚证据齐全后，才允许进入竞争槽评审。
4. 若要立即改善 X 视频体验，下一步应安排维护窗口，对候选节点执行隔离的真实 PassWall 吞吐验证；切换节点会短暂中断代理，且当前稳定池不足以保证替换成功。本轮未执行节点切换或重启。
5. 若后续确认 PassWall 上游节点性能正常、但只有 X 视频失败，再针对真实 X 视频分段请求检查 CDN 路径、连接复用和 MTU；本轮没有证据支持先改 DNS、路由或防火墙。

## 变更边界

- 没有手工测速候选池、启动 Sidecar/自动同步或写 Cloudflare。
- 没有改五槽、DNS、订阅、路由、防火墙、cron 或包版本。
- 没有重启 PassWall、Xray、DNS、Sidecar、Docker、Ollama 或虚拟机。
- 本地代码与测试已更新，但本轮没有部署到 `.110` 或 VM36；没有 Cloudflare 写入、DNS 修改、服务重启或生产门槛调整。
