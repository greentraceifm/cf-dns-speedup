# CFIP `.110` Sub2API 通讯依赖与应急备用池完整实施手册

**版本：** 1.1
**日期：** 2026-12-07
**适用范围：** `.110` Sub2API 恢复、CFIP Sidecar 备用池阶段 A 安装、安装后验收与回滚
**生产原则：** 先恢复通信，再执行 root 部署；不得让 Codex/OpenClaw 的通信依赖成为部署前置故障

## 0. 先看结论

`.110` 的 Sub2API 是当前维护通信所依赖的服务。任何会先重启 `.110`、进入 GRUB 恢复 shell、停止 Docker 或拆除 Sub2API 容器的流程，都不能作为本项目的默认实施流程。

本手册将工作拆成两条相互独立的路径：

1. **通信恢复路径：** 使用 `.110` 上现有的白名单命令恢复 Sub2API。
2. **备用池部署路径：** 由已经登录的正常系统 root 管理会话执行安装器。

如果第 2 条路径没有可用的 root 管理会话，本轮必须停在这里，不得通过重启、GRUB 恢复模式、旧密码或任意 sudo 绕过。

## 1. 生产拓扑

```text
维护控制面：本机 -> 192.168.1.140 OpenClaw -> 192.168.1.110
生产数据面：192.168.1.110 Sidecar -> VM36 192.168.1.254 -> Cloudflare
```

- `192.168.1.110`：Sub2API、Sidecar、Docker、PostgreSQL、Redis。
- `192.168.1.140`：OpenClaw 维护跳板。它不是备用池的生产数据中继。
- `192.168.1.254`：OpenWrt、PassWall、DNS、CFIP 自动同步和 Cloudflare 写入端。
- `.110` 现有 `ollama` 用户没有通用 root 权限。
- `ollama` 目前只允许通过白名单入口运行：

```text
/usr/local/sbin/sub2api-maintenance
/usr/local/sbin/cfip-maintenance-audit
```

不得把上述入口当成任意 root shell。不得使用任意 `sudo sh -s`、旧密码、关闭主机密钥校验或绕过 `.140`。

## 2. 当前安装包基线

备用池安装包只更新 `.110` 的 Sidecar 备用观察端。2026-12-07 之前生成的旧包
`00db61c69e525c76db38a76207f042362c61bf397199a8206509cbf2a0e3cda9` 已作废，不得执行。
当前包还会精确迁移唯一旧 SSH forced-command：
`cat /var/lib/cfip-sidecar-export/candidates.latest.tsv` ->
`/usr/local/sbin/read-cfip-export`；其他授权行、注释和原文件元数据保持不变。
迁移有授权文件哈希、格式、并发变化和幂等校验，失败会停止。

备用池安装包只更新 `.110` 的 Sidecar 备用观察端。它不会：

- 启动或重启 Sub2API；
- 启动或重启 Sidecar；
- 重启 Docker 或 Ollama；
- 修改 DNS、Cloudflare、PassWall、VM36 或 cron；
- 创建新 cron；
- 手工补跑自然周期。

安装包：

```text
tools/cfip-reserve-sidecar-bootstrap.sh
```

预期 SHA256：

```text
a6fef8a886271bf31347af5dc53b19cdb9bb0edfa02d9f4d3971973788d8e70b
```

安装成功时应看到：

```text
CFIP_RESERVE_INSTALL=PASS
CFIP_RESERVE_ENABLED=1
CFIP_SIDECAR_STARTED=0
CFIP_CRON_CHANGED=0
CFIP_DNS_CHANGED=0
CFIP_PASSWALL_CHANGED=0
```

## 3. 强制停手条件

出现以下任一情况，立即停止，不要猜测或扩大权限：

1. `sub2api-maintenance restart` 返回非零。
2. `sudo` 提示不允许执行该命令。
3. 安装器 SHA256 不匹配。
4. 当前不是正常启动的系统 root 会话，而是 GRUB、initramfs 或 recovery shell。
5. 安装器 `--self-test` 失败。
6. 安装器输出 `CFIP_RESERVE_INSTALL_ROLLBACK=FAILED`。
7. 需要手工启动 `cfip-sidecar.service`、重启 Docker、修改 DNS 或修改 Cloudflare。
8. 需要输入、读取、复制密码、Token、UUID、订阅或私钥。
9. 无法确认当前执行目标确实是 `.110`。

