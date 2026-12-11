# MCP 与 macOS 后台服务

MCP 是 AI Game Studio 的可选适配层，不是核心依赖。核心使用方式是读取 `SKILL.md` 并运行包内 CLI。只有当客户端需要标准工具协议、跨进程任务查询或统一工具列表时，才启动本地 stdio MCP。

stdio 客户端启动 `python3 /完整路径/scripts/mcp_server.py`。每个连接都有独立的协议握手，任务由同一所有者的服务状态目录管理。各客户端共用 `STUDIO_JOB_STATE` 的同一个绝对路径，或沿用默认的 `~/.local/state/ai-game-studio/jobs`。状态目录权限为 0700，父目录须通过所有权与写权限检查。外置盘上的项目和技能可继续留在原处。若状态目录报 `Unsafe state parent`，将隔离验收状态建在用户私有目录。首次做 0 CU 验收无需登记云配方。

## 一次验收

| 调用 | 输入 | 核对 |
|---|---|---|
| capabilities、doctor、balance | 空对象 | 能力范围、CLI 可用性、账户余额、费率和共享预算 |
| plan | task | 模块选择及未分配状态 |
| estimate | operation 为 fixture | 预计与已授权 CU 均为零 |
| job_submit | operation 为 fixture | 保存 job_id，提交立即返回 |
| job_status、job_logs | job_id | 终态及状态时间线 |
| job_result | job_id，可选 metadata_only、artifact 或 offset | metadata_only 查询归档清单，artifact 返回一张已登记的原始 PNG。完整文件按页取件并重算 SHA-256。 |
| job_submit | operation 为 inspect 或 backup，source_job_id 为已完成的 GLB 作业 | 检查网格或制作 ZIP 备份 |
| job_submit | operation 为 restore，source_job_id 为已完成的备份任务 | 对恢复的 GLB 与原件逐字节比对 |
| job_cancel | job_id | 查询后续终态；云端释放结果以算力账本为准 |

CLI 示例，从解压后的技能目录执行。

```sh
python3 scripts/studio.py run fixture
python3 scripts/studio.py call job_status '{"job_id":"替换为返回的任务ID"}'
python3 scripts/studio.py call job_result '{"job_id":"替换为返回的任务ID","metadata_only":true}'
python3 scripts/studio.py call job_result '{"job_id":"替换为返回的任务ID","offset":0}'
```

## Streamable HTTP

在 Mac 后台用以下命令启动本机 LaunchAgent。默认绑定 127.0.0.1，自动选择空闲端口。启动结果中的地址指向 /mcp。Bearer 凭据位于所有者可读的私有配置文件，请由客户端通过私有配置引用。服务状态目录与工作任务目录分别管理。改变环境后应按同一配置重启服务。

```sh
python3 scripts/service.py start
python3 scripts/service.py status
python3 scripts/service.py restart
python3 scripts/service.py stop
```

测试可用 `--state-dir /私有临时目录` 隔离 LaunchAgent 实例。stdio 无需监听端口。ChatGPT 私有接入使用现有 Cloudflare Tunnel 和 OAuth 保护的 Streamable HTTP Server URL。这是可选历史适配，不是 Stable 核心验收范围。[ChatGPT 配置](chatgpt.md) · [Cloudflare 接入](cloudflare.md)

## 权限与迁移

多个受信客户端共用同一工作站任务库和预算。收持久任务 ID 的客户端可以访问相应作业；此部署面向同一所有者授权的客户端。登记云任务需要所有者在主机上固定配方文件、摘要、超时和累计额度。旧版 MCP 的 run、release 和路径参数已移出对外接口；迁移到 job_submit、job_cancel，并用 ID 查询结果。服务发布的 tools/list 为当前实现的参数契约。[安全和限制](service-security.md)

所有者导入自己的 GLB 时，在主机终端执行 `python3 scripts/job_service.py owner-import /path/to/model.glb`。将返回的任务 ID 提供给客户端作为 inspect 或 backup 的 source_job_id。用 `metadata_only: true` 查询成品摘要，无需把文件内容送入模型。取件从 `offset: 0` 开始，按照工具返回的 `next_offset` 请求下一段，返回 `null` 时结束。按顺序拼接解码字节，再按文件大小及 SHA-256 复核。受信任务的登记和并发限制由服务统一执行。

