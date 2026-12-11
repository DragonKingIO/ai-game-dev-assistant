# AI Game Studio

**AI Game Studio 1.0.0 Stable** 是一套由 `SKILL.md` 和 CLI 驱动的通用技能。支持终端调用的 AI 可复用本机已授权的算力、资源库及任务记录。 [中文快速入门](references/quickstart.zh-CN.md) · [正式版验收](references/release-v1.zh-CN.md)

让具备终端的 AI 使用同一份可迁移游戏生产工具。技能保存操作说明，任务服务保存任务状态与预算。私有 Drive、模型、工程、客户端账号和隧道凭据由工作站所有者管理。

## 当前发布状态

Stable 核心范围包括 SKILL.md、CLI、资源配置、统一账本、算力租约、公开模型、私有资源恢复、游戏引擎入口和跨客户端安装。网页 MCP、Cloudflare Tunnel 和 ChatGPT 连接属于可选适配层。运行 `python3 scripts/studio.py doctor` 核对环境，运行 `python3 scripts/studio.py capabilities` 查询模块。 [统一能力矩阵](references/acceptance-matrix.zh-CN.md)

固定环境下已实测第一代 TRELLIS 的 L4 推理与回传、UE 5.8.4 冷恢复、全新 T4 的开发缓存与构建，以及跨所有者的私有 Drive 小文件迁移。TRELLIS.2 与 Blender 原生 Drive 挂载后的 GPU 冷恢复待验。 [证据口径](references/acceptance-matrix.zh-CN.md)

