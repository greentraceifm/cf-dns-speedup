# CFIP Notion 同步草稿（2026-12-08）

## 同步状态

- GitHub `main`：实现提交 `422d0d8`，同步状态文档提交 `e6403ff`；实现提交的 Linux 锁测试工作流成功。
- 本机记忆：已写入 `C:\Users\Leopold\.codex\memories\cfip-auto-throughput-2026-12-08.md`。
- OpenClaw 记忆：已写入 `.140` 的 `/home/ubuntu/.openclaw/workspace/memory/cfip-auto-throughput-2026-12-08.md`，本机与远端 SHA256 一致。
- Notion：未确认写入。

## Notion 失败证据

通过现有 OpenClaw Notion MCP fallback 对当前维护手册记录的权威页进行 probe：

- 旧页 ID `362e3468562d81dd8942e5928e0d009b`：返回 MCP `-32603` 空错误。
- 当前权威页 ID `430e3468562d81ebaa78f6cbc23ed5f6`：仍返回 MCP `-32603` 空错误。

本轮没有使用临时 Token、直接 Notion API、绕过 OpenClaw 或重复写入。

## 待追加内容

应把以下文档内容追加到 Notion CFIP 项目页，并在写入后读回唯一 marker：

`CFIP-AUTO-THROUGHPUT-2026-12-08`

- `auto` 真实 PassWall benchmark 当前约 `0.39 MiB/s`，Cloudflare 10 MiB 约 `1.07 MiB/s`，OVH 目标超时。
- DNS 五槽三路一致，Xray 单进程和四监听正常，Google/YouTube SOCKS 均 HTTP 204。
- 已部署 runtime tag/address 到 UCI section 的只读诊断映射修复；歧义失败关闭，空 UCI 原值禁止应用型 benchmark。
- 稳定修复 dry-run：合格稳定候选 0，要求 3；未修改 DNS、Cloudflare、PassWall 或 cron。
- VM36 脚本 SHA256：`1d081f9ec00b98d2fdc4b1ef3dc4d990adb869f08f748958120445e419cd2972`。

