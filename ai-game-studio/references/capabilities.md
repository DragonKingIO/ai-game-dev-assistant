# 预览版模块与运行条件

`catalog.json` 的 `id` 是 CLI/MCP 规划键。每行的 `status` 描述本预览版，`evidence_status` 描述证据来源。实测通过表示该入口的列明范围已验收；部分通过表示有可核实的工序或产物、仍有限制；实验性表示集成仍依赖额外的会话或环境；尚未验证表示只有候选方案。脚本为空的历史或候选行只供规划。云端入口全部需要输入，`hardware` 是调度目标。金额、耗时与画质均应按实际作业记录。

## 从干净 VM 执行

- **Blender** 使用 Linux x86_64、可工作的 NVIDIA 驱动、系统共享库、tar/xz 和实例磁盘。直接传打包资源的 `.blend`。远端优先复用已校验的本机 Blender 4.3.2 安装，无缓存时从官方发行目录获取。所有者可为 T4 配方显式选择从原 Drive 工具库读取同一官方包，联合 GPU 实测待验。默认 CUDA，可在活动 scene 的自定义属性 `studio_cycles_backend` 中指定 `OPTIX`，或用 `--cycles-backend OPTIX`。未找到匹配卡和后端的设备会报错。离线环境也可通过已核验的运行包设置 `STUDIO_BLENDER`。[GPU 渲染与缓存](compute.md#独立-t4-blender-帧渲染) · [官方校验清单](https://download.blender.org/release/Blender4.3/blender-4.3.2.sha256)
- **带 Drive 的模型或引擎工具链** 由工作站所有者准备已校验的 runtime.json，使用本机准备入口 modules/prepare_job.py 或登记组合验收配方。运行包必须包含模块下表所需的、与 Linux 架构及 Python/CUDA ABI 匹配的依赖。统一执行器在本次 VM 挂载、校验并解包，模型路径和解释器由该进程传给模块。单独发起一次 restore 作业后那台 VM 的临时目录不能供下次 run 使用。[运行包格式](runtime.md)
- **无 Drive 的模型或构建任务** 可在本地把同一份 Linux 运行包、已获许可的权重和任务输入一起封装。profile 的 archive 在此模式下相对 profile 所在目录。下面第一行只准备文件，不申请算力。第二行是获准执行后使用的预算执行器示例；硬件按准备回执填写。上传文件和作业脚本均由执行器核对摘要。远端脚本再验证运行包的固定摘要并在本 VM 解包，随后加载权重运行。需预留上传时间、本地打包空间，以及 VM 上外层 ZIP、内层 ZIP 和解包文件的空间。真实大型模型跨网传输和 ABI 仍待云验。

```sh
python3 modules/prepare_job.py sdxl --runtime runtime.json --input prompt.json --output-dir prepared
python3 scripts/compute.py run --script prepared/job.py --hardware L4 --input prepared/input.zip --output frame.png --budget-cu "$APPROVED_CU" --timeout "$APPROVED_SECONDS"
```

- **Drive 快照** 的两个模块会请求同一会话挂载。需要所有者授权及对应目录权限。默认 vault 为 MyDrive 下的 AI-Game-Cache；同步将每个文件作为 SHA-256 blob 发布，回执含 snapshot、files、new_blob_bytes。恢复接收回执或形如 `{"snapshot":"64位小写摘要","vault":"项目/model-cache"}` 的 JSON；vault 可指向已有 format 1 的历史模型或工具缓存。恢复产物为包含普通文件的 ZIP；空目录、权限及符号链接不在快照契约内。直接运行脚本时可用 VM 进程环境 `STUDIO_DRIVE_VAULT` 指向既有目录。默认挂载缺失会报错。
- **UE** 的 restore、render、compile、package 默认请求 Drive，用授权引擎 ZIP 与项目输入在同一 VM 恢复；mcp 要求已有同 VM 编辑器及插件，独立的全新 VM 无法直接满足。选中模块后，输入 job.json 的 action 必须与目录行一致。restore 的 snapshot 是 VM 本地键；跨 VM 请传持久归档与摘要。[UE 输入和 SDK 条件](unreal.md)

## 有入口的工序

| 模块 | 输入 → 产物 | 准备内容与验收范围 |
|---|---|---|
| asset-check | 内嵌索引三角网格 GLB → 结构信息或字节备份 | 本地 CPU；使用 analyze-file、backup-file、restore-file。 |
| blender-render | 含活动相机的 .blend → 当前帧 PNG | 官方 4.3.2、Cycles；T4 CUDA 与 OptiX 均经各自候选 ZIP 真实运行，结果可通过归档后取回。 |
| sdxl | JSON 含 prompt，可选 negative、seed → 896×768 PNG | PYTHONPATH 含 ComfyUI 的 nodes、folder_paths 及依赖；STUDIO_SDXL_WEIGHTS 指向含 sd_xl_base_1.0.safetensors 的目录。 |
| triposr | 居中前景图 → 顶点色 GLB | STUDIO_TRIPOSR 含 config.yaml、model.ckpt；准备 tsr 源码、OmegaConf、PyTorch、scikit-image、trimesh 及离线 DINO 配置。历史适配含 DINO 本地配置和可选导入修改。 |
| trellis | 透明背景且含不透明前景的 RGBA → GLB | RC2 已用新 L4 真实运行第一代 TRELLIS、FlexiCubes、CPython 3.10.22、torch 2.4.0+cu121、xFormers 0.0.27.post2、spconv-cu120 2.3.6，并完成分段续传和释放。输出网格无材质和贴图，TRELLIS.2、其他硬件与生产质量待验。 |
| triposg | 前景图 → 纯形状 GLB | STUDIO_TRIPOSG 含 image_encoder_dinov2、feature_extractor_dinov2、transformer、scheduler、vae；需兼容的 triposg、diffusers、transformers、torch 与 CPU 等值面提取库。历史出租车样本 87,038 面。 |
| upscale | 基色图像 → 宽高各四倍的 RGB PNG | `studio.py upscale` 已在 macOS arm64 CPU 真推理。需支持 `weights_only` 的 PyTorch、NumPy、Pillow 和固定摘要的 general-x4v3 `.pth`。Linux worker 仍可从 `STUDIO_REALESRGAN` 设置权重路径，云端待验。查看 [模型来源与 BSD 许可](realesrgan-license.md)。 |
| kokoro | 例 `{"phonemes":"xa↗ŋpjau→ tjɛ↓nlja↘ŋ."}` → 24 kHz 单声道 PCM WAV | STUDIO_KOKORO 含 tokenizer.json、voices/zf_xiaobei.bin、onnx/model_quantized.onnx；NumPy、CPU ONNX Runtime。调用方提供已转写音素；历史声线限内部样品。 |
| godot-web、godot-android | 项目 ZIP → 含 index.html/WASM 或 debug APK 的 ZIP | 根含 project.godot、对应 export_presets.cfg。根部 studio-target.json 的 target 取 Web（默认）或 Android。STUDIO_GODOT 可指定可执行程序或配置好模板、SDK 路径的 Linux 启动脚本。历史编辑器 4.7.2，Android 使用 OpenJDK 21、Android SDK、模板与调试签名；未验手机运行。 |
| laya-wechat | 根部含一个 .laya 的项目 ZIP → 含 game.js 的 ZIP | 运行包可将有执行位的 Linux CLI 放在 bin/layaair 并携带其相邻工具文件和库。历史 3.4.3 导出成功，首镜点击有回执，撤销待验。 |
| drive-sync、drive-restore | 项目 ZIP → JSON 回执 → 文件 ZIP | CPU，标准库，需同 VM 的 vault。历史模型和工具快照有跨实例恢复证据；本版同步、去重、损坏检测有本地测试。 |
| ue5-restore | 已授权归档 → 引擎、工程及阶段回执 | 标准 CLI 的 UE 5.8.4 固定配方已在 L4 与 T4 从私有 Drive 恢复。工程和 DDC 的独立 CPU 恢复证据另行保留。 |
| ue5-render、ue5-compile、ue5-package、ue5-mcp、ue5-pie | 受监管的 UE5 工作区 → 独立阶段回执及产物 | `workspace-ue5` 提供编辑器、两档 Vulkan 截图、Blueprint、PIE、C++ 编译、Linux 打包及独立启动。各能力的硬件与证据见 [UE5 分阶段执行](unreal.md) 和 [统一矩阵](acceptance-matrix.zh-CN.md)。 |

## 历史样本与候选工序

| 模块 | 预览状态 | 观察范围 |
|---|---|---|
| godot-edit | 部分通过 | 历史插件实例化并保存航标。 |
| godot-linux | 部分通过 | preview.25 在新 Colab CPU 实测固定场景编辑、PCK 与 Linux x86_64 导出，并运行独立程序。preview.46 在新 T4 通过固定场景的 NVIDIA Vulkan 帧与 200 ms 整卡采样。普通工程和 Godot MCP 仍需专项验收。 |
| h5-webgl | 本地与 Colab CPU/T4 固定夹具实测 | 新 Colab CPU 经 MCP 验证 SwiftShader。preview.27 独立解包 CLI 在全新 Colab T4 上验证 Three.js、Babylon.js、Phaser 三个 WebGL 画布均使用 ANGLE NVIDIA Vulkan 1.4.312，三次点击均产生图像变化。已授权 stdio MCP 提供同一配方，真实 GPU 证据来自所有者 CLI。WebGPU 应用与平台小游戏宿主各自验收。 |
| wechat-build | 部分通过 | owner CLI 本地编译、SDK 结果与 ZIP 内容校验通过；平台服务端及宿主运行未测。 |
| cocos-wechat | 部分通过 | 历史 Cocos 3.8.8 开源 runtime 编译及微信首屏；Creator 编辑器与触摸待验。 |
| taptap-build | 部分通过 | 转换器历史生成两包，Maker MCP 完成握手；客户端和设备待验。 |
| unity | 实验性 | 历史 CLI MCP 未连到已授权编辑器；导出和 GPU 渲染待验。 |
| tuanjie | 实验性 | 历史 Linux CLI 与 Codely 包检查；编辑器会话与 MCP 握手待验。 |
| pbr-animation | 部分通过 | `blender-pbr` 从原航标场景和基色图烘焙 PBR 通道、生成双骨骼扫描动画并验证 GLB。 |
| mesh-lod | 部分通过 | 出租车历史样本含 LOD 与多角度质检；任意模型批处理待验。 |
| ue5-pie | 部分通过 | 历史 PIE 车辆控制、蓝图资产创建保存与独立游戏驾驶有回执。 |
| auto-rig | 部分通过 | [单人 A 姿 GLB 自动绑骨和动作重定向](rig.md)，可另生成 Rigify 控制器。尚未覆盖独立手指和表情。 |
| music | 部分通过 | 本机 CPU 的 `puzzle-loop` 程序化配乐已通过 CLI 生成和 PCM 解码。通用模型生成及 Flow Music 登录后执行待验。 |
| sound-effects | 部分通过 | 本机 CPU 的六种程序化短音效已通过 CLI 生成和 PCM 解码。Stable Audio Open Small 的文本生音效待验。 |
| promo-video | 尚未验证 | Wan2.1 1.3B 候选，宣传片生成与跨镜一致性待验。 |
| trellis2 | 尚未验证 | TRELLIS.2 的依赖授权、显存与实际推理待验。 |
| hunyuan3d | 尚未验证 | 混元 2.0、2.1、2mini 仅有历史选型；形状/PBR 待验。 |

历史依据取自相邻 ue5-colab-feasibility 项目的 round4/第四轮实测报告.md、multi-pilot/实测报告.md、stage2/实测报告.md、stage2/assets/REPORT.md 与 taxi-quality/researchB/verification.json。预览包装器和历史脚本的输入、导出格式可能不同。可用 provenance.json 中的路径和摘要复核原工程收据。

本地回归命令为 `python3 -B modules/test_modules.py -v`。测试覆盖固定摘要拒绝错误 Blender 包、解包后的程序启动、无 Drive 运行包传递、快照去重与内容损坏、历史 vault 挂载及路径检查。GPU、授权页和实际模型推理需云端另验。

## 2026-12-04 独立 ZIP 云验收

预览版 0.1.0-preview.2 的全新 Codex 会话通过技能执行器申请 L4 时收到 HTTP 503。Drive 挂载、缓存恢复、模型推理、Cycles 渲染和视觉验收均未进入执行阶段。详细回执保存在工作站的私有验收记录中

已验证预览版的实际 L4 分配和释放。首次挂载需要所有者同意，随后申请遇到外部 503；本轮模型与渲染工序未启动。

### ChatGPT 网页与隧道

个人技能安装及从技能入口读取说明已实测。普通新对话能提及技能；自动调用缺少界面凭证。stdio 的 --zero-cu 云提交拒绝、服务端共享锁和跨进程任务恢复有本地回归证据。网页经私有隧道的余额、任务和文件回执保留为可选适配记录，不阻塞核心 Skill 发布。

Cloudflare Server URL 接入已验证公网匿名拒绝、OAuth 发现、PKCE 与 DCR 元数据，以及回环源站的签名校验、固定身份、共享任务执行和 0 CU 拦截。网页用户授权、余额、GLB 交付和端到端时延以对应工作空间的真实会话记录为准。

### 当前可执行范围

能力清单每行的 verification.entrypoint 标明本地作业、所有者 CLI、可打包的 worker 或仅供规划。worker 脚本存在仅表明实现了该工序；current_skill 字段单独标明本版本的真实执行范围。网页产品是否能调用同一工具属于可选适配验证，不改变本地 CLI 的核心支持范围。

| 工序 | 本版本最近核对的范围 |
|---|---|
| 嵌入式三角 GLB | 资产检查、备份恢复；三档真实出租车 GLB 与原始字节逐一相同。小型单网格 PNG 预览有带签名的回环 HTTP 回执。 |
| H5 浏览器游戏 | 所有者 h5-check 使用工程自己的 build 和 test，真实 Three.js 三关及两种辅助引擎样本通过本地软件渲染。 |
| Godot 导入 | 已实测本地无窗口 Godot 读取恢复资产，Colab CPU 固定夹具导入、编辑、构建及启动原生程序，以及新 T4 Vulkan 固定夹具回传两张 PNG。 |
| L4 与 Drive | RC2 已完成第一代 TRELLIS L4 干净实例推理、模型结果回传和释放。私有 Blender Drive 的 Colab 原生挂载仍受 Drive API scope 和所有者权限阻塞。 |
| 综合可交付性 | 生产许可、目标机性能、艺术复核和跨客户端复验各自需要该版本对应的证据。 |

## 2026-12-04 生产验收更新

| 能力 | 验收状态及边界 |
|---|---|
| 正式账本、有限申请、异常对账 | 最新 Skill 实测通过的范围为 preview.6 独立包一次申请、释放预占和核对实例。preview.7 保留相同执行入口。 |
| L4 分配 | 外部服务阻塞。Colab 返回 HTTP 503，云端没有进入模型或引擎阶段。 |
| Drive 恢复、Vulkan、CUDA、OptiX、ComfyUI/SDXL、TripoSR、Blender GPU | 该轮曾记录历史结果。后续已通过独立候选包的 T4 SDXL、TripoSR 与 Blender CUDA/OptiX 云测。L4 Vulkan 属于原工程实测。 |
| TRELLIS、Three.js、Babylon.js、Phaser、UE5、Godot | TRELLIS 第一代固定 L4 配方已在 RC2 真实生成并回收 GLB。其余模块按各自入口和历史工序计，UE5 编辑器、编译及运行仍待验证。 |
| AI 图生 3D 出租车 | 技术通过但生产质量不合格。程序化车型另行验证。 |
| H5 出租车游戏 | 部分通过。本地软件 WebGL 和实际画面单独记录，NVIDIA 硬件帧率待测。 |
| 微信、Cocos、LayaAir 到 TapTap | 部分通过。构建包转换按引擎分别记录，手机端性能和平台试玩待人工测试。[平台实测](platform-production.md) |
| Unity、团结引擎 | 完整开发和导出链尚未验证。 |
| ChatGPT 网页 MCP | 可选适配。已有 Cloudflare/OAuth 配置和本地回归，网页端到端交付未验，不影响核心 Skill 发布。 |

### Godot Web 资源库恢复和后台构建

preview.39 的独立安装包使用 `profiles restore-file` 从两套本地内容库恢复同样的工程与 Godot 4.7.2 Web 导出模板，再由 `studio.py engine-build PROJECT.zip NEW.zip` 在断网环境分别后台导出。Chrome 在 Apple M4 Metal 的 WebGL 2.0 上运行两份 WASM 与场景，各返回 2,792 个三角面和相同的 800×600 截图摘要。两个导出 ZIP 的 PCK 字节有差异，场景和能读到的几何指标一致。Web 工程的 Colab 新实例缓存恢复仍待验，独立的原生 T4 Vulkan 固定夹具已实测。用 `plan godot-web` 查运行条件、执行入口及摘要。[Godot Web 导出文档](https://docs.godotengine.org/en/stable/tutorials/export/exporting_for_web.html)

### Cocos HTML5 后台构建

使用 `python3 scripts/studio.py cocos-web --engine ENGINE --input fixture.zip --output result.zip`。ENGINE 指向已安装的 Creator 3.8.8 引擎目录，内含官方 ccbuild。输入 ZIP 的根部应有 `index.html`，页面引用编译好的 `runtime/cc.js`。构建使用 Node 和本机 CPU。preview.35 的实际产物已在无头 Chrome 以 Cocos GFX 绘制既有 GLB 网格，并验证指针输入和两帧回传。实测后端为 Apple M4 ANGLE Metal 及 SwiftShader。Creator 工程导入与场景构建、微信和 TapTap 平台导出独立验收。通过 `plan cocos-web` 查询固定夹具的执行状态和摘要。

### 微信小游戏离线编译

所有者执行 `python3 -B scripts/studio.py wechat-build --sdk SDK --input game.zip --output-dir NEW_DIR`。SDK 为可信的预装 miniprogram-ci 2.1.31 目录，需本机 Node.js。输入 ZIP 根部提供 project.config.json（compileType 为 game），小游戏源码根目录包含 game.js 和 game.json。输出父目录须存在，NEW_DIR 须为新路径。

入口调用 WebProject、analyseCode 和 getCompiledResult。compiled.zip 为官方 SDK 本地编译结果，receipt.json 记录 SDK 版本、分析数量、输入及输出 ZIP 哈希、SDK 退出码和逐文件摘要。macOS 使用 sandbox-exec 强制禁网；Linux 路径需要可用的 unshare 用户与网络命名空间，本轮仅实测 macOS。SDK 查询扩展名白名单失败时使用内置表。验收范围为本地编译，不含上传、预览、发布或宿主运行。

### Blender 减面、UV 及烘焙夹具

从所有者 CLI 运行 `python3 scripts/studio.py blender-fixture qa.zip`。它在后台建立固定的测试网格，用 Cycles CPU 烘焙 64×64 基色图，导出并重新导入两级 LOD，最后重新打开场景核验几何、UV 和打包纹理。归档内 QA.blend 可直接供 GPU 帧渲染配方使用；CPU 烘焙与 NVIDIA GPU 帧渲染分别计证。

### 航标 PBR 贴图及刚性动画

在装有后台 Blender 5.3.0 的工作站使用可信的航标 `.blend` 和对应原始基色 PNG。通过 PATH 或 `STUDIO_BLENDER` 指定 Blender。

```sh
python3 scripts/studio.py blender-pbr --input beacon.blend --albedo beacon_albedo.png NEW.zip
```

ZIP 包含带嵌入贴图的 GLB、金属度和粗糙度图、三张 480×480 预览和校验回执。配方按航标的结构生成 `Pedestal` 和 `ScanHead` 双骨骼，输出两秒循环。人形角色请使用独立的 [auto-rig](rig.md) 入口。

Kokoro 的所有者 CLI 命令为 `python3 scripts/studio.py kokoro --input phonemes.json --model-dir /path/to/kokoro --output new.wav`。在装有 NumPy、onnxruntime 的解释器中运行。模型目录布置见上表。标准输出含实际后端、模型载入和推理耗时。既有 WAV 保留。云实例内仍可使用原 worker 环境变量入口。
