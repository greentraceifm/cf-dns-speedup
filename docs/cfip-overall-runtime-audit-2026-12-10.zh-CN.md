# 2026-12-10 CFIP 运行与修复记录

北京时间 15:00 的部署后核验显示，正式采集、自然同步、五槽解析和代理连通性正常。`auto` 实际下载速度低于 6.5 MiB/s 的目标。备用观察层修复已部署到 VM36，`.110` 的受限读取器待管理员安装。

## 本日自然周期

| 时间（北京时间） | 生产证据 |
| --- | --- |
| 03:57:08 | `.110` 完成自然采集。正式导出 3 条，备用导出 0 条。备用文件有正确的 15 列表头，155 字节。文件时间与 systemd 日志一致。 |
| 04:35 至 04:36 | 三个主槽均完成第三个连续自然日的双轮隔离 Xray 验证，当日六次均以 HTTP 200 收到完整的 20 MiB。 |
| 04:36:31 | 任务 `20261210T043500-16073` 以 `updated` 结束。历史记录与最新报告一致，唯一更新是 `auto3` 从 `104.26.7.141` 切至 `104.21.37.100`。 |
| 14:36 至 14:49 | PassWall 实际出口映射到 `auto`。20 MiB 完整下载为 4.48 MiB/s。随后通过 SOCKS 分别从 Cloudflare 和 OVH 完整下载 10 MiB，速度为 2.79 和 1.78 MiB/s，三次均为 HTTP 200。 |
| 15:00 | `.110` timer 为 active/enabled，Sidecar 上次成功、空闲时 inactive。Sub2API、PostgreSQL、Redis 均 healthy。VM36 的 Xray、四个监听、四把项目锁及唯一 04:35 同步 cron 正常。Google 和 YouTube 在 VM36 默认与 SOCKS 路径均返回 204。 |

`.110` 直连 Google 和 YouTube 收到连接重置。VM36 的代理连通性和两站点下载都有独立实测。当前证据支持吞吐不足，无法定位瓶颈在接入链路、代理出口或内容服务，也没有对 X App 的实际视频分段做端到端测量。

## 五槽与备选

Cloudflare 只读 API、VM36 本地解析器、`192.168.1.1` 和 `1.1.1.1` 的五槽结果一致。

| 槽位 | 当前 IPv4 | 最近三日隔离测量最低值（MiB/s） |
| --- | --- | ---: |
| `auto` | `162.159.237.251` | 4.23 |
| `auto1` | `104.26.1.38` | 4.44 |
| `auto2` | `104.17.129.81` | 4.15 |
| `auto3` | `104.21.37.100` | 4.25 |
| `auto4` | `104.17.131.246` | 本日资格表中无该项 |

另有未占槽的竞争候选 `172.67.74.75`，三日最低 4.22 MiB/s。当天稳定修复预演针对 `auto` 得到 `stable_candidates=0`、`min_required=3`、`updates=0`。旧冠军池有 10 个条目，其中 4 个标记稳定；最新 `last_seen` 和实际路径观察历史都停在 7 月 29 日。它们不能证明当前存在 4 个可直接顶替主槽的地址。要判断有无更快出口，需要同一时窗内可比的真实路径测量。现有应用型比较会重启 PassWall，需要单独安排维护窗口。

## 确认的缺陷与修复

1. 当日 `.110` 正常生成只有表头的备用导出。正式读取器经 VM36 拉取成功，旧备用读取器返回 1。发布包中的读取器和 VM36 导入校验器均要求至少一行数据。修复接受合法空表，报告 `no_candidates`。缺失文件、错误表头、损坏行仍有独立处理，空表不会增加候选的资格或历史样本。
2. 父同步任务持锁时，备用导入器会把父锁当成外部竞争，正常退出而未出具结果，旧调用方按退出码记录导入成功。这是备用开关启用后可复现的问题。现在子进程核对继承的文件描述符与实际锁文件，并验证锁的所有权；来自其他任务的锁仍生效。父任务得到匹配本次输入的导入报告后才记录结果。

代码提交 `2186478`、`270ba01`。GitHub Actions `48491472431` 验证最终代码，包括 Linux 原生 flock、嵌套及外部竞争、完整回归、备用安装包和受限维护包。VM36 两个已部署脚本的 SHA256 为：

```text
01f6a91271f6731515346dc34039238a4d052895b199d68fb9102cf5df1e1c11  cf-dns-speedup.sh
dbc5ef6f5b4fbb447fef5d6ea5df0f697eaad0ee7eb47c99e152b5e1b109842e  sidecar-auto-sync.sh
```

VM36 备份在 `/root/openwrt-backup/reserve-empty-lock-20261210-mkIhOC`。部署前后 Xray PID、监听、cron、PassWall 配置、同步历史和最新报告的快照一致。VM36 通过临时目录中的空表、父锁及外部锁后验。维护期间未手工执行同步、扫描或 canary，也未写 DNS。备用导入开关保持默认关闭，后续自然周期不会自动启用它。

## `.110` 唯一待安装文件

`.110` 受限 root 入口的发布清单只包含 `cfip-sidecar.sh` 和 `export-reserve-candidates.py`。线上读取器仍为旧版本。下列操作由已有 `.110` root 控制台执行，限定在一个文件。新版读取器已用普通账号对当天的真实导出逐字节比对通过。

```bash
(
  set -eu
  cd /usr/local/libexec/cfip-sidecar
  f=read-cfip-reserve-export
  echo "373ccbca200c675f03ab10f29331f4bd05587bd9a25a08dba5853c8185a130e8  $f" | sha256sum -c -
  t=$(mktemp .reader-XXXXXXXX)
  trap 'rm -f "$t"' EXIT
  cp /tmp/cfip-reader-fix-tAai6OpE/read-cfip-reserve-export "$t"
  echo "684eda232072d3679dc88f43d23bae775289142bb7b9172e42d8ddfffd8b2a59  $t" | sha256sum -c -
  sh -n "$t"
  sh "$t" | cmp - /var/lib/cfip-sidecar-export/reserve-candidates.latest.tsv
  backup=$(mktemp -d /var/backups/cfip-sidecar/reader-XXXXXXXX)
  cp -p "$f" "$backup/$f"
  chmod 755 "$t"
  mv -fT "$t" "$f"
  echo "READER_INSTALLED backup=$backup"
)
```

`/tmp` 暂存可能在重启后清理。届时可从上述固定提交的 `sidecar/read-cfip-reserve-export.sh` 重新暂存，并核对同一 SHA256。安装后，应从 VM36 经既有受限 SSH 分别读取正式及备用导出，核对退出码和文件表头。备用 TSV 可以有零行数据；新鲜度以 `.110` 文件时间和自然采集日志交叉确认。需要回滚时，从命令返回的备份目录恢复该读取器。备用导入启用和自然运行验收是后续独立步骤。