已确认释放且由所有者归档的云作业，可以用 `job_result` 的 `artifact` 传入清单中一个 PNG 文件名，例如 `front.png`。服务读取原图并核对 SHA-256，在 MCP 回执中附上原始图片和尺寸。适用上限为 512 KiB，宽和高各至多 4096 像素。超出上限的图片随完整 ZIP 取回。

### 绑定已有正式账本（本地所有者）

三个客户端的服务进程使用同一用户、同一 STUDIO_JOB_STATE 和同一发行包。首次在服务启动前执行以下命令。STATE 是原 campaign.json 所在目录。owner-bind 只在作业目录写一次路径和目录设备号、inode；每次云作业核对绑定，预算、排他锁、租约和回执都使用原目录。注册配置和授权只在本机写入。

```sh
umask 077
python3 -B scripts/job_service.py owner-bind "$STATE"
```

用 `capabilities` 返回的 `public_campaign_recipes` 查看本版已登记的 MCP 配方，实测等级以能力矩阵为准。所有者在 STUDIO_JOB_STATE/profiles/NAME/ 下建立私有目录（各层 0700），放入以下文件（0600）。

| 文件 | 内容 |
| --- | --- |
| 输入文件 | `t4-triposr` 与 `l4-trellis` 各使用该配方指定的 `input.png`。`t4-godot-vulkan` 使用固定的 `input.zip`。`l4-object-infer` 和 `t4-object-infer` 使用符合校验的 `weight.url`。 |
| profile.json | 无输入配方只含 `recipe`。有输入的配方同时需要 `input_sha256`，核对实际文件字节，权重票据按包含换行的原样计算。 |
| authorization.json | 所有者确认开机后最后发布。含 `profile_sha256`（profile.json 实际字节摘要）、`timeout`（无输入配方为整数 600，有输入配方为整数 1800）和 `batch_cap_cu`（本次批准的正数，上限 5）。`action` 默认为 `run`。上次外部阻塞且重新获准才使用 `retry-blocked`。 |

固定 CPU 配方省略 native_drive。Kokoro 使用包内固定语音任务，客户端不能指定文本、声音或脚本。已启用多账号计量的账本还须在 authorization.json 中写入所有者批准的 account 别名、registration（32 位十六进制注册 ID）和 compute_subject（64 位十六进制身份摘要）。旧单账号账本省略这三个字段。

固定 TRELLIS 或公开 SDXL 的同一账号复验可由所有者在 `authorization.json` 中指定 `action: "retry-blocked"` 及 `retry_attempt`（原作业 32 位十六进制 ID）。MCP 客户端只提交登记名称。执行器在账本锁下复核原结算、账号与重试资格，成功回执须对应同一原作业。此字段沿用现有 CU 额度及单次授权。

用 `shasum -a 256` 计算摘要。每次授权用新文件原子发布，云作业提交后即消费。预算同时受正式账本余量约束。SDXL 保留原 campaign 的 CPU 重建与重试检查。原生 Drive 的旧 profile 和授权格式沿用。第一代 TRELLIS 配方已登记，真实推理仍受 L4 分配和预算约束。[TRELLIS 的固定输入与运行条件](compute.md#第一代-trellis-固定验收)

客户端调用 estimate 或 job_submit 时仅传 operation=cloud 和 profile=NAME；job_status、job_logs、job_result 传返回的 job_id。用 stdio 的 --zero-cu 参数做本机验收时只提交 fixture、inspect、backup 或 restore。外部零预算通道继续拒绝云提交。

所有者核对云端原始文件的 SHA-256 后，可用 `studio.py archive-attempt --state STATE --sha256 SHA ATTEMPT_ID` 分享已释放的 T4 结果。TripoSR 保留原始 ZIP。Blender 将原 PNG 收入 ZIP。各客户端用原作业 ID 读取结果，大文件按页拼接。
