# `.110` CFIP 固定 root 维护通道（2026-12-07）

## 结论

`.110` 不需要开启 root 密码登录，也不需要把 `ollama` 加入 `sudo` 组。
本项目使用一次性 root 控制台 bootstrap 建立一个独立的、最小权限、
可回滚 CFIP 维护通道：

```text
本机 -> 192.168.1.140 OpenClaw -> 192.168.1.110
```

之后本机只调用 `.140` 上的固定脚本。`.110` 上的维护 SSH key：

- 只允许来源 `192.168.1.140`；
- 禁止 agent、端口、X11 转发和 PTY；
- forced-command 固定为 `/usr/bin/sudo -n /usr/local/sbin/cfip-root-maintenance-v1`；
- sudo 只允许这一条 root wrapper；
- wrapper 只接受 `status`、`self-test`、`deploy-sidecar` 三个固定动作；
- `deploy-sidecar` 只接受两个固定文件名，并逐文件校验 SHA256、大小、语法和 root 所有权；
- 替换前创建 root-only 备份，后验失败自动恢复；
- 不启动或重启 Sidecar、Docker、Ollama、Sub2API、PassWall、DNS、VM 或 cron；
- 不修改 DNS、Cloudflare、订阅、凭据或完整配置。

这不是任意 root shell，也不应扩展成任意远程命令执行入口。

## 当前固定组件

本地仓库：

```text
tools/cfip-110-root-maintenance-bootstrap.sh
tools/cfip-110-maintenance-on-openclaw.sh
tools/Invoke-Cfip110RootMaintenance.ps1
tests/test-cfip-110-root-maintenance-static.sh
```

`.140` 固定调用入口：

```text
/home/ubuntu/.openclaw/tools/cfip-110-maintenance-on-openclaw.sh
```

`.110` 安装后组件：

```text
/usr/local/sbin/cfip-root-maintenance-v1
/etc/sudoers.d/cfip-root-maintenance-v1
/home/ollama/.ssh/authorized_keys
/var/backups/cfip-root-maintenance/
```

私钥只保存在 `.140`：

```text
/home/ubuntu/.ssh/cfip-110-root-maint-ed25519
```

不得复制到本机、仓库、报告、Notion 或 OpenClaw 记忆。

## 一次性安装

这一步必须在 `.110` 正常启动后的 root 控制台执行一次。不能从只有
`ollama` 的会话绕过，也不能通过 GRUB、initramfs、旧密码或任意 sudo
获得 root。

将仓库中的 bootstrap 放到 `.110`，然后在 root 提示符执行：

```bash
chmod 700 /root/cfip-110-root-maintenance-bootstrap.sh
bash /root/cfip-110-root-maintenance-bootstrap.sh --self-test
bash /root/cfip-110-root-maintenance-bootstrap.sh install
```

必须看到：

```text
CFIP_ROOT_CHANNEL_BOOTSTRAP_SELFTEST=PASS
CFIP_ROOT_CHANNEL_KEY=installed
CFIP_ROOT_CHANNEL_INSTALL=PASS
CFIP_ROOT_CHANNEL_RESTARTED=0
```

安装器会自动备份：

```text
/var/backups/cfip-root-maintenance/bootstrap-<随机目录>
```

若出现 `CFIP_ROOT_CHANNEL_BOOTSTRAP_ROLLBACK=...`，停止，不重试，不删除
备份目录。

## 日常调用

### 本机检查通道

```powershell
.\tools\Invoke-Cfip110RootMaintenance.ps1 -Status
.\tools\Invoke-Cfip110RootMaintenance.ps1 -SelfTest
```

### 本机部署 CFIP Sidecar 文件

```powershell
.\tools\Invoke-Cfip110RootMaintenance.ps1 -DeploySidecar
```

该命令通过 `.140` 固定入口传送已经在本机读取并计算 SHA256 的两个文件。
它不会启动 Sidecar；自然 timer 仍按原计划运行。

成功输出应包含：

```text
CFIP_ROOT_CHANNEL_DEPLOY=PASS
CFIP_ROOT_CHANNEL_RESTARTED=0
```

### 本机后验

部署后按原固定只读链路运行：

```powershell
.\tools\Invoke-CfipReadonlyAudit.ps1
```

后验不把一次性 `cfip-sidecar.service` 的 `inactive` 单独判为失败；
需要同时检查 timer、Result、退出码、最新自然报告和现有生产链路。

## 回滚

每次 `deploy-sidecar` 都会在 `.110` 创建：

```text
/var/backups/cfip-root-maintenance/deploy-<随机目录>
```

如果文件替换、语法校验、root 所有权或 timer 后验失败，wrapper 自动恢复
原文件并输出：

```text
CFIP_ROOT_CHANNEL_ROLLBACK=<备份目录>
```

不得手工删除临时文件，不得重启服务，不得再次重复安装。

## 权限与安全约束

禁止以下行为：

- 开启 root 密码 SSH 登录；
- 把 `ollama` 加入 `sudo` 组；
- 使用 `sudo -S`、`sudo sh -s`、任意 shell 或旧密码回退；
- 复用只读导出 key 执行部署；
- 关闭严格主机密钥校验；
- 把 `.140` 私钥拷回本机；
- 修改 `.110` 的 Sub2API、Docker、Ollama、网络、DNS、Cloudflare、PassWall 或 cron；
- 用 `deploy-sidecar` 传送任意路径或任意文件。

如果本机固定入口报 `key_missing`、`key_permissions`、主机密钥错误或
forced-command 拒绝，停止并报告原始错误；不要切换密码或扩大权限。

## 状态与下一步

在一次性 root bootstrap 尚未成功前，项目状态是：

```text
CFIP_ROOT_CHANNEL=NOT_INSTALLED
```

bootstrap 成功且 `.140` 固定入口 `-Status`、`-SelfTest` 均通过后，状态才可
记为：

```text
CFIP_ROOT_CHANNEL=ACTIVE
```

备用池是否启用仍由独立的 Sidecar/VM36 自然周期验收决定。本维护通道建立
成功，不等于备用候选已经进入 VM36，也不等于 DNS 已被修改。