停手后只保留错误文本和退出码，不要反复重试。

## 4. Sub2API 紧急恢复流程

### 4.1 适用场景

适用于：

- OpenClaw 无法继续调用 `.110`；
- `.110` 控制台仍可进入；
- 当前登录用户是 `ollama`；
- 不希望重启整台虚拟机。

### 4.2 控制台操作步骤

在 `.110` 正常系统控制台中，看到类似下面的提示符后操作：

```text
ollama@ollama-server:~$
```

**步骤 1：确认当前身份。**

```bash
id
```

期望看到用户为 `ollama`。不要因为看到 `root` 账号存在，就尝试 `sudo -i`；存在 root 账号不代表当前用户拥有通用 root 权限。

**步骤 2：确认白名单。**

```bash
sudo -n -l
```

必须能看到：

```text
(root) NOPASSWD: /usr/local/sbin/sub2api-maintenance
```

**步骤 3：只通过白名单恢复 Sub2API。**

```bash
sudo -n /usr/local/sbin/sub2api-maintenance restart
```

该命令可能没有详细进度输出，这是正常的。不要在它运行期间关闭控制台窗口。

**步骤 4：记录退出码。**

如果需要确认命令是否成功，可执行：

```bash
sudo -n /usr/local/sbin/sub2api-maintenance restart; echo "SUB2API_RESTART_RC=$?"
```

期望：

```text
SUB2API_RESTART_RC=0
```

**步骤 5：等待通信恢复。**

退出码为 `0` 后等待约 30 至 60 秒，再从本机重新连接 OpenClaw。通信恢复后，由固定只读审计确认：

- `sub2api` healthy；
- `sub2api-postgres` healthy；
- `sub2api-redis` healthy；
- Web 健康检查 HTTP 200；
- Ollama 健康检查 HTTP 200。

### 4.3 紧急恢复失败时

以下情况都要停止：

```text
sudo: a password is required
sudo: not allowed
SUB2API_RESTART_RC!=0
```

此时不要执行：

```bash
sudo -i
systemctl reboot
systemctl restart docker
docker compose down
docker system prune
```

需要合法的管理员/root 控制台执行已批准的 Sub2API 维护入口。不要把恢复模式当成普通服务恢复方式。

## 5. 为什么不能先重启或进入 GRUB root shell

进入 GRUB 的 root shell 只代表进入了离线或恢复环境，不代表：

- Docker 已启动；
- Sub2API 容器已启动；
- PostgreSQL 和 Redis 已启动；
- OpenClaw 能重新连接；
- 网络、挂载和系统服务已经恢复。

如果在 Sub2API 仍是通信依赖时先重启 `.110`，Codex/OpenClaw 可能无法继续发送后续指令。因此：

1. 普通恢复优先使用 `sub2api-maintenance restart`。
2. 只有已有正常系统 root 管理会话时，才执行备用池安装。
3. 不为了获得 root 权限而主动重启 `.110`。

## 6. 备用池安装前置条件

只有下面全部满足，才允许执行安装器：

- Sub2API 已恢复，OpenClaw 通讯可用；
- `.110` 已经正常启动进入 systemd，而不是 recovery shell；
- 有已登录的合法 root 管理会话；
- 安装器文件已经通过受保护方式放到 `.110`；
- 文件 SHA256 与本手册基线完全一致；
- 本轮没有 Sidecar 正在执行；
- 用户已确认允许安装备用观察端。

如果只有 `ollama` 普通控制台，没有 root 会话，则不要执行安装器。普通用户执行 `--self-test` 可以成功，但执行 `install` 会因 UID 非 0 退出；这不是安装器故障。

## 7. root 控制台安装步骤

### 7.1 确认是正常系统 root

在已登录的正常系统 root 控制台中，提示符应类似：

```text
root@ollama-server:~#
```

先执行：

```bash
id -u
```

必须输出：

```text
0
```

