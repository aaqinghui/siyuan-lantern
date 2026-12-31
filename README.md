# 灯台 · 思源个人发布平台

当前候选版本为 `0.6.0`。桌面插件选稿、预览并提交，单实例服务向作者提供管理后台，按授权向访客提供阅读入口。手机端仅作为网页阅读和后台界面测试，不声明手机插件支持。

**作者与许可**　`aaqinghui` 已确认有权授权的自有部分采用 [MIT License](LICENSE)，允许商用。分发软件副本或实质性部分时，请保留版权及许可声明。第三方材料沿用各自的许可，详见[授权范围](review/OWNERSHIP.md)与[组件说明](platform/MATERIALS.md)。

**下载与部署**　正式版本的插件包将在 [GitHub Releases](https://github.com/aaqinghui/siyuan-lantern/releases) 公开下载，并将同一份 `package.zip` 同步到私人思源插件商店。服务镜像保留在私有渠道。[首批源码](https://github.com/aaqinghui/siyuan-lantern/commit/817bf15edf36ca91319ae686ba0a6e0b03cfd037)已在 GitHub 公开。受保护标签 `v0.5.2` 的镜像传输未完成，未生成正式发行。后续候选使用新版本，不移动旧标签。插件版本、服务镜像与商店记录分别核对，不要把源码快照当成安装包。

**存储策略**　默认保留备份和原有三卷安装。全新安装可按[无备份部署说明](ops/ORIGINAL.md)显式选择只用业务卷和独立保护卷。无备份时磁盘损坏无法恢复数据，只接受经双程序只读核实的同格式更新。

## 从哪里开始

- [本机运行和使用](platform/README.md)介绍临时环境、认领、设备配对、预览、撤回与恢复。
- [桌面插件](platform/plugin/README.md)介绍选择、审阅和后台管理。安装对象是 `platform/package.zip`，不要把整个源码目录装进思源。
- [验证记录](platform/ACCEPTANCE.md)列出短测、兼容、原生与模拟的差别。
- [一手依据](review/SOURCES.md)记录核对日期与上游版本。
- [材料清单与权利](platform/MATERIALS.md)解释每类检查的输入、原始通知与适用范围。
- [单人稳定版发布](ops/RELEASE.md)说明仓库保护、独立私库、五件附件和签发检查。
- [发布和恢复](ops/README.md)说明稳定版工作流、容器更新、私人商店回查与失败处理。

## 本地验证

在干净副本中使用 Node.js `26.13.1`、npm `11.20.0`、Go `1.27.4`、CGO 与 C 编译器、Python `3.9+`。浏览器测试需要匹配锁文件的 Chromium 和 WebKit。Linux CI 在一次性运行器安装浏览器依赖。日常检查只需在仓库根运行以下命令。

```sh
python3 -B ops/gate.py review
python3 -B platform/tools/verify-docs.py
bash ops/check.sh
```

`review` 看来源清单，`review-build` 另核本地安装包和服务。两者均不授予公开或分发权。只有已获授权的正式版本才可进入受保护工作流。请勿提交依赖、生成文件、截图、运行记录、工作空间、部署配置、卷、认领或恢复材料。
