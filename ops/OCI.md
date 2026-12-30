# 用现有 Caddy 按需唤醒私库

适用于 Linux、systemd 255、独立的 Distribution v3 本地存储。下列文件是待核准的部署模板。先完成[身份和发版保护](RELEASE.md)，关闭发布开关，在独立测试环境演练。不要将发行附件中的文件自动安装成系统服务。

## 请求与数据

1. 现有 Caddy 保持 HTTPS 入口，在单独域名上按[网关规则](registry.Caddyfile.example)认证并限制请求。常规路由只读检查标记。匿名请求、无关路径、删除操作和初始化后的标记改写会在网关被拒绝，通常无需唤醒私库。
2. 经认证的请求到达 [lantern-oci.socket](lantern-oci.socket)。它在宿主监听 `/run/lantern-oci-gateway/registry.sock`，不公开 TCP 端口。只有专用组和受信任的主机管理员能直达套接字。套接字自身不校验 HTTP 身份，组成员可以绕过网关，务必限制成员。
3. systemd 启动[私库服务](lantern-oci-store.service)。[就绪探针](registry_ready.py)在服务自己的网络命名空间用回环请求确认 Distribution API 后，[转发服务](lantern-oci.service)才以 `JoinsNamespaceOf` 加入同一私有命名空间。后端的 `127.0.0.1:5000` 只在该命名空间内有效。Caddy 不需要访问后端网络。
4. 网关关闭后端连接复用，避免空闲连接保活。最后一条连接关闭 30 秒后，`systemd-socket-proxyd` 退出。后端因 `StopWhenUnneeded=yes` 一并停止。此时监听套接字仍在，后续访问将重新唤醒。进程退出不等于所有页缓存立即释放。

## 一次性布置

- 由获准运维方核对已下载的 Distribution 程序及官方摘要，使用独立受保护的 `/opt/lantern-oci/`。放置可执行的 `registry`、[registry.yaml](registry.yaml) 和 `registry_ready.py`，由 root 持有，服务用户可读、不可改。安装 systemd 三份模板前先核本机程序路径及 `systemd-socket-proxyd --help` 对空闲退出的支持。不得给私库进程 Docker 套接字、工作空间或应用卷。
- 使用 `StateDirectory=lantern-oci` 保留 `/var/lib/lantern-oci`。启用动态用户时，systemd 可能在 `/var/lib/private` 下管理实际目录。先核实持久存储、实际挂载、归属、磁盘限额和独立备份，避免将临时目录、内存盘或容器临时层当作数据卷。已有仓库切换前应停写、做完整快照，并在副本验证标记、当前和回退摘要。禁止覆盖原目录或删除卷。
- 创建独立系统组 `lantern-oci-client`，只授权网关。Caddy 若运行在容器内，给实际进程补充对应数字组 ID，按相同路径只读挂入整个 `/run/lantern-oci-gateway` 目录。不要单独挂载套接字文件，重新创建后其 inode 会变化。不要挂入整个 `/run`。确认组映射、访问控制和容器启动顺序，保证套接字目录先于容器绑定存在。容器的组或挂载改变时需单独规划可回退的重建窗口。不要为此重启所有站点。
- 三个单元放入主机受保护的 systemd 系统单元目录。核对后先运行以下验证。获准启用时只启用套接字，不直接启用后端或代理。不要更改其他单元的监听或依赖关系。

```sh
systemd-analyze verify lantern-oci.socket lantern-oci.service lantern-oci-store.service
systemctl daemon-reload
systemctl enable --now lantern-oci.socket
systemctl show -p ActiveState -p SubState -p MainPID lantern-oci.socket lantern-oci.service lantern-oci-store.service
```

## 初始化窗口和封口

1. 核定域名、TLS、私有存储、专用发布与拉取身份。未经授权不得启动初始化。若已有标记，应核验原件并跳过初始化，不能把 `404` 当作可新建的证据。
2. 仅在首次布置的新仓中，把[临时初始化处理器](registry-init.caddy)放到网关模板的指定注释处。保持现有站点配置，校验完整配置后平滑重载。临时规则只额外放行发布身份向标记的精确路径执行 PUT。由获准操作员执行[一次性初始化](RELEASE.md)并核实已登记的内容。
3. 无论初始化成功还是失败，立即移除临时处理器，验证并平滑重载。确认最终生效配置没有标记写路由，在独立测试端验证标记写入被网关拒绝、标记仍可读、拉取身份不能写、匿名请求不会启动后端。禁止为消除校验失败重新开放日常标记写入。未封口前不得打开发布开关。
4. 等待超过 30 秒且没有客户端连接，应只剩套接字监听。用受限的读取身份按已验证摘要分别拉取，确认新进程确实从同一持久卷读取。核对拉取前后的[内存准入](README.md)，并确认空闲后再次退出。若持久卷或认证不可验证，停止后续操作，不得回退到公开镜像。

## 失败及撤销

先暂停新发布和自动更新，确认没有正在传输的请求。保留旧镜像、业务卷及私库持久目录。回退网关时先撤掉临时规则并验证其他站点，再停用此次新增的套接字及代理、后端，按原始配置恢复之前已核准的私库访问方式。套接字应先于代理停止以免新请求将其唤醒。切勿用清空存储或放宽网关权限恢复服务。上传回执未知时先查实际摘要，不能因冷启动或会话中断盲重发。