如果看到 `grub>`、`(initramfs)` 或其他恢复环境提示符，立即退出本流程，不要安装。

### 7.2 计算安装包哈希

如果文件在 `/tmp`：

```bash
sha256sum /tmp/cfip-reserve-sidecar-bootstrap.sh
```

如果文件在 `/home/ollama`：

```bash
sha256sum /home/ollama/cfip-reserve-sidecar-bootstrap.sh
```

输出必须等于：

```text
a6fef8a886271bf31347af5dc53b19cdb9bb0edfa02d9f4d3971973788d8e70b
```

不一致就停止，不要执行。

### 7.3 运行自测

以 `/tmp` 为例：

```bash
bash /tmp/cfip-reserve-sidecar-bootstrap.sh --self-test
```

必须看到：

```text
CFIP_RESERVE_BOOTSTRAP_SELFTEST=PASS
```

### 7.4 执行安装

```bash
bash /tmp/cfip-reserve-sidecar-bootstrap.sh install; echo "CFIP_INSTALL_RC=$?"
```

成功时必须看到：

```text
CFIP_RESERVE_INSTALL=PASS
CFIP_RESERVE_ENABLED=1
CFIP_SIDECAR_STARTED=0
CFIP_CRON_CHANGED=0
CFIP_DNS_CHANGED=0
CFIP_PASSWALL_CHANGED=0
CFIP_INSTALL_RC=0
```

安装器会创建 root-only 备份，并在替换或后验失败时自动回滚。若看到：

```text
CFIP_RESERVE_INSTALL_ROLLBACK=PASS:<备份目录>
```

说明安装没有保留生产变更，应停止并记录备份目录。

如果看到：

```text
CFIP_RESERVE_INSTALL_ROLLBACK=FAILED:<备份目录>
```

不要重启服务、不要删除文件、不要重复执行安装器；保留现场并交管理员处理。

## 8. 安装后操作顺序

安装完成后，**不要**手动启动以下任务：

```text
cfip-sidecar.service
scan
diagnose
canary
sidecar-auto-sync
```

也不要重启：

```text
Docker
Ollama
PassWall
DNS
VM36
```

安装后只做两件事：

1. 通过固定只读入口确认 Sub2API、PostgreSQL、Redis 仍健康。
2. 等待下一次自然 Sidecar 周期，确认备用导出文件出现。

在 `.110` 的自然备用导出尚未确认前，不要启用 VM36 备用导入端，不要手工写 DNS，不要写 Cloudflare。

## 9. 安装后验收清单

### `.110`

- Sub2API、PostgreSQL、Redis healthy；
- Docker 正常；
- `cfip-sidecar.timer` 为 active/enabled；
- Sidecar 一次性任务没有被手工启动；
- 最新自然报告可追溯；
- `reserve-candidates.latest.tsv` 出现且格式有效；
- 无残留 Xray JSON；
- 无瞬时 CFIP 容器；
- `cfip-direct` 无异常附着；
- Ollama 无异常驻留模型。

### VM36

- 既有生产脚本哈希未被无关变更；
- 唯一 `04:35` cron 保持不变；
- 旧 `06:30` cron 不存在；
- 项目锁空闲；
- PassWall 一个有效 Xray 进程；
- `1070`、`1041`、`11400`、`15353` 监听存在；
- `auto` 至 `auto4` 三路 DNS 答案一致；
- Google/YouTube 默认和 SOCKS 路径继续通过 HTTP 204；
- Cloudflare 没有未授权写入。

### 通讯链路

```text
本机 -> 192.168.1.140 -> 192.168.1.110
本机 -> 192.168.1.140 -> 192.168.1.254
```

任何一跳固定入口失败，都停止，不切换旧密码、不关闭主机密钥校验、不改成任意 SSH。

## 10. VM 或 `.110` 重启后的恢复流程

重启不是备用池安装的前置步骤。只有在另有明确维护窗口并且确实需要重启时，才使用本节。

### 正常启动后

1. 等待系统完全进入正常登录界面。
2. 不停留在 GRUB、initramfs 或 recovery shell。
3. 以 `ollama` 登录后执行：

```bash
sudo -n /usr/local/sbin/sub2api-maintenance restart
```

