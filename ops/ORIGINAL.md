# 无备份模式的部署和更新

**仅供决定不做备份的全新安装。磁盘损坏无法恢复数据。** 不创建备份密钥、备份目录、独立副本、恢复点或恢复演练，不挂载备份卷，也不提供导入恢复。原有三卷安装继续使用[默认方式](README.md)，不可切换策略、删除卷或把历史数据放进新目录重认领。

## 与默认模式的边界

| 检查项 | 默认备份 | 显式无备份 |
| --- | --- | --- |
| 主机配置 | 旧配置可省略 `backup_mode`，默认 `enabled` | [专用配置](host.no-backup.example.json)中写 `"backup_mode": "disabled"`，控制器同时带 `--require-no-backup` |
| 服务 | [三卷模板](compose.yaml)，保留密钥、恢复点和原控制状态 | [两卷模板](compose.no-backup.yaml)，固定 `LANTERN_BACKUP_MODE=disabled`、`BACKUP_DIR=`，另挂只读维护目录 |
| 状态绑定 | 当前签发收据与备份、演练摘要 | 当前签发收据与 `volume_check`，只含策略、接口、格式、安装及提交摘要、序号和是否认领 |
| 可执行操作 | 原有备份、核验、受审恢复和兼容的程序回退 | 仅允许同格式、无迁移的向前切换。出错隔离，禁止恢复旧数据或自动换回程序 |

无备份不影响管理口令、管理身份找回、访问撤销、清理到期数据或设备授权。保护卷仍是单写和连续性检查的必要组成部分。SQLite 的 WAL、临时提交记录和原始附件属于正在使用的业务数据，不能靠它们重建丢失的磁盘。管理身份找回证明只能用于登录，无法恢复笔记或附件。不要开启额外的卷复制、备份任务或密钥导出。

## 首次安装与认领

