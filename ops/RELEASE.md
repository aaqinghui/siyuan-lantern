# 单人仓库的稳定版发布与回退

适用于 `aaqinghui/siyuan-lantern`。2026-12-31 复核。首次启用前先看[当前验收范围](../platform/ACCEPTANCE.md)。只有项目拥有者确认了独立评审结果，才可启用正式流程。

## 交付通道与权限

公开源码仓不持有个人 GitHub 令牌，不向分叉或 PR 授予任何私有包权限。[工作流凭据](https://docs.github.com/en/actions/concepts/security/github_token)代表仓库的 GitHub App 安装，不能假定它代表个人包所有者。GitHub 的[按用户名查包](https://docs.github.com/en/rest/packages/packages#get-a-package-for-a-user)接口只说明公开包。[按已认证用户查包](https://docs.github.com/en/rest/packages/packages#get-a-package-for-the-authenticated-user)要求使用包所有人的用户身份，OAuth 或经典个人令牌需要 `read:packages`。更换路径本身不会改变工作流身份。两者的 `404` 都不能作为创建、覆盖、减弱权限检查的授权。

[GHCR 首次推送](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry)通常默认私有，但既有同名包、可见性和工作流写权限必须另行确认。命令行推送不会自动绑定仓库。通过工作流创建可能自动关联仓库。[GitHub 对私包访问的说明](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)还提示，给公开仓库授权后，分叉可能获得访问权。因此本流程不用 GHCR，不需要升级个人 GitHub 权限。没有已核实的私有通道时停止。禁止将镜像转为公开、改用任意地址或放入公开 Actions 附件。

采用由项目方控制的独立 HTTPS OCI 仓库，固定仓库路径为 `siyuan-lantern-runtime`。域名和鉴权材料只在受保护环境与相应主机配置中提供。先由运维人员独立确认主机、证书、所有者、后端网络、读写范围、存储限额和访问日志策略。自动检查只能验证所配置端点的实际行为及预置标记，无法证明域名权属、检查所有网络旁路或防止管理员日后改变访问策略。

| 环节 | 允许的访问 | 限制 |
| --- | --- | --- |
| PR、主线及预发布检查 | GitHub `contents: read` | 无私库环境、无发布凭据、无自托管执行机 |
| 稳定标签的原生构建和索引任务 | GitHub `contents: read`，`private-package` 环境内单库发布身份 | 只在最后的传输步骤注入私库参数，不能删除、操作其他仓或执行主机命令 |
| 创建草稿 | `release-draft` 内 `contents: write`、`id-token: write`、`attestations: write` | 无私库身份，不公开草稿 |
| 发布后签发 | `production` 内 `contents: read`、`id-token: write`、`attestations: write` | 只核验和签发，不向服务器发送命令 |
| 安装主机 | 公开发行及证明的只读访问，私库单独的拉取身份 | 私库地址来自受保护本地文件。只接受经验证的摘要，不使用发行内容中的地址 |

## 按顺序启用

1. **保留关闭状态。** 先记录原有规则集 ID、启用方式、环境和不可变发行状态。不复制密钥或覆盖已有同名配置。未准备妥当前不设置仓库变量 `LANTERN_REPOSITORY_ID`。此时稳定版工作流的条件不成立，空跑或跳过不能作为通过证据。先把获准修订正常合入 `main`，确认该次推送的两个原生作业均已成功。
2. **保护主线。** [建议配置](github-profile.json)按对象列出规则，整个 JSON 不能直接作为一次 API 请求。使用 GitHub 仓库 Settings 的 Rulesets，或按[规则集 API](https://docs.github.com/en/rest/repos/rules)逐件核实。主线只匹配 `refs/heads/main`，拒绝删除和非快进更新。要求经过 PR、分支与主线同步、讨论已解决，检查来源锁定 GitHub Actions 应用 `15368`。检查名为 `verify (amd64, ubuntu-24.04)` 和 `verify (arm64, ubuntu-24.04-arm)`。先确认已有同名成功检查。单人仓库批准数设为 0，不要求其他人批准最近一次推送或 CODEOWNERS 批准。关键流程仍需独立复核。后续从普通主题分支提 PR，两个检查通过再合并。不要限制所有分支的创建或更新。
3. **分开保护版本标签。** 先对 `refs/tags/v*` 启用独立的禁止更新和删除规则，不设绕过。再启用仅限制创建的规则，只允许实际所有者 `aaqinghui`（用户 ID `152708106`）在这条创建规则上绕过。两条规则不得合并。若界面或 API 无法准确表示该用户，先停止并确认等效限制，不能扩大绕过范围。普通主题分支不受此限制。修复时升版本并创建新标签，保留既有标签。
4. **逐个保护环境。** 预建 `private-package`、`release-draft`、`production`。在每个环境中选自定义部署规则，仅添加类型为 Tag 的 `v*`，不要另加同名 Branch。未显式配置的环境可能被工作流自动创建且没有保护。在三个环境里分别要求拥有者审批。单人模式关闭 Prevent self-review，否则本人触发后无人可批。关闭管理员跳过审批。若选用额外独立审批人，先确保对方能批准并另行复核配置。不要把环境审批误当成 PR 审查。参见[部署保护](https://docs.github.com/en/actions/reference/workflows-and-actions/deployments-and-environments)。
5. **启用不可变发行。** 在仓库安全设置启用[不可变发行](https://docs.github.com/en/code-security/concepts/supply-chain-security/immutable-releases)。保持默认工作流权限只读，允许已固定完整提交的官方 Actions。三个工作流均无需 `packages` 权限。此时仍不要创建版本标签。
6. **准备私库并检查隔离。** 按下一节预置无业务内容的标记和两套独立身份。仅把 `LANTERN_OCI_HOST` 与 `LANTERN_OCI_PASSWORD` 放进 `private-package` 的环境机密。禁止放进仓库级变量、源码、PR、提交说明或聊天。服务端的 `lantern-reader` 只用于拉取，由本地受限 Docker 配置管理。确认分叉没有继承权限。重新核定机器容量。若将镜像仓库放在应用所在的共享机器上，先计入常驻内存、上传峰值、磁盘和保留版本，再按原有准入门槛检查。余量不足时保持服务不变，可单独安排私库主机，不能降低原有安全门槛。
7. **检查后再打开开关。** 在可信、干净的本地候选目录运行 `python3 -I -B ops/release_check.py <已审40位主线提交>`。程序仅发送 GitHub GET 请求，不读取机密值。先查各项，首次配置时开关项预期未通过。确认其他项和人工检查无误，最后由管理员设置仓库变量 `LANTERN_REPOSITORY_ID=1518319622`，再运行一次。仅在全部通过且已复核实际环境保护时继续。此工具按建议配置严格判断，不认识的等效规则、缺失字段或读不到的设置都需先核实。API 未返回管理员绕过开关时须在界面单独确认。工具不验证机密是否已配置、操作人未来能否审批或私库网络是否可达。

## 私库一次性准备

- [Distribution 配置](registry.yaml)默认仅监听 `127.0.0.1:5000`。同一网络命名空间的 [Caddy 示例](registry.Caddyfile.example)才可将 `LANTERN_OCI_UPSTREAM` 设为该回环地址。若网关和仓库分处容器，需要单独的内部网络，仅连接这两个容器，后端不发布宿主端口。调整监听和内部名后要重新验证。不要让应用容器、PR 执行机、其他网站或公共网络绕过网关直达后端。
- 选择与应用不同的独立域名，使用受信 HTTPS 443、私有文件卷与磁盘限额。不要使用共享公共注册表、匿名直链、带凭据的 URL、临时重定向或不安全的 Docker 仓库。禁用缓存、存储跳转和请求正文日志，避免记录鉴权头与上传会话 URL。独立检查 DNS、可见性、备份和清理策略。保留当前及可回退版本，限制未完成上传。机房或共享主机条件不满足时，继续保留发布关闭状态。
- 由获准运维方在受限环境生成两个独立、随机的本地口令。使用 32 至 64 个可见 ASCII 字符，不要把口令写入命令参数。通过交互式 `caddy hash-password` 生成 bcrypt 哈希。Caddy 仅接收 `LANTERN_PUBLISH_HASH` 和 `LANTERN_READ_HASH` 两个哈希，另设 `LANTERN_OCI_HOST` 和内部上游地址。发布身份固定为 `lantern-publisher`，读取身份固定为 `lantern-reader`。只在受限终端验证网关配置，不输出完整适配结果。
- 在独立核准的专用存储、私有网络与权限已确认后，由拥有者在可信终端安全注入发布环境的两项配置。只做一次明确的 `python3 -I -B ops/registry.py initialize-marker <已核私库域名>`，随后独立执行 `python3 -I -B ops/registry.py check`。初始化只写一份无业务层的已知标记，内容绑定项目、数字 ID 和源站。不会因 `404` 自动触发，托管工作流也不得初始化。已有标记缺失或异常时先查权限、网络和存储，不要靠重复初始化消除告警。验证后清除终端环境中的机密。
- 使用专用读取身份独立验证标记可读、写入被拒，外部匿名 GET 和 HEAD 均须被拒。发布端只接受指定 Basic 质询、有效 TLS、与项目一致的标记及块内容，逐个检查目标路径。会话地址必须同源且属于固定仓库。任何匿名可读、跨源、`404`、超时、摘要不符或未知回执均中止，不自动补写。首次预置、归属核实和凭据轮换是单独的管理动作。
- 在安装主机的 [host.json 模板](host.example.json) 填入同一 `registry_host`，只填 DNS 名。私有 Docker 配置位于 `/etc/lantern-update/docker`，仅持有读取身份且不挂载给应用。镜像固定为 `<registry_host>/siyuan-lantern-runtime@sha256:<批准摘要>`。切换仓库地址前先将回退所需的相同摘要迁入目标并离线验证，禁止删除当前和回退镜像。

## 单次发版与回退

1. 确认本地源码门槛、只读预检和独立审查通过。拥有者仅将全新稳定标签 `vX.Y.Z` 指向核准的主线提交，普通推送该标签。以带后缀标签做预发布测试，不能从预发布直接转正。新建和重跑的触发身份都必须是拥有者。不要用仓库默认令牌自动发布并期待它再触发新工作流。
2. [准备任务](../.github/workflows/prepare.yml)核对仓库、受保护引用、主线祖先和版本。逐批核准 `private-package` 的原生任务及索引任务。两种平台分别核对短验前后的导出摘要，并把真实启动的镜像 ID 绑定到导出配置或包含该配置和逐层摘要的清单。传输保持镜像配置和每一层解压后摘要一致。上传后按实际内容回读。索引只含 Linux AMD64 与 ARM64 两项。跨作业只传公开元数据，保留一天。复核结果后再批准 `release-draft`。该作业重建插件并核对三份摘要，重算索引，在草稿里上传固定五件。
3. 五件为 `package.zip`、`release.json`、`sbom-amd64.json`、`sbom-arm64.json`、`SHA256SUMS`。最后一件列出其余四件。另将五件各自的唯一 ID、大小和 SHA-256 连同仓库、发行 ID、标签、提交写入统一收据。按 ID 下载全部五件并对照本地字节。准备工作流签发插件、清单和 `draft-assets.json` 的证明。收据不是第六件公开附件。草稿创建与证明签发分步完成，出现草稿不代表可以立即发布。
4. 在可信的已审版本目录用 `python3 -I -B ops/github_release.py verify-draft <发行数字ID> <已审40位提交>` 再独立核实五件与三项准备证明，记录收据摘要。核对公开说明、安装包和私库镜像可拉取性。仅在均通过后由拥有者在 GitHub 界面发布正式版。发布会锁定标签和附件。此后按环境审批 [晋级任务](../.github/workflows/promote.yml)，执行 `python3 -I -B ops/github_release.py verify-published <同一发行ID> <同一提交>`。要求收据摘要与草稿一致，并通过额外的 `promotion.json` 证明。验证锁定准确工作流、标签和源提交，拒绝自托管签发。GitHub 自动生成的不可变发行证明不能替代上述自定义证明。
5. 正式版发布和晋级验证通过后，由独立受限控制器拉取。先检查私库摘要、资源和恢复点，再切换、复开和检查实际业务，最后才进入私人商店。首次安装、暂停、撤版和回退按[服务运维步骤](README.md)执行。应用短验和注册表短验不能替代真实共享机器上的准入核查。

| 发现问题的阶段 | 安全处置 |
| --- | --- |
| 设置或规则有误 | 先撤掉发布开关并检查、取消未完成的发布任务。撤掉新环境的私库写入身份并轮换。按变更记录恢复原设置，先修新增误配项，保持旧标签不可改删。不要把删除保护或启用全仓写权限当成日常修复 |
| 私库或草稿阶段 | 不公开草稿。先查本次工作流、精确发行 ID、私库摘要和证据。未知回执不得盲重试。无草稿且可确认安全时只重跑失败的原任务。已有草稿不可覆盖或补造证明。无法补全同一经审身份时保留审计记录并另起修复版本 |
| 已发布但晋级失败 | 暂停控制器，核实不可变五件和原准备证明。只有确认原件一致且故障可恢复，才重跑相同晋级任务。禁止移动标签、换件或通过调低校验绕过 |
| 已完成升级或上架 | 暂停后续更新，核对兼容与恢复证据，按受审回退流程处理。若上架结果未知，先回查原版本并保留禁写记录。已安装客户端不自动降级，使用更高修复版继续 |

移除仓库变量只能阻止后续受控任务，无法取消已运行的工作流，也不能撤销已经发布的内容。变更已有环境前应保留原配置的非机密部分和恢复路径。禁止导出旧机密用于回滚。
