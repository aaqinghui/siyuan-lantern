# 材料、来源与授权范围

许可核对日为 2026-12-30，当前目标为 `0.6.1` 候选。自有部分由 `aaqinghui` 确认有权按 [MIT](../LICENSE) 授权，包含商用许可与保留声明义务。公开插件包与私人商店共用同一份 ZIP，服务和镜像仅按自管、私有渠道核对。授权范围与实际执行分开记录。本轮沿用[已授权的交付范围](../review/channels.json)，不公开服务镜像。

## 审查对象

| 对象 | 本地证据 | 结论与下一步 |
| --- | --- | --- |
| 源码、文档、测试及工作流 | [逐件摘要](../review/files.json)、[平台来源表](verification/origins.json) | [自有部分声明](../review/OWNERSHIP.md)按项目方确认的范围登记。第三方材料依其原条款，不代其他贡献人确认 |
| 插件 ZIP | [打包程序](tools/plugin.mjs)、[主机替身短测](tools/smoke-package.mjs)、[清单核对](../ops/contract.py) | `plugin.json` 署名 `aaqinghui`，URL 为 `https://github.com/aaqinghui/siyuan-lantern`。六个普通文件，包内 README 含完整 MIT 文本。当前构建实际编入八个项目内 TS/CSS 模块，运行时唯一外部依赖为宿主提供的 `siyuan`。模块图和外部依赖均复查，未将 SDK 或主题放入包内 |
| 自管服务与管理前端 | [Go 原声明生成](tools/notices.go)、[管理端通知](vite.config.ts) | 项目许可与 Vue 组件各自的 MIT 文本可在管理入口的 `/admin/NOTICE-ui.txt` 查阅。Go、各模块、SQLite 和时区来源独立保留 |
| 两份 Linux 镜像 | [材料记录](verification/runtime.json)、[逐层核对](tools/runtime_image.py) | 每架构 14 个普通文件，保留项目、Go、Web、两份 musl 与 Zig 共六份通知。仅核对私有使用，工作流拒绝公开可见的注册包 |
| 私人商店 | [商店适配器](../ops/market.py) | 经正式发行与服务健康核验后，按精确版本与摘要同步公开 Release 的同一份 ZIP。该渠道不改变公开附件的可见性 |
| 旧离线试用包、全量 Alpine 镜像及原设计材料 | 不在本发布树内 | 未核准外发。本版不构建或上传旧离线包、旧镜像或第三方源码全集，不能把本版的材料核验用于它们 |

## 本次较上版的材料变化

本次调整私库上传和版本标记，未引入第三方材料。`0.5.2` 新增的双卷模式、只读核验和隔离回归均为项目代码与说明。未增加插件依赖、第三方应用资源、系统包、镜像层来源或新分发渠道。服务仍按架构重建并复核链接输入及许可。本次安装包的说明和清单版本已变，须按新摘要核对。分项摘要仅绑定复审输入，不能替代独立评审或真实发布许可。

基线为 `0.5.1` 本机平台源码快照，SHA-256 为 `82be8322a57fa6b66f26c8338733f1a9760bfb2214acb7ab36480f02cf1bf74e`。平台登记表记录旧摘要、新文件与第三方锁定项。发布树单独登记根文件、运维脚本、测试和工作流。未将本机路径、运行记录、真实工作空间、旧提交元数据、联系人目录或部署实参纳入发布树。