1. 先完成[通用准备](README.md#首次接入前)第 1 至 4 项，包括独立签发校验、私库只读身份、域名、HTTPS、固定代理来源和禁止缓存。仅从已独审的主机工具目录加载控制器、`original.py` 等同版模块，勿从下载的镜像或附件更新控制程序。使用具备递归只读绑定能力的 Linux 内核和 Docker。原生目标机短验必须通过。隔离环境用 [smoke_original.py](smoke_original.py) 验证空卷和停启。
2. 全新空的 `/srv/lantern/data` 和 `/srv/lantern/guard` 分属独立目录，属主 `10001:10001`、权限 `0700`。两者不重叠、无符号链接或子挂载。另设 `/srv/lantern/gate`，属主为 root、权限 `0755`，仅保存无秘密的 `maintenance` 标记。应用与执行文件匹配的代理都只读挂载该目录。标记固定内容为 `maintenance`，权限 `0644`。不把业务卷或 Docker 套接字挂给代理。若存在任何安装记录、未知目录内容、备份密钥或未清维护标记，先停下核对，禁止清空重试。
3. 把明确选择策略的配置安装为 `/etc/lantern-update/host.json`，`/var/lib/lantern-update` 归 root、权限 `0700`。替换示例域名与容器名，示例值不可用于真实发布。先在只有部署者可访问的入口认领，其他来源始终响应维护。限制整个管理界面和身份接口，不能仅隐藏按钮。
4. 使用已正式发布并取得晋级证明的数字发行 ID。在与更新单元一致、受保护的受限运行环境中按顺序执行。首次准备会拉取精确镜像，前后检查可用内存至少 416 MiB，不借用其他进程的内存，检查磁盘及程序能力。它不初始化卷、不写控制状态、不启动服务。将核准的完整源设为 `LANTERN_IMAGE=<registry_host>/siyuan-lantern-runtime@sha256:<核准的 AMD64 摘要>`，并设置与主机配置一致的 `PUBLIC_URL`、`TRUSTED_PROXY`。只使用固定 Compose 文件和项目名。

```sh
cd /opt/lantern-update
python3 -I -B controller.py --require-no-backup --plan-first "$RELEASE_ID"
python3 -I -B controller.py --require-no-backup --prepare-first "$RELEASE_ID"
docker compose --env-file /dev/null -p lantern -f compose.no-backup.yaml config --quiet
docker compose --env-file /dev/null -p lantern -f compose.no-backup.yaml run --rm --no-deps --pull never -T lantern -init
docker compose --env-file /dev/null -p lantern -f compose.no-backup.yaml up -d --no-build --pull never --no-deps lantern
```

5. 仅部署者在受保护的本机通道使用 `/guard/claim`，30 分钟内完成认领。不要打印证明或复制到日志、聊天和仓库。认领前 `/healthz` 可用、`/readyz` 为 503 属于预期。认领后核对 `/readyz` 为 200、`X-Lantern-Backup-Mode: disabled`、协议、管理资源、设备能力和维护门实效。再开放已确认的入口。初始化命令不可重跑，后续干净重启只用原卷、原镜像、同一模式和相同地址。
6. **采纳会进入真实商店流程。** 仅在发布权限、商店契约、空店首发许可或已在售的精确 ZIP 均已核准后执行 `python3 -I -B controller.py --require-no-backup --adopt "$RELEASE_ID"`。控制器认证实际运行镜像、挂载、协议、已认领原卷和入口。首次采纳不重建、不停服、不写恢复点。拉取前后都要求 `MemAvailable ≥ 416 MiB`，运行中的写者不会被停止，因此折算量为零。镜像拉取后仍须为同一进程。完成后只选用[无备份更新单元](lantern-update-no-backup.service)和[对应定时器](lantern-update-no-backup.timer)。不要和默认单元混用。两个模式共用同一个排他锁。没有已采纳状态时轮询不会自行初始化。

### 首次采纳中断

第一次成功认证已认领的原卷后，控制器立即把发行 ID、完整收据摘要和见证保存为 `adopting`，随后才预检商店、复开业务检查并第二次读取原卷。在此阶段，`active` 仅指已绑定的运行实例，轮询没有上架权限。中断后只能对**同一发行 ID、同一收据**重新执行 `--require-no-backup --adopt`。不能删状态、换发行或重新初始化。预检已经见过目标 ZIP 时保留只读回查限制。

序号增加且能够证明之前的提交时，保留更高的可信见证，等同一发行的两次核查稳定后再采纳。相同序号却出现不同摘要、身份漂移、历史位置缺失或矛盾时，立即关门并持久保存 `isolated`，保留最初的收据与最后可信见证。代理确认失败也不能清除隔离记录。下次运行先重新尝试封闭入口，不发布、不重新绑定。不得通过切回默认备份模式或改写序号恢复。

## 可更新的条件

- GitHub 信任链、双架构检查、不可变的五件附件、已知商店前序和重复上架限制与[默认流程](README.md)一致。插件协议仍为 1.4。受签发的 `release.json.storage` 必须逐项匹配[兼容清单](../review/compatibility.json)，包括 `migration=none`、数据与内容格式 1、规则 3、核验接口 `original-volumes-v1`。无该声明的旧发行只支持原有备份流程。禁止跳过必要前序，跳过未晋级发行仍需独立受审冻结。
- 控制器每次带着上次见证的 `Sequence` 调用 `-witness-sequence`。读者在核完整条连续裁决链时返回该位置的 `decisions.Hash`。必须与已存的原提交摘要一致。序号升高不能单独证明连续，同序必须整份证明相同。确认有效的新提交才可替代旧见证。候选程序单独不兼容时停在停服前，已运行实例出现明确矛盾则立即重关门并持久进入 `isolated`。旧程序若不支持这个参数或缺少准入响应头，不具备双卷切换条件。
- 先复核已采纳发行、目标发行及其直接前序，检查磁盘和内存，拉取精确摘要并复核原进程。两个程序分别在禁网、只读根、无能力、无凭据、无备份卷的临时容器中使用 `-verify-live`。原卷由 Docker 递归只读绑定，参数包括 `readonly,bind-propagation=rprivate,bind-recursive=readonly`。核验要求实际写者占锁、WAL 与共享内存齐全、无待决事务、精确表结构、连续裁决、时钟、安装身份、业务摘要、可达对象和协议一致。禁止给在线库设置 `immutable=1`。缺少能力、需要迁移、序号倒退、同序异摘要、程序判断不一致均在停服前拒绝。
- 预检通过才原子记录候选与商店前序。放置维护标记并核实专用 503 响应，应用自身同时封闭新业务写入、附件后续分段和到期清理。关门前已受理的撤权仍按原操作号和正常授权完成移除与核验。维护期间不接受新的屏障。写者忙、屏障未清、撤权仍在核验或两库有待决记录时，就绪不能通过。新旧程序只读核对相同提交后，停服前再次核实维护标记、原进程、就绪 200 和唯一的 `X-Lantern-Admission: closed`。若入闸期间撤权使提交变化，保留有效撤权并暂停切换，不回退数据。停机后使用 `-verify-stopped` 重新检查两卷、共享锁、干净停机、无未合并 WAL 和原提交。随后仅启动目标程序，在维护门内再次用两个程序只读复核。撤门后核对真实业务、原卷历史和管理资源，确认准入状态为 `open`。离开 `opening` 前、准备写入商店前都要复验历史。原见证位置不符则持久隔离，不得上架，重启也不放行。
- 模式、卷、原提交或排他性不明时禁止更改记录来消除报错。切换中断或未知写入一律维持隔离。轮询对 `switching`、`volumes-verified`、`opening`、`isolated` 先尝试关门，再停止，不依赖 GitHub 在线。控制器异常退出到下一次检查之间仍须由网关值守。人工先确保入口封闭、暂停定时器、保留原卷、当前镜像和原始状态，只读核实实际写者、版本、提交、时钟及授权。不得清理 WAL、改写 `clean`、倒退数据、重新初始化或自动切回旧程序。需要修复时另审只向前的操作，不能确认安全就保持隔离。现有命令不提供人工强制放行。
- `bind-first-point`、`restore-previous`、`resume-target`、`ack-rollback` 不适用于无备份实例。受审的商店回查、重试、撤版或未晋级排除仍须核对已认领原卷、精确发行和现有审批约束。未知上传回执不得直接重发。
