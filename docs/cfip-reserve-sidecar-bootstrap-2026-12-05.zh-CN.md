# CFIP 备用池 `.110` 安装包说明（2026-12-05）

## 当前状态

本地已生成并通过 Bash 语法、自测、备用池专项测试、Sidecar 测试和项目全回归的 root 安装包：

```text
tools/cfip-reserve-sidecar-bootstrap.sh
SHA256=00db61c69e525c76db38a76207f042362c61bf397199a8206509cbf2a0e3cda9
```

安装包只负责 `.110` Sidecar 备用观察端：更新 Sidecar 脚本和 reserve 导出器，安装 root-owned 的受限正式/备用导出入口，并把 `SIDECAR_RESERVE_ENABLED=1`、最低 `2.0 MB/s`、最多 12 个候选写入现有配置。

它不会启动 Sidecar，不重启 Docker/Ollama，不修改 DNS、Cloudflare、PassWall、cron 或 VM36。

## 投递边界

当前 `.140 -> .110` 的 `ollama-server` 身份被固定为只读 `read-cfip-export`，没有批准的 `.110` root 投递入口。因此不能使用该身份执行 `scp`、`cat >`、任意 shell 或伪造“上传成功”。本轮上传器已明确拒绝这种错误路径。

应将该文件通过受保护的管理员投递方式放到 `.110`，由 `.110` root 控制台执行：

```sh
sha256sum /tmp/cfip-reserve-sidecar-bootstrap.sh
bash /tmp/cfip-reserve-sidecar-bootstrap.sh --self-test
bash /tmp/cfip-reserve-sidecar-bootstrap.sh install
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

安装器在替换或后验失败时自动恢复 root-only 备份；不要手动重启服务或补跑 Sidecar。输出 `CFIP_RESERVE_INSTALL_ROLLBACK=PASS:<backup>` 后停止并报告备份路径。