原全量 Alpine 运行层的 16 个 APK 涉及 10 个来源。发行标识、基础布局与密钥材料仍缺独立权属证据。包管理器、BusyBox 与扫描程序涉及 [GPL v2 第 3 节](https://www.gnu.org/licenses/old-licenses/gpl-2.0.html#section3) 的完整对应源码、补丁、接口、构建和安装脚本，证书材料要核对 [MPL 第 3 节](https://www.mozilla.org/en-US/MPL/2.0/) 和 MIT，OpenSSL 依 [Apache 第 4 节](https://www.apache.org/licenses/LICENSE-2.0)，zlib 依[原条款](https://www.zlib.net/zlib_license.html)。这些程序、证书、系统工具及其分发责任未被打包清单自动核准。本版镜像只从固定基底取出 `musl 1.2.6-r7` 的单件运行库，使用[上游完整版权文本](verification/NOTICE-musl.txt)，SHA-256 为 `b870108ec5e7790e9f9919064f1b9421d62d5f9b0e6c230c6adf7ea2da62e97b`。已在保留的源码归档复验一份 APKBUILD 的 SHA-256、15 个配方输入的 SHA-512 及内层 COPYRIGHT。逐件摘要与下载出处见[运行材料](verification/runtime.json)。另核对[构建配方](https://github.com/alpinelinux/aports/blob/68e3a21a1aa6cc7d2b493f6dcf2e3489d85bccac/main/musl/APKBUILD)和[上游源码](https://musl.libc.org/releases/musl-1.2.6.tar.gz)及具体加载器适用条款，不将 `musl-utils` 的混合许可套用到整个服务。

- [Go 1.27.4](https://github.com/golang/go/blob/go1.27.4/LICENSE)、`x/crypto`、`x/net`、`x/text` 及按目标实际链接的 `x/sys` 采用 BSD 条款，保留版权、条件、免责声明及附带专利说明。[go-sqlite3 1.14.55](https://github.com/mattn/go-sqlite3/blob/v1.14.55/LICENSE) 与 [Goldmark 1.8.8](https://github.com/yuin/goldmark/blob/v1.8.8/LICENSE) 为 MIT，另保留 [SQLite 核心声明](https://sqlite.org/copyright.html)及 IANA 时区来源。目标架构实际链接项通过 `go list -deps`、`go.sum` 和 `go version -m` 交叉核实。
- [Vue 3.5.48](https://github.com/vuejs/core/blob/v3.5.48/LICENSE) 实际四个 MIT 模块为 `@vue/reactivity`、`@vue/runtime-core`、`@vue/runtime-dom`、`@vue/shared`。逐份保留原许可。构建和测试工具及其可选目标按 [npm 锁](package-lock.json) 和 [Go 锁](go.sum) 核对。发行编译使用 [Zig 0.15.2](https://ziglang.org/download/0.15.2/release-notes.html)，编译器不进入镜像。已按官方摘要核对 macOS ARM64、Linux x86_64 与 Linux AArch64 的三个 Zig 发行归档，三份根 LICENSE 的 SHA-256 均为 `5c537d6853e005298a285d508cff9ac7192cea23576c840d485b2b586a7ff177`。以 [Zig 原声明](verification/NOTICE-zig.txt)随镜像提供，保留可能引入编译器运行支持代码的来源。未据此推断编译器所有文件仅有一种许可，发布前仍需就最终链接结果核准。历史 12 份应用源码材料的[摘要清单](verification/application-sources.json)用于追溯，不代表向他人提供了源码。
- 未确认复用竞品内容。涉及复用时逐件核对版本和授权。[旧标签 MIT](https://github.com/zxbdzh/siyuan-publish/blob/v0.3.2/LICENSE) 不能覆盖[主题的独立许可](https://github.com/zxbdzh/siyuan-publish/blob/v0.3.2/THIRD_PARTY_NOTICES.md)或[后续 MITNC](https://github.com/zxbdzh/siyuan-publish/blob/fb836c16e0f4277be8f65cfad0a4431ae5c1843d/LICENSE)的限制。接受限制不意味着项目已选许可。Petal 包的清单未见明确许可，不复制类型源码。

## 最终链接与两份 musl 署名

[链接核验器](tools/link_audit.py)在两个目标的 Go 外部链接阶段捕获 Zig 实际交给 LLD 的命令，在构建临时目录独立重放并比对原始链接字节。随后将 Go 最终文件与外部链接输出核对。允许的差异限于 Go 自身正常填充的两处非执行元数据，不修改发布二进制或关闭校验。最终 ELF 只依赖 `libc.so`，解释器分别为 `/lib/ld-musl-aarch64.so.1` 和 `/lib/ld-musl-x86_64.so.1`。

- Alpine 运行时加载器的权属文本见 [NOTICE-musl.txt](verification/NOTICE-musl.txt)。Zig 自带的 musl 启动对象 `crt1.o` 参与了最终代码，来自[另一份 musl 树](https://github.com/ziglang/zig/tree/0.15.2/lib/libc/musl)，其署名细节有差异，另附 [NOTICE-musl-zig.txt](verification/NOTICE-musl-zig.txt) 和对应架构启动源码摘要。三份编译器归档中的这份声明都核过。
- 两个目标的实际链接参数含 `libcompiler_rt.a`。链接器的归档成员提取表及映射均未显示从该库抽入成员，保留 [Zig 声明](verification/NOTICE-zig.txt)。不能用本次结果推断后续构建也无新增组件。出现新成员、额外依赖或未明输入时，构建失败，须先补审来源。
- 每份 `artifacts/link-<架构>.json` 记录启动对象、Go 对象、链接用动态库、编译器归档、解释器、最终服务及链接重放摘要，随架构物料清单复核。该记录与镜像中的服务字节绑定，不能用另一次构建的记录代替。

## 可复查的门槛

在仓库根运行 `python3 -B ops/gate.py review` 和构建后的 `python3 -B ops/gate.py review-build`。再分别传 `source`、`plugin`、`service`、`image-arm64`、`image-amd64`、`store`、`distribution`。两个镜像检查各需 `platform/artifacts/lantern-<架构>.tar` 的真实单架构 Docker 导出及相同构建的 `platform/artifacts/link-<架构>.json`。任意缺证据、无授权、文件变更或摘要不符都应停止。旧试用包没有隐式通过路径。

[公开授权说明](../review/OWNERSHIP.md)记录项目方对自有部分的确认，不含私人核准记录、签名或未证实的贡献归属。[分项对应表](../review/rights.json)中的 `contributions_sha256` 绑定这份公开声明，`license_sha256` 绑定根许可，`files_sha256` 绑定逐件清单，`evidence_sha256` 绑定[允许的渠道](../review/channels.json)。这些摘要用于检测材料变化，不能鉴定合同效力或替代授权人签字。项目自身的发布安排不会给已授予的 MIT 权利增加限制。

`source`、`plugin`、`store` 只覆盖核定的源码及插件渠道，`service` 和两项 `image-*` 只面向自管服务和私有镜像。包含公开服务安装件或镜像的综合 `distribution` 不在本次范围，拒绝放行。[私库流程](../ops/RELEASE.md)要求预核独立的私有 OCI 端点、项目标记及匿名拒绝。运维用的外部 Caddy 和 Distribution 不随源码、插件或灯台镜像分发。新增第三方代码、外部贡献、打包输入或分发对象须按变化重新审查。
