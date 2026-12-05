# CFIP 阶段 A OpenClaw 记忆同步摘要（2026-12-05）

记忆标记：`CFIP-THROUGHPUT-RESERVE-PHASE-A-20261205`

## 当前结论

- GitHub `main` 已推送提交 `ec9c673`。
- VM36 阶段 A 已部署并通过后验：接收端脚本已更新，备用导入开关保持 `CFIP_AUTO_SYNC_RESERVE_ENABLED=0`。
- VM36 生产 DNS、Cloudflare、PassWall、cron 和服务未被本阶段改变；唯一 `04:35` cron、四个 Xray 监听、五槽三路 DNS 和 Google/YouTube 默认与 SOCKS HTTP 204 均通过。
- Sidecar 备用导出端尚未部署。`.140` 目前没有 `.110` root-owned 的受限部署/备用 TSV 导出入口，因此备用池完整链路仍为部分完成，不得启用开关或把备用候选写入 DNS。

## 生产脚本哈希

- `cf-dns-speedup.sh`: `ff135c70018cfcc4d4687570184771e607fc77eda7f34906fa1caf610709d15a`
- `router-candidate-gate.sh`: `70c22067c456abcb9f659625b1012cd68cbdff086b74661fa700cb7bb926793b`
- `sidecar-auto-sync.sh`: `00f3b9258f6c90e0d74345ab2d4ff6115fa493f4709f3b715b887db6a0eb5f4e`
- VM36 回滚目录：`/root/openwrt-backup/cfip-throughput-reserve-phase-a-20261205-103626`

## 测试证据

- Git Bash 下完整回归：`all project regression tests passed`。
- Linux GitHub Actions `Linux lock tests` 对提交 `ec9c673`：`success`。
- 备用状态、同步集成、真实 PassWall 路径、Sidecar 和路由门控测试通过。
- 未保存密码、Token、UUID、订阅、私钥或完整配置。

## 下一步边界

先建立并审核 `.110` 最小权限、root-owned、可回滚的备用导出入口；在 `.110` 自然导出、VM36 只读导入、锁/新鲜度/错误隔离全部验证前，保持备用开关为 `0`，不修改五槽、DNS、Cloudflare、PassWall 或 cron。
