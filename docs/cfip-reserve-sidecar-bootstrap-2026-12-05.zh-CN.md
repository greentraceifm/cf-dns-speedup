# CFIP 备用池 `.110` 安装包说明（2026-12-07 修订）

## 当前状态

2026-12-07，`.110` 使用 `7476031` 时自测通过，预检在 `libexec_parent_missing` 处退出。旧版在检查该目录前已检查当时清单中的命令。更早一次安装的退出码 `127` 缺少对应的命令证据。

修订版 `7dfd84f` 将目录创建推迟到正式安装，并补查导出读取器调用的 `head`、`tr`、`wc`。本机生成器自测通过。Linux 全回归和隔离容器测试验证了缺目录时的只读预检、安全建目录，以及后检失败时恢复原文件、清理本次新建目录并保留既有目录。[GitHub Actions 验证记录](https://github.com/greentraceifm/cf-dns-speedup/actions/runs/47815661654)

```text
tools/cfip-reserve-sidecar-bootstrap.sh
SHA256=fd2acc64b78d88e3b4b04461ff0a72afdc8950dcfe30fa37c428077e197c0728
```

安装包只负责 `.110` Sidecar 备用观察端：更新 Sidecar 脚本和 reserve 导出器，安装 root-owned 的受限正式/备用导出入口，并把 `SIDECAR_RESERVE_ENABLED=1`、最低 `2.0 MB/s`、最多 12 个候选写入现有配置。
安装时还会精确把 `/home/ollama/.ssh/authorized_keys` 或 `/root/.ssh/authorized_keys`
中唯一的旧强制命令 `cat /var/lib/cfip-sidecar-export/candidates.latest.tsv` 迁移为
`/usr/local/sbin/read-cfip-export`；其他授权行、注释和文件元数据保持不变。迁移前后都有
哈希和格式校验，发现歧义或并发修改会拒绝安装。

它不会启动 Sidecar，不重启 Docker/Ollama，不修改 DNS、Cloudflare、PassWall、cron 或 VM36。

## 投递边界

当前 `.140 -> .110` 的 `ollama-server` 身份被固定为只读 `read-cfip-export`，没有批准的 `.110` root 投递入口。因此不能使用该身份执行 `scp`、`cat >`、任意 shell 或伪造“上传成功”。本轮上传器已明确拒绝这种错误路径。

由 `.110` root 控制台将固定提交的安装包下载到 `/root/cfip-reserve.sh`，先验证哈希并执行只读预检。

```sh
curl -fL --retry 3 \
  https://raw.githubusercontent.com/greentraceifm/cf-dns-speedup/7dfd84fa0e2b48b0286f4deb3091817438632a53/tools/cfip-reserve-sidecar-bootstrap.sh \
  -o /root/cfip-reserve.sh &&
chmod 700 /root/cfip-reserve.sh

echo 'fd2acc64b78d88e3b4b04461ff0a72afdc8950dcfe30fa37c428077e197c0728  /root/cfip-reserve.sh' | sha256sum -c - &&
  bash /root/cfip-reserve.sh --self-test &&
  bash /root/cfip-reserve.sh --preflight
```

`CFIP_RESERVE_PREFLIGHT=PASS` 表示本机当前的安装前检查通过。缺少命令时预检逐一输出 `CFIP_RESERVE_INSTALL_BLOCKED=missing_command:<命令>` 并以 `127` 退出。目录所有权、权限及服务状态另有独立标记。`/usr/local/libexec` 可以缺失，预检保持只读；安装阶段才在经检查的父目录下创建 root:root、0755 的目录。请保留报错标记和退出码，按具体原因处理。

只有在预检通过后才执行安装：

```sh
bash /root/cfip-reserve.sh install
```

期望输出包含：

```text
CFIP_RESERVE_BOOTSTRAP_SELFTEST=PASS
CFIP_RESERVE_INSTALL=PASS
CFIP_RESERVE_ENABLED=1
CFIP_SIDECAR_STARTED=0
CFIP_CRON_CHANGED=0
CFIP_DNS_CHANGED=0
CFIP_PASSWALL_CHANGED=0
```

安装完成后，先只读确认 `.110` 下一次自然 Sidecar 产出 `reserve-candidates.latest.tsv`，再单独部署/启用 VM36 reserve 导入端。不得在 `.110` 自然导出验证前开启 VM36 备用导入或写入 DNS。

## 失败处理

安装器在替换或后验失败时自动恢复 root-only 备份，并保留原文件权限/所有权，清理本次产生的临时 `.new`
文件；失败备份不会自动删除，并会输出 `CFIP_RESERVE_INSTALL_BACKUP_RETAINED=<backup>`。不要手动重启服务或补跑 Sidecar；出现失败标记后停止并报告完整标记行与退出码。
