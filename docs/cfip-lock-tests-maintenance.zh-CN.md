# CFIP 锁测试维护说明

## 目的

CFIP 的生产锁依赖 Linux 内核提供的真实 `flock`。Windows Git Bash 不一定提供该能力，因此本机便携性测试与真实锁竞争测试必须分开判断。

## 测试模式

普通项目回归保持兼容：

```sh
bash tests/run-all-regression-tests.sh
```

在没有真实 `flock` 的 Windows Git Bash 中，部分测试会显示 `skipped`，不能把该结果解释为真实锁竞争通过。

严格锁测试必须在原生 Linux、Linux VM 或 Ubuntu GitHub Actions 中运行：

```sh
bash tests/run-lock-tests.sh
```

该入口自动设置：

```text
CFIP_REQUIRE_REAL_FLOCK=1
```

如果找不到真实 `flock`，入口和三个锁测试都会以非零状态失败，不会使用 mock 或伪造实现掩盖环境缺口。

## 覆盖范围

严格入口覆盖：

- 主项目锁的忙/闲、遗留目录、符号链接和异常状态；
- 主项目锁与 Sidecar 同步锁、PassWall 观察锁之间的真实竞争；
- Sidecar host maintenance lock 的真实忙/闲语义。

测试只使用随机临时目录和仓库测试夹具，不读取生产配置，不连接 `.110`、VM36、Cloudflare 或任何维护跳板。

## GitHub Actions

`.github/workflows/lock-tests-linux.yml` 在 Ubuntu runner 上先确认 runner 提供 `flock`，再以 `CFIP_REQUIRE_REAL_FLOCK=1` 运行完整项目回归。锁相关生产脚本（包括 `passwall-node-observe.sh`）或测试变更都会触发该 workflow。测试作业有 15 分钟上限；checkout 不保留 Git 凭据。workflow 权限仅为 `contents: read`，不使用 secrets，不上传生产日志或配置。

锁竞争测试的 holder 启动等待有 5 秒上限。退出或信号中断时先请求正常释放，等待有界；超时后发送 TERM，再发送 KILL 并回收子进程，避免测试挂起或遗留仍持锁的 holder。

Linux 本地复现完整 CI 门禁：

```sh
CFIP_REQUIRE_REAL_FLOCK=1 bash tests/run-all-regression-tests.sh
```

## 运行边界

- 不要在 Windows 中安装或编写假的 `flock`；
- 不要为了通过测试修改生产锁协议；
- 不要把普通回归的退出码 `0` 当作真实锁测试通过；
- 生产锁问题必须先在隔离 Linux 环境复现，再进入生产变更评审。

## 回滚

本测试设施变更不触及生产运行状态。回滚时删除严格入口、GitHub workflow 和本说明，并恢复三个测试脚本即可。