4. 等待 30 至 60 秒。
5. 由 OpenClaw 固定只读审计确认三个容器和健康检查。

### 如果系统启动后 Sub2API 没有自动恢复

不要执行未知的 `docker compose` 命令，也不要删除容器。使用现有白名单入口恢复：

```bash
sudo -n /usr/local/sbin/sub2api-maintenance restart
```

如果该入口本身失败，需要管理员检查 Docker、挂载和现有 Compose 状态。该检查必须在管理员入口内完成，不通过猜测命令完成。

### 长期自动恢复建议

这是独立的后续维护项，不应在备用池安装中顺手修改：

- 确认 Docker 服务启用；
- 确认三个既有容器的重启策略；
- 确认数据卷和 Compose 项目路径在开机后可用；
- 用一次受控重启窗口验证；
- 验证失败时使用既有快照或管理员回滚。

在这些证据完成前，不要声称“重启后一定自动恢复”。

## 11. 回滚规则

### 安装器回滚

安装器在替换或后验失败时自动回滚。看到 `CFIP_RESERVE_INSTALL_ROLLBACK=PASS` 后：

1. 保存备份目录路径；
2. 不再次运行安装器；
3. 不启动 Sidecar；
4. 通过固定只读入口确认 Sub2API 和生产链路；
5. 将失败输出交由管理员审核。

### Sub2API 恢复失败

Sub2API 恢复失败时：

1. 不重启整台 VM；
2. 不执行 `docker system prune`；
3. 不删除容器和数据卷；
4. 不修改 DNS、PassWall 或 Cloudflare；
5. 保留命令、退出码和控制台时间；
6. 使用管理员入口排查。

## 12. 禁止事项

- 不通过 OpenClaw 记忆恢复密码；
- 不把密码、Token、UUID、订阅或私钥写进报告；
- 不用旧密码回退；
- 不关闭 `StrictHostKeyChecking`；
- 不使用任意 root shell；
- 不让 `.140` 关机影响自然数据面；
- 不恢复旧 `06:30` cron；
- 不手工替换五个 DNS 槽位；
- 不因备用池安装而重启 PassWall、DNS、Docker、Ollama 或 VM；
- 不在自然周期外手工补跑 Sidecar 或同步；
- 不把一次性 Sidecar service 的 `inactive` 误判为失败。应同时看 `Result=success`、退出码和 timer。

## 13. 一页式操作卡

### Sub2API 不通

```bash
sudo -n /usr/local/sbin/sub2api-maintenance restart
echo "SUB2API_RESTART_RC=$?"
```

退出码为 `0` 后等待通信恢复。非 `0` 停止。

### 备用池安装

仅限正常系统 root：

```bash
id -u
sha256sum /tmp/cfip-reserve-sidecar-bootstrap.sh
bash /tmp/cfip-reserve-sidecar-bootstrap.sh --self-test
bash /tmp/cfip-reserve-sidecar-bootstrap.sh install
```

必须满足：

```text
uid=0
SHA256 匹配
SELFTEST=PASS
INSTALL=PASS
SIDECAR_STARTED=0
DNS_CHANGED=0
PASSWALL_CHANGED=0
```

### 失败

```text
停止
保留现场
不重试
不重启
不绕过
```

## 14. 最终验收结论模板

完成后报告必须明确写出：

```text
通信恢复：PASS / FAIL
安装包哈希：MATCH / MISMATCH
安装器自测：PASS / FAIL
备用池安装：PASS / ROLLED_BACK / BLOCKED
Sub2API：healthy / unknown
Sidecar timer：active+enabled / unknown
自然备用导出：present / absent / not_yet_due
VM36 备用导入：disabled_until_export_verified
DNS/Cloudflare：unchanged / unknown
PassWall：unchanged / unknown
重启服务：none / explicitly_authorized
```

本手册的核心成功标准不是“强行完成安装”，而是：

1. Sub2API 通讯不断链或可用白名单恢复；
2. root 部署有独立入口；
3. 安装失败可回滚；
4. 自然 Sidecar 周期不被手工干扰；
5. DNS、Cloudflare、PassWall 和现有 cron 不被越界修改。
