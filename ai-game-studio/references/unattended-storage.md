# 无人值守资源恢复

控制端持有允许清单，包含可信 SHA-256、尺寸、来源及预算。分配前验证授权、清单、可用预算与短期票据。实例只接收这次任务的只读对象票据，在自己的临时磁盘下载并校验。内容请求不经 Mac 转发。小清单的旧路径仍可将已校验过的字节随任务传送。

| 资源来源 | 目前的边界 |
|---|---|
| 已授权 Google Drive 连接器 | 控制端按 ID 读取单个已登记对象，取得带到期时间的单 blob 只读票据。连接器认证由原有连接管理。当前票据的权限不包含列目录、写文件或刷新。连接器单文件上限 256 MiB。 |
| 官方发布方 | 对已有 Drive 快照中同一公开权重，按固定发布提交、完整大小和 SHA-256 匹配。实例直接从发布方的限时 CDN 链接读取。只适用于许可允许的公开资产。 |
| Mac 专用 Drive OAuth | 首次授权使用 Desktop client、PKCE 和 offline access，范围为 drive.file。刷新令牌写入专用 Keychain 项，客户端不向 VM 提供 Google bearer。还需自有 Google Cloud 客户端和首次真实同意。仅仅取得 Drive OAuth 不能为任何私有文件自动生成一条可转交的只读 CDN 链接。 |
| 私有多 GB 对象 | 当前连接器的 413 是能力边界。若采用支持签名 GET 的私有对象存储，须经所有者同意选择存储、地区、访问和费用，并单独验证从 Drive 云端导入。没有创建 bucket、外部代理或收费服务。 |
| 原生 DriveFS | 只作显式备用。授权故障应报告失败，默认调度不可回退到人工实例挂载。 |

局部文件以 .part 保存。重新打开缓存时，Range 与 Content-Range 必须一致；服务忽略 Range 时从头开始。最终文件计数、摘要均正确后原子提交，URL 过期时保留已下载数据。VM 被释放后临时盘消失；新 VM 冷恢复与同一磁盘上的断点续传分别验收。票据不写入分发包或普通日志。

[Google OAuth 离线访问](https://developers.google.com/identity/protocols/oauth2/web-server#offline) · [Drive 作用域](https://developers.google.com/workspace/drive/api/guides/api-specific-auth) · [Drive 下载及 Range](https://developers.google.com/workspace/drive/api/guides/manage-downloads)

## 资源库切换

已登记且可以从控制端访问的两个 POSIX 内容库可以直接复制单个已校验的快照。目标库需提前以 `--local-root` 和 `--access read-write` 登记，并位于支持同目录硬链接发布的文件系统。命令省略 `--source` 或 `--target` 时，读取当前默认输入或输出库。

```sh
python3 scripts/studio.py profiles --state-dir "$SETTINGS" copy-snapshot \
  --snapshot "$SHA256" --source old-library --target new-library --activate
```

目标库复用已有的同摘要文件，逐个校验后才发布新清单。中断后重跑同一命令，已写入并通过校验的内容可继续复用。已有目标文件损坏时，命令会停止并指出校验失败。使用 `--activate` 时，验证成功才切换默认输入，随后可用 `profiles restore-file` 从新库恢复单个成员。迁移保留原库，并沿用现有默认算力账号和累计预算。

复制和恢复期间仍可查询或切换账号及资源库。已开始的传输沿用启动时选定的资源。并发复制到同一目标库时依次校验和写入。复制期间若默认输入、作为目标的默认输出或相关登记发生变化，自动切换会报出冲突并保留已验证文件。确认当前选择后可用原快照及指定库重跑，复用已有内容。

快照命令适用于已经可以访问的 POSIX 内容库。Google Drive 网页中的两个账号仍需各自有效权限和获准的复制或读取方式；切换本地登记无需新增 Google OAuth。云端读取新库中的私有对象前，需依照下节核对实际票据或挂载访问。

## 同一资源的两台 CPU 验收

在所有者控制端以 0700 目录暂存票据。支持 Google Drive 连接器的 Agent 取回已登记工具 manifest 的私有文件引用，经本机安全管道把单对象 URL 送给 `studio.py stage-object private-tools --output <file>`。不要把 URL 放入命令行、会话文本或项目 JSON；完成后删除暂存文件。每台新实例可重新签发，无需用户操作。只有普通 CLI 且缺少这个连接器时，须先配置相应授权，不能假设所有 AI 客户端都有相同连接器权限。

```sh
python3 scripts/studio.py stage-object public-sdxl --output "$PRIVATE_DIR/weight.url"
python3 scripts/studio.py campaign --state "$STATE" run --recipe cpu-object-restore \
  --batch-cap-cu 0.40 --tools-url-file "$PRIVATE_DIR/manifest.url" \
  --weight-url-file "$PRIVATE_DIR/weight.url"
```

`stage-object` 在分配前读 16 字节核验 Range，并将票据以 0600 原子写入。每次上传的是临时 ticket 文件，云端读入即删除。完整 SHA-256 由云端实际下载后验证。复验脚本核对两个不同 boot 摘要。[连续实例核对](cpu-rebuild.md)

[公开权重的固定发布版本](https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0/tree/462165984030d82259a11f4367a4eed129e94a7b) · [启用 Drive API](https://console.cloud.google.com/apis/library/drive.googleapis.com) · [配置 Desktop OAuth 客户端](https://console.cloud.google.com/auth/clients)

## 公开 SDXL 的直接调用

仅需已登录的 Colab CLI、原预算账本和官方发布方。先运行上面的 stage-object public-sdxl 命令取得限时票据，再运行以下命令。STATE 指向既有预算目录，CAP 取本次已批准的单次上限。只输入官方权重时直接检查发布票据和原账本。只有同时指定私有工具票据时，才检查已有的双 CPU 私有恢复回执。

```sh
python3 scripts/studio.py campaign --state "$STATE" run --recipe l4-object-infer \
  --batch-cap-cu "$CAP" --weight-url-file "$PRIVATE_DIR/weight.url"
```

这条路径仅使用官方权重。首次阶段成功只代表取得 16 字节预检和签名读取地址。真实 GPU 通过需要最终 ZIP 中的图像、摘要和 CUDA 指标。上一轮分配为外部阻塞时，只有明确选择重试且运行条件发生变化，才使用 retry-blocked；遇到持续 503 时退出并核对实例释放。

若 L4 分配失败，可在原账本内显式选择 t4-object-infer，以同一 SDXL 工序申请一次 T4。真实回执须匹配所申请的 GPU，并提供推理显存、时间与图像。

公开权重的同一配方成功且确认释放后，可以在新任务获得明确开机批准和单次预算后重新运行。此前未结算、失败和供应商容量阻塞继续使用原恢复、诊断或定向重试入口。配方使用固定最小推理夹具。

原账本若记录了已释放的旧版 T4 SDXL 作业，且失败回执只记录了笼统的 `sdxl_inference`，所有者可在 `run --recipe t4-object-infer` 上附 `--diagnose-sdxl-attempt <原任务ID>` 和 `--batch-cap-cu <本次额度>`。执行器核对同一账号、已确认释放的租约和原回执，并允许一次运行新版诊断的机会。仍沿用现有累计账本。