持续开发可以先确认预算和最长时段，再启动留机。离席或切换窗口时会话由独立后台进程管理，回来可用原会话 ID 继续。空闲照常计量，达到已批准的预算或时段时收尾。Colab CPU 已实测闲置 30 分钟后用原会话 ID 续用。[开机确认、查询与关机](references/compute.md#启动确认与工作会话)

在另一个已安装技能的开发窗口，可以直接发这句话，再附当前任务或已有任务 ID。

> 用 AI Game Studio 看看这一步有没有能复用的能力。有就按技能里的入口继续。已经有任务 ID 就先查状态并取回已有结果。涉及新的云作业时先核对授权预算。

从 [按任务查能力](SKILL.md#判断当前任务是否需要这个技能) 进入。新会话只需知道当前输入和目标产物，或已有的任务 ID。客户端无需安装私有插件即可读取这份 Skill 并执行 CLI。

需要游戏短音效或原型配乐时，用 `python3 scripts/studio.py game-audio --preset pickup --output pickup.wav`。本机 Python 标准库即可运行，消耗 0 CU。可按 `sound-effects` 或 `music` 查询预设。现有结果不合适时，可根据用户选择走已登录的 Flow Music 浏览器流程。[游戏音频指南](references/game-audio.md)

固定四倍超分已通过 Mac arm64 CPU 验收。使用已有的 PyTorch、NumPy、Pillow 和官方 general-x4v3 权重可在后台运行。详情见 [超分运行条件](references/capabilities.md#有入口的工序)。

```sh
python3 scripts/studio.py upscale --input input.png --weights realesr-general-x4v3.pth --output x4.png
```

本机已安装 Blender 并提供到 PATH 时，可将可信 GLB 在后台转换并重新导入。命令将模型、分离纹理及带摘要的几何回执写入新 ZIP。例如：

```sh
python3 scripts/studio.py exchange-file model.glb exchanged.zip --format gltf
```

输出格式支持 glb、fbx、gltf。此命令在所有者终端运行，不要求云端授权。云端 GPU 渲染另有独立回执。升级前保留旧技能目录，解压新包到旁边；在同一安装项目调用 install.py upgrade 指向新源码。回滚时用同一命令指回旧目录，保留原有任务与预算数据。

### 算力账号与资源目录

所有者可以分别登记算力账号、资源所属账号及资源相对目录。请在内部系统盘创建仅自己可访问的设置目录。下面的命令只写入本地偏好，适用于首次配置：

```sh
settings="$HOME/.local/state/ai-game-studio/settings"
mkdir -p -m 700 "$settings"
studio_profiles() { python3 scripts/studio.py profiles --state-dir "$settings" "$@"; }
studio_profiles add account main --route official
studio_profiles add account library
studio_profiles add resource engines --account library --directory Engines
studio_profiles select --compute main --input engines
studio_profiles list
```

`official` 对应本机 Colab CLI 现有凭据槽。其他新账号默认分配单独的凭据槽。登记别名后仍需验证实际 Google 身份。更换资源库时先登记新的目录，再用 `select --input` 选择它。需要写回时，单独登记具有合法写权限的目录，并选择 `--output`。本地目录登记本身不会授予 Drive 权限，也不会复制文件。

所有者用 `account-list` 一次核对各别名的授权状态、余额和活动数量。当前登记账号已通过统一账本完成结算和释放验收。新增算力账号的首次授权，以及该账号的真实申请、结算与释放仍待验。既有任务按创建时的身份回收。[账号登记、切换与预算说明](references/account-budget.md#新增账号更换默认算力或资源库)

### 云端 Godot CPU 验收

云端 Linux 编辑器可通过最小夹具验证网格导入、场景编辑与保存、PCK 导出及独立进程加载。所有者可运行以下命令；cap 计入既有正式总预算。计费账号和状态目录使用工作站已有配置。

```sh
python3 scripts/studio.py campaign --state "$HOME/.local/state/ai-game-studio/campaign" run --account current --recipe cpu-godot --batch-cap-cu 0.20
```

已完成的作业可以按 attempt ID 归档到共享后台，随后各 MCP 客户端使用同一 ID 调用 `job_status` 和 `job_result`。归档时传入云端交付 ZIP 的 SHA-256。ZIP 内有场景、PCK 及六个阶段的运行日志。该检查使用 headless CPU，尚未验收的图形输出请查看能力矩阵。

`cpu-godot-native` 额外恢复 Godot 4.7.2 官方导出模板，导出 Linux x86_64 可执行文件与配套 PCK，并从独立工作目录运行。首次通常只从官方整包分段取 Linux x86_64 成员，压缩传输约 28.3 MB，解压后校验发布成员的固定 SHA-256。同实例可复用已验证的成员或既有完整模板包。遇到明确忽略 Range 的源站时回退到原有 1.28 GB 官包校验路径。下载来源、校验与导出耗时保存在回执。解压后将两个 `standalone/fixture.*` 文件保存在同一目录，通过 `./fixture.x86_64 --headless -- standalone` 验证导出包。重分发时附上 [Godot MIT 许可](https://github.com/godotengine/godot/blob/4.7.2-stable/LICENSE.txt) 和 [第三方声明](https://github.com/godotengine/godot/blob/4.7.2-stable/COPYRIGHT.txt)。

### 云端 Godot Vulkan 验收

固定配方 `t4-godot-vulkan` 复用所有者的已校验场景归档，使用私有 Xvfb 和匹配驱动版本的 NVIDIA GLX Vulkan ICD。preview.46 从全新 Colab T4 运行 Godot 4.7.2，确认 Vulkan 1.4.312 Mobile 渲染及两张旋转前后的 800×600 PNG。任意工程的 Vulkan 运行和其他驱动版本仍需单独验证。普通工程沿用对应编辑或构建入口。[Godot CLI](https://docs.godotengine.org/en/stable/tutorials/editor/command_line_tutorial.html)

采样器在渲染阶段每 200 ms 读取同一块 T4 的显存占用和 GPU 利用率。成功的回执记录采样数、整卡采样峰值，并保留 `gpu-samples.csv` 供重算。采样缺失时回执单独标记原因。采样峰值的时间分辨率为 200 ms，显存占用统计范围是整块 GPU。[NVIDIA GPU 遥测](https://docs.nvidia.com/deploy/nvidia-smi/index.html#selective-query-options)

```sh
python3 scripts/studio.py campaign --state "$STATE" run --account "$ACCOUNT" \
  --recipe t4-godot-vulkan --godot-vulkan-input "$FIXTURE_ZIP" --batch-cap-cu "$AUTHORIZED_CU"
```

在用户确认账号、CU 上限及做完释放后，由所有者 CLI 提交或为 stdio MCP 创建一次性授权。MCP 配置包含 `recipe` 和 `input_sha256`，其私有输入命名为 `input.zip`。归档已结算的作业后，已授权客户端可用同一任务 ID 取回结果。

### 生成可迁到云端的最小 Blender 夹具

```sh
python3 scripts/studio.py blender-fixture qa.zip
```

归档含两级 GLB、烘焙基色、带相机与灯光的 QA.blend 和逐文件摘要。后台 Blender 导出后会重新导入两个网格并检查 UV、三角面和纹理内容。此步骤使用 CPU；CUDA 和 OptiX 帧使用独立云端任务验收。

### 微信小游戏本地构建

```sh
python3 scripts/studio.py wechat-build --sdk /path/to/miniprogram-ci --input game.zip --output-dir build-result
```

所有者预先安装官方 SDK。输入 ZIP 需包含 project.config.json 和相应小游戏入口；返回编译 ZIP、逐文件摘要和 SDK 回执。构建在禁网环境执行，平台预览、签名与发布各自验收。

## 在 ChatGPT 新聊天中取回一个模型

1. 进入已安装此技能的工作区，在 **Plugins → Skills → Installed** 确认有 `ai-game-studio`。新建聊天，在输入框键入 `@`，选择负责人提供的私有 MCP 插件，并在消息中点名使用该技能。[ChatGPT 技能](https://help.openai.com/en/articles/20001066-skills-in-chatgpt) · [使用私有插件](https://developers.openai.com/api/docs/guides/custom-mcp-server)
2. 首次使用若提示连接，按提示用获准账号登录。随后可直接发送下面这句话。

> 使用 ai-game-studio 技能和我选中的私有插件。先估算 fixture，确认 0 CU 后只提交一次。告诉我任务 ID，查到成功后取回文件，生成可点击下载的 asset.glb 附件，并列出字节数和 SHA-256。

3. 展开工具调用可看提交回执和任务状态。点击回复中的 `asset.glb` 附件或下载链接，确认能保存文件。若只看到任务 ID、Base64 或路径，可追问“请用刚才的任务 ID 取回原文件并附在聊天里”。若提示授权过期，重连同一插件，再用原 ID 继续。

目标工作区的端到端验收仍在进行。[取回文件与 OAuth 重连](references/cloudflare.md#取回文件与-oauth-重连)

## 安装到本地 AI 客户端

解压 skill.zip，将 ai-game-studio 源目录保留在稳定位置。每个客户端的安装只是链接，升级时指向新版本，卸载时仅移除本安装器管理的入口。以下命令在解压后的目录运行。

```sh
python3 install.py install --client codex --project /path/to/game
python3 install.py install --client antigravity --project /path/to/game
python3 install.py template --client codex
python3 install.py upgrade --client codex --project /path/to/game --source /path/to/new/ai-game-studio
python3 install.py uninstall --client codex --project /path/to/game
```

需要全局安装时使用 `--home "$HOME"`。客户端首先读取同一份 `SKILL.md` 和 CLI。只有客户端需要标准工具协议时，才配置可选的 `scripts/mcp_server.py`。[各客户端安装](references/clients.md) · [ChatGPT 工作空间](references/chatgpt.md) · [Cloudflare Tunnel 与 OAuth](references/cloudflare.md)

## 使用

```sh
python3 scripts/studio.py --version
python3 scripts/studio.py tools
python3 scripts/studio.py plan asset-check
```

工具列表列出可用操作及 JSON 参数。通过 MCP 或 `python3 scripts/studio.py call NAME 'JSON参数'` 提交作业，保存返回的任务 ID，再用同一服务查询状态、日志与产物。所有者可用本地 CLI 的 analyze-file、backup-file、restore-file 处理指定 GLB。对外任务工具只接受登记的资源和任务标识。

普通资产检查消耗 0 CU。分配实例需要所有者在服务端预先授权的任务和累计账本，服务端检查余额和释放余量。实时账户余额与可用于某个任务的额度分别报告。[任务及后台服务手册](references/mcp.md) · [云端额度与恢复](references/compute.md) · [资产能力矩阵](references/capabilities.md) · [安全审计](references/service-security.md)

### H5 本地构建与无头测试

对所有者信任、已安装锁定依赖的工程，运行 `python3 scripts/studio.py h5-check --project <工程副本> --evidence <新日志目录>`。命令在副本内运行该工程已有的 npm build 和 test 脚本。工程决定测试内容与浏览器设置，《折光群岛》的 QA 使用独立无头 Chrome。返回任务计时、退出状态和构建文件 SHA-256，视觉和平台结论须读取游戏自己的截图及输入回执。此入口仅供所有者本地终端使用。

固定 `cpu-h5` 配方用 SwiftShader 验证 Three.js、Babylon.js 和 Phaser 的点击与截图。固定 `t4-h5` 配方已在全新 Colab T4 上通过三种引擎的 WebGL 硬件验收。配方运行固定夹具，逐个校验画布的 ANGLE Vulkan 渲染器、有效几何体和点击前后的帧变化。执行需要已验证的 Colab 账号和单次 CU 授权。样本范围见 [能力矩阵](references/capabilities.md)。驱动和 Chrome 的实施参考见 [Google Colab Chrome 指南](https://developer.chrome.com/docs/web-platform/webgpu/colab-headless)。

```sh
python3 scripts/studio.py campaign --state "$STATE" run --account "$ACCOUNT" --recipe t4-h5 --batch-cap-cu "$AUTHORIZED_CU"
```

通过 stdio MCP 提交时，用只含 `{"recipe":"t4-h5"}` 的所有者配置，限定 600 秒并绑定算力账号。环境与授权规则沿用 [算力配方授权](references/account-budget.md#godot-任务的授权与结果)。结果 ZIP 包含三份 PNG 和 `report.json`，记录阶段耗时及 NVML 每 500 ms 采样得到的整卡显存、利用率峰值。

## 账本、平台构建与结果归档

在技能根目录运行以下命令。STATE 指向已有正式预算目录，EXT 指向已安装的 TapTap 转换扩展。归档仅接受已成功结算且有可核验交付物的记录，生成的任务 ID 可供同一服务的授权客户端读取。

```sh
python3 scripts/studio.py campaign --state "$STATE" status
python3 scripts/studio.py taptap-convert --input trusted-wechat.zip --output tap-game.zip --extension "$EXT" --product-version 0.2.1
python3 scripts/studio.py archive-attempt --state "$STATE" --sha256 "$EXPECTED_SHA256" "$ATTEMPT_ID"
```

生产验收顺序和证据范围见 [能力矩阵](references/capabilities.md)。网页授权独立验收，出现持续 503 时保存收据并结束本次分配。

## 无人值守恢复候选

本分发包继承冻结版 preview.7，详情见 [对象恢复、首次授权及限制](references/unattended-storage.md)。对象恢复依赖所有者控制端可签发的登记票据和原有预算。普通 MCP 客户端不能执行任意 shell 或上传临时凭据。两个新 CPU 的验收只证明已测资源和入口，未验证私有多 GB 引擎及任意客户端的 OAuth 初次接入。

### 从已选本地资源库恢复文件

算力账号与输入库可以独立选择。以下命令使用已登记的存储账号别名、已有 v1 快照及所有者提供的可信清单摘要。先将读取同一注册表的客户端升级到支持本地资源绑定的同一版本，再登记带本地目录的资源。

```sh
python3 scripts/studio.py profiles --state-dir "$REGISTRY" add resource engine-cache --account "$STORAGE_ACCOUNT" --local-root "$CACHE_PARENT" --directory "$VAULT_RELATIVE"
python3 scripts/studio.py profiles --state-dir "$REGISTRY" select --input engine-cache
python3 scripts/studio.py profiles --state-dir "$REGISTRY" restore-file --snapshot "$MANIFEST_SHA256" --member "$MEMBER" --output "$NEW_FILE"
```

恢复时校验库目录身份、清单、文件长度和内容摘要。输出写到已存在的目录，以新文件发布。移动或复制资源库之后，用新别名登记新目录并切换输入库。该入口已验证普通本地目录；云端私有 Drive 访问需另外验收。

### 用已登记的私有 Drive 场景做恢复验收

资源库、算力账号和当前任务分别绑定。所有者从已授权的 Drive 连接器核对文件 ID、字节数和 SHA-256，在私有设置目录登记不可覆盖的对象版本。示例使用已有资源库 `game-lab`。

```sh
python3 scripts/studio.py profiles --state-dir "$REGISTRY" pin-object game-lab scene-v2 --drive-id "$FILE_ID" --sha256 "$SHA256" --size "$BYTES"
python3 scripts/studio.py profiles --state-dir "$REGISTRY" select --input game-lab
python3 scripts/studio.py profiles --state-dir "$REGISTRY" selected-pin scene-v2
```

连接器在所有者端返回该对象的限时只读下载地址，将仅含 `drive_id` 和 `url` 的 JSON 经私有标准输入传给以下命令。将票据放在系统盘所有者私有临时目录，任务结束后移除。首次预检会发出 16 字节的 Range 请求，核对文件大小和票据期限；云实例随后校验完整 SHA-256。CLI 凭据与可刷新令牌保留在所有者端。

```sh
python3 scripts/studio.py stage-object registered-blender-scene --resource-registry "$REGISTRY" --scene-pin scene-v2 --output "$TICKET"
python3 scripts/studio.py campaign --state "$CAMPAIGN" run --account "$COMPUTE_ACCOUNT" --recipe cpu-blender-restore --resource-registry "$REGISTRY" --scene-pin scene-v2 --scene-ticket "$TICKET" --batch-cap-cu "$AUTHORIZED_CAP"
```

此验收配方支持小于 8 MiB 的可信输入以及合计不超过 8 MiB 的未压缩回执内容。Blender 关闭自动执行，在新输出副本上记录源摘要，另起进程打开副本并核对。原 Drive 对象保持原版本。运行中更换默认输入库不会改变已预留任务的文件。支持票据续期的租约可以用原对象的新票据恢复；执行器核对原文件摘要和大小，以及 worker、实例身份和原预算。已启动的 worker 只轮询结果。升级前创建的租约沿用原票据字节。

### 验证私有 UE5 工程存档

固定配方 `cpu-ue-project` 用现有私有只读对象票据恢复已登记的工程存档，验证工程描述文件、地图、关键资源和 DDC 文件，并从同一实例的快照再次恢复。所有者在已有正式账本中运行。该配方要求从已授权连接器取得匹配登记存档的限时票据，并保持票据文件权限为 0600。

```sh
python3 scripts/studio.py campaign --state "$CAMPAIGN" run --account "$COMPUTE_ACCOUNT" --recipe cpu-ue-project --scene-ticket "$TICKET" --batch-cap-cu "$AUTHORIZED_CAP"
```

本配方验收工程恢复。在新实例启动编辑器或进行 GPU 渲染，需要单独提供兼容、已授权的预编译引擎。读取大文件的授权和传输能力以实际来源为准。

**Adaptive large-file transfer and Blender:** see [the standard workspace CLI](references/adaptive-workspace.md). `studio.py campaign … workspace-stage` and `workspace-blender` work inside an already owned, explicitly budgeted lease. No external acceptance script is required.
