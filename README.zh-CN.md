# AI 游戏开发助手 · AI Game Dev Assistant

[![在 GitHub 上为 AI 游戏开发助手点星](https://img.shields.io/github/stars/DragonKingIO/ai-game-dev-assistant?style=social&label=Star)](https://github.com/DragonKingIO/ai-game-dev-assistant#repo-content-pjax-container) · 如果这个 Skill 帮到了你，欢迎到仓库顶部点亮 **Star**。

[English](README.md) · [游戏引擎与平台](#游戏引擎与平台) · [快速开始](#快速开始) · [云端案例](#云端制作案例) · [全部 38 项能力](#能力索引) · [SKILL.md](ai-game-studio/SKILL.md)

**跨引擎开发游戏，让 AI 帮你构建工程、运行测试、取回成果。** AI 游戏开发助手是一套开源 Agent Skill 和 Python CLI，可以在本机调用开发工具，也能调度你已授权的 Google Colab CPU 和 GPU。Codex、Claude Code、Antigravity、OpenCode 等能读文件、执行命令的助手都能使用，MCP 可选。

- **引擎与平台**　编译 UE5 的 C++ 代码，导出 Godot 和 LayaAir 工程，构建 Cocos Web 运行时，测试 Three.js、Babylon.js、Phaser 交互，编译微信小游戏或转换为 TapTap 小游戏包。
- **素材与声音**　用 SDXL 生成图像，用 TripoSR、TRELLIS 生成三维网格，给角色绑骨、重定向动作，调用 Blender 渲染，制作音效和配乐。
- **算力与资源**　选择已授权账号，检查预算，恢复缓存，按任务 ID 跨客户端取件并校验文件。

## 云端制作案例

**点击封面直接看片**，在播放页点「开启声音」听配乐。

**[▶ 榛名雨战 · 60 秒有声正片 · 4K](https://dragonkingio.github.io/ai-game-dev-assistant/rainline.zh.html)**

[![雨中，红色 27 号与青绿色 08 号赛车并排入弯](examples/cloud/Rainline.jpg)](https://dragonkingio.github.io/ai-game-dev-assistant/rainline.zh.html)

看红色 27 号如何穿过水雾，在最后一个弯道完成超越。播放页可切换 4K 和 1080p。跳到 **00:22** 看轮胎排水，**00:40** 切入座舱，**00:51** 看两车争线。

这场虚构比赛的 1,440 帧由 Skill 调度 Colab L4 和 T4，使用 Blender Cycles 与 OptiX 渲染。轮胎接地处用局部流体模拟计算水滴的出射位置和速度，远处的水雾用体积散射近似。每 8 帧保存一段，换实例后从未完成的分段继续。声轨和成片也在云端合成。

[逐帧看轮胎特写](https://dragonkingio.github.io/ai-game-dev-assistant/rainline-study.zh.html) · [4K MP4](https://dragonkingio.github.io/ai-game-dev-assistant/Rainline-Cycles-4K.mp4) · [1080p MP4](https://dragonkingio.github.io/ai-game-dev-assistant/Rainline-HD.mp4)

**[看云端返修前后的 48 帧对照](https://dragonkingio.github.io/ai-game-dev-assistant/rainline-review.zh.html)** · [镜头审片表](https://dragonkingio.github.io/ai-game-dev-assistant/rainline-shots.jpg)

> 用 AI Game Studio 帮我把这段雨战拍得更真实，保留原片，全部在云端做。

给能看画面的 AI 提供影片和可编辑工程后，它会按[创作与审片流程](ai-game-studio/references/quality.md)先试关键片段。这次按镜头取了 30 张图，覆盖 9 个切点，发现前轮在切换时像停了一帧。再用同一台 T4 对照返修轮胎和尾雾。原版 4K 正片保留，链接展示选定镜头的预览。只有成片时，助手可以定位问题，重渲染需要相应场景和资源。

| [![剑客负手飞过水面](examples/cloud/Sky-Rider.jpg)](https://dragonkingio.github.io/ai-game-dev-assistant/index.zh.html)<br>**[▶ 凌霄 · 御剑飞行 · 0:27](https://dragonkingio.github.io/ai-game-dev-assistant/index.zh.html)** | [![宇航员站在发光的传送门前](examples/cloud/Meridian.jpg)](https://dragonkingio.github.io/ai-game-dev-assistant/meridian.zh.html)<br>**[▶ 星门 07 · 0:12](https://dragonkingio.github.io/ai-game-dev-assistant/meridian.zh.html)** |
| :---: | :---: |
| [![承启楼内院木廊](examples/cloud/Home-Lights.jpg)](https://dragonkingio.github.io/ai-game-dev-assistant/home-lights.zh.html)<br>**[▶ 家山入夜 · 承启楼 · 0:24](https://dragonkingio.github.io/ai-game-dev-assistant/home-lights.zh.html)** | [![从塔内退到远景](examples/cloud/Inside-the-Pagoda.jpg)](https://dragonkingio.github.io/ai-game-dev-assistant/inside-the-pagoda.zh.html)<br>**[▶ 入塔听风 · 应县木塔 · 0:36](https://dragonkingio.github.io/ai-game-dev-assistant/inside-the-pagoda.zh.html)** |

**[▶ 半速看《凌霄》摆臂前后对比](https://dragonkingio.github.io/ai-game-dev-assistant/sky-rider-motion.zh.html)** · 同一角色、同一机位。左侧原动作，右侧光学动捕与关键帧调整。

- **人物动作**　「站稳了再背手，看起来要毫不费力。」我们在 Codex 里用 GPT-6.3 Astra 调整《凌霄》的动作，逐帧检查了 804 帧中左手与护腕的穿插。Skill 的[自动绑骨与动作重定向](ai-game-studio/references/rig.md)负责 23 个身体关节，手指另用了已有骨骼。
- **云端渲染**　《星门 07》用 Blender 4.3.2 和 Cycles OptiX 在 Colab T4 上渲染。镜头缓慢推近，288 帧按每批 48 帧回传，原片为 2560 × 1080。
- **建筑漫游**　《家山入夜》穿过承启楼门洞，沿木廊进入内院。《入塔听风》从檐铃移向塔心，再拉远看全塔。两片都对实景做了艺术化处理。

五部短片使用专门的场景和镜头脚本，通过 Skill 的云端工作区分段执行。标准 `blender-render` 命令输出单帧 PNG。仓库提供可复用工具，私有工程未随附。

想先试试？[打开早期 24 秒本地样片](examples/lingxiao/lingxiao.mp4)，用随附的[山塔模型](examples/lingxiao/pagoda.glb)复现 Blender 格式转换和三层音效。这个示例与上面的云端影片分开制作。

## 用赛车镜头实测，再选云端 GPU

> 先拿雨战片里的前轮特写测一下 4K，保留画质和运动模糊。只在我授权的账号里，优先用实测最快、显存和剩余时间都够的卡。

[渲染前测速](ai-game-studio/references/compute.md#cycles-渲染前测速与自动选卡)支持在已有受监督的 Colab 工作区运行 Blender Cycles。`workspace-benchmark` 返回图片和逐帧耗时，`workspace-plan --hardware auto` 比较近 7 天同输入、同设置的测速包，`workspace-start` 可按同一策略申请一台。支持指定 T4、L4、A100、G4、H100，后三种为实验性。申请失败不参与排名。

**《雨战》同一镜头的帧耗时（秒）** · 3840 × 2160，Cycles OptiX，8 采样。

| GPU | 541 | 542 | 543 | 中位数 |
| :-- | --: | --: | --: | --: |
| L4 原片日志 | 13.924 | 13.747 | 13.725 | 13.747 |
| T4 | 48.362 | 47.317 | 48.900 | 48.362 |

原片 L4 与本轮复测来自不同会话，使用同版场景脚本。水花在两台实例上独立模拟，水滴分布可能略有差异。计时包括逐帧更新和写图，不含部署、首帧预热和回传。历史日志仅供人工对照，自动选卡只接受新版测速包。

## 给 AI 一句话，修改可编辑的 3D 道具

> 「把薄荷绿收音机换成珊瑚红，格栅从 13 条减到 9 条。保留两个独立旋钮，另存为 GLB。」

AI 编辑 [Sculta](https://github.com/wrong-nebula/sculta) 脚本，Skill 在 CPU 上生成并检查 GLB。点击图片可切换款式、播放环绕视频、下载两版模型和源码。下方画面由云端 T4 上的 Blender OptiX 渲染。

| [![六轮探测车](examples/sculta/rover.jpg)](https://dragonkingio.github.io/ai-game-dev-assistant/sculta/?lang=zh#rover)<br>[六轮探测车 · 100 个零件](https://dragonkingio.github.io/ai-game-dev-assistant/sculta/?lang=zh#rover) | [![复古收音机](examples/sculta/radio.jpg)](https://dragonkingio.github.io/ai-game-dev-assistant/sculta/?lang=zh#radio)<br>[复古收音机 · 44 个零件](https://dragonkingio.github.io/ai-game-dev-assistant/sculta/?lang=zh#radio) | [![星轨仪](examples/sculta/orbit.jpg)](https://dragonkingio.github.io/ai-game-dev-assistant/sculta/?lang=zh#orbit)<br>[星轨仪 · 41 个零件](https://dragonkingio.github.io/ai-game-dev-assistant/sculta/?lang=zh#orbit) |
| :---: | :---: | :---: |

[安装可选 CLI 与复现步骤](ai-game-studio/references/sculta.md)

## 游戏引擎与平台

**9 种引擎与 Web 框架，2 个小游戏平台。** 其中 7 种引擎或框架有实际构建或运行记录。Unity 和团结引擎处于实验阶段。

| 引擎或目标平台 | 实际做过什么 | 适用范围与前提 |
| --- | --- | --- |
| [Unreal Engine 5（虚幻引擎）](ai-game-studio/references/unreal.md) | 恢复引擎、工程和缓存，控制编辑器，输出 Vulkan 1080p 截图，修改蓝图，运行 PIE，编译 C++，打包并独立运行 Linux 程序。 | Colab L4/T4，已授权的 UE 5.8.4 和指定工程。其他项目需适配，编辑器控制需 UE 端适配器。 |
| [Godot](ai-game-studio/README.md#云端-godot-cpu-验收) | 云端 CPU 编辑场景、导入资源、导出并运行 Linux 程序，T4 拍摄 Vulkan 画面，macOS 导出 Web。 | 已测指定工程和匹配模板。Android 有构建脚本，云端导出待验。 |
| [Cocos Creator](ai-game-studio/references/platform-production.md) | 构建 Cocos 3.8.8 Web 运行时 ZIP，检查 WebGL 画面。 | 仅验证运行时。完整 Creator 编辑器导出待验，微信案例为历史记录。 |
| [LayaAir](ai-game-studio/references/platform-production.md) | 在 macOS 用官方 CLI 3.4.3 导出 Web 和微信工程，验证 WebGL 交互。 | 已导出微信工程，微信真机表现需另测。 |
| [Three.js · Babylon.js · Phaser](ai-game-studio/README.md#h5-本地构建与无头测试) | 三套样例均检查点击前后的画面变化。T4 使用硬件 WebGL，CPU 使用软件渲染。 | 云端使用固定样例。本机 `h5-check` 可运行可信工程已有的 npm 构建与测试脚本。 |
| [Unity](ai-game-studio/references/platform-production.md) | **实验性**。历史记录含待导入素材包和 CLI 检查。 | Skill 暂无可执行入口。授权编辑器及 Player 构建待验。 |
| [团结引擎（Tuanjie）](ai-game-studio/references/platform-production.md) | **实验性**。已检查 CLI 和连接桥。 | Skill 暂无可执行入口。编辑器连接、构建与运行待验。 |
| [微信小游戏](ai-game-studio/README.md#微信小游戏本地构建) | 在 macOS 使用 `miniprogram-ci` 离线编译小游戏。 | 交付本地构建结果。微信客户端和真机操作需另测。 |
| [TapTap 小游戏](ai-game-studio/references/platform-production.md) | 使用 TapTap 扩展把已导出的微信工程转为小游戏包。 | 已检查转换产物，TapTap 客户端启动和触控待验。 |

> 「我只改了一个 C++ 文件。帮我恢复 UE5 的编译缓存，确认这次到底重编了哪些文件，再把 Linux 构建包和日志给我。」

在指定的 UE 5.8.4 测试工程中，无改动构建耗时 **5.88 秒**，零编译、零链接。改动一个源文件后耗时 **12.14 秒**，只编译一次、链接一次。以上计时从环境就绪后开始，[引擎和缓存恢复另计](#用-google-colab-真正跑过哪些任务)。

## 快速开始

[下载 Skill 安装包](https://dragonkingio.github.io/ai-game-dev-assistant/skill.zip) · [SHA-256](https://dragonkingio.github.io/ai-game-dev-assistant/SHA256SUMS) · [MIT](https://dragonkingio.github.io/ai-game-dev-assistant/LICENSE.txt)

在 **macOS 或 Linux** 上准备 Git 和 Python 3.12 或更高版本。下载项目，用 AI 编程工具打开仓库目录。

```sh
git clone --single-branch https://github.com/DragonKingIO/ai-game-dev-assistant.git
cd ai-game-dev-assistant
python3 ai-game-studio/scripts/studio.py --version
```

将下面这段话发给能读取文件和执行终端命令的 AI 助手。

> 读取 `ai-game-studio/SKILL.md`。先在本地生成一段 48 kHz 的御剑破风音效，保存成 `flight.wav`，告诉我时长、文件大小和 SHA-256。如果能调用 Blender，再把 `examples/lingxiao/pagoda.glb` 转成 glTF，另存 ZIP，核对重新导入后的三角面数量。不要启动云实例。

也可以从仓库根目录直接运行第一步。

```sh
python3 ai-game-studio/scripts/studio.py game-audio --preset whoosh --output flight.wav
```

打开 `flight.wav` 就可以听到 **0.45 秒的单声道破风音效**。终端同时返回 JSON 回执。再次执行时换一个文件名。这条命令无需 Blender、GPU、云端登录、MCP 或模型密钥。

## 怎么安装到自己的游戏项目？

保留下载好的仓库，将下方路径换成已有项目的目录。安装后，在游戏项目里新开一次 AI 会话。

```sh
python3 ai-game-studio/install.py install --client codex --project "/你的游戏项目目录"
```

| AI 工具 | `--client` 参数 | 项目中的技能目录 |
| --- | --- | --- |
| Codex、Antigravity | `codex`、`antigravity` | `.agents/skills/` |
| Claude Code、Gemini CLI | `claude`、`gemini` | `.claude/skills/`、`.gemini/skills/` |
| OpenCode、Cursor、Copilot | `opencode`、`cursor`、`copilot` | `.opencode/skills/`、`.cursor/skills/`、`.github/skills/` |

在对话里说 **「使用 `ai-game-studio`」**。这是从 AI Game Studio 1.0.0 沿用的技能名。安装器创建指向同一份源码的链接。全新 Codex 会话已完成本地音效和 Colab CPU 语音任务，其他客户端的安装路径与真实任务验收分别记录。[升级与卸载](ai-game-studio/references/clients.md) · [可选 MCP](ai-game-studio/references/mcp.md)

## 能力索引

[能力目录](ai-game-studio/references/catalog.json)共有 **38 项**，涵盖实测操作、部分通过的流程和规划参考。用模块 ID 查询输入、依赖和实测范围。以下命令在仓库根目录运行，不启动云实例。

```sh
python3 ai-game-studio/scripts/studio.py plan ue5-compile
python3 ai-game-studio/scripts/studio.py plan godot-web
python3 ai-game-studio/scripts/studio.py plan h5-webgl
```

| 工作流 | 用于 `plan` 的模块 ID | 实测范围与限制 |
| --- | --- | --- |
| [UE5 编辑器与渲染](ai-game-studio/references/unreal.md) | `ue5-restore` · `ue5-render` · `ue5-mcp` · `ue5-pie` | Vulkan 截图、编辑器控制、蓝图保存重开、PIE |
| [UE5 构建](ai-game-studio/references/unreal.md) | `ue5-compile` · `ue5-package` | C++ 全量、无改动及增量编译，Linux 打包 |
| [Godot](ai-game-studio/references/capabilities.md) | `godot-edit` · `godot-linux` · `godot-web` · `godot-android` | 场景编辑、Linux 与 Web 导出，Android 云端导出待验 |
| [H5 / WebGL](ai-game-studio/references/capabilities.md) | `h5-webgl` | Three.js、Babylon.js、Phaser 共用入口 |
| [Cocos · LayaAir](ai-game-studio/references/platform-production.md) | `cocos-web` · `cocos-wechat` · `laya-web` · `laya-wechat` | Web 与微信目标，Cocos 微信仅有历史参考 |
| [小游戏](ai-game-studio/references/platform-production.md) | `wechat-build` · `taptap-build` | 本地微信编译、TapTap 转换 |
| [实验性引擎](ai-game-studio/references/platform-production.md) | `unity` · `tuanjie` | 仅供规划 |
| [图像](ai-game-studio/references/capabilities.md) | `sdxl` · `upscale` | T4 运行 ComfyUI 节点和 SDXL，本机 CPU 用 Real-ESRGAN 放大 4 倍 |
| [图片转三维](ai-game-studio/references/capabilities.md) | `triposr` · `trellis` · `triposg` | TripoSR 的 GLB 可导入，样本美术质量未达标。第一代 TRELLIS 输出纯网格，TripoSG 云端待验 |
| [Blender 与资产](ai-game-studio/references/capabilities.md) | `asset-check` · `blender-render` · `mesh-lod` · `pbr-animation` | GLB 检查、Cycles CUDA 或 OptiX 单帧渲染。LOD 和 PBR 动画限指定样例 |
| [Sculta](ai-game-studio/references/sculta.md) | `sculta` | 本机 CPU 参数化建模，校验多零件 GLB。需独立安装 Sculta。 |
| [角色动画](ai-game-studio/references/rig.md) | `auto-rig` | 单人 A 姿 GLB 绑骨、蒙皮、动作迁移。可选 CMU C3D、单人视频动捕与 Rigify 控制器 |
| [音频](ai-game-studio/references/game-audio.md) | `music` · `sound-effects` · `kokoro` | 本地生成循环配乐与音效，Colab CPU 上用 [Kokoro](ai-game-studio/references/capabilities.md) 将普通话音素转为语音 |
| [Google Drive](ai-game-studio/references/unattended-storage.md) | `drive-sync` · `drive-restore` | 快照与完整性校验。已有特定工程恢复记录，通用云端脚本待验 |
| [候选模型](ai-game-studio/references/capabilities.md) | `trellis2` · `hunyuan3d` · `promo-video` | TRELLIS.2、混元 3D 和 Wan 视频未验证，暂无可执行入口 |

[多账号与预算](ai-game-studio/references/account-budget.md) · [工作区启动、恢复和释放](ai-game-studio/references/compute.md) · [大文件传输](ai-game-studio/references/adaptive-workspace.md) · [任务与结果归档](ai-game-studio/README.md#账本平台构建与结果归档)

**把需求直接交给 AI**

> 「读取 `ai-game-studio/SKILL.md`。我的 Godot 工程要导出 Linux 和 Web 版。先检查版本、模板和导出配置，列出缺失项，不启动实例。」

> 「把我的助跑起跳录像用到这个角色上，保留骨长，先检查手肘翻转和脚底滑动。如果遮挡太严重就停下来。」

[真人动作迁移](ai-game-studio/references/rig.md)支持单人 CMU 格式 C3D 标记数据。实验性单目视频模式需要自备 MediaPipe 模型，输出以髋部为中心的身体动作。位移、握持和脚与道具的接触需要在具体镜头中调整。

> 「给这个单人 A 姿 GLB 绑骨，套用另一份 GLB 的第一段动作。输出新文件，检查落脚和关节翻转，保留原件。」

> 「检查打包好的 Blender 场景、活动相机和依赖，再估算 T4 渲染预算。等我授权后再开机。」

## 用 Google Colab 真正跑过哪些任务？

下表记录了其他独立任务的实测范围。

| 实测任务 | 实际结果 |
| --- | --- |
| 全新 T4 恢复 UE5 | 引擎和基线工程恢复耗时 1,656.645 秒，另行恢复约 200 MB 开发缓存耗时 15.625 秒。无改动构建 5.88 秒，零编译、零链接。修改一个 C++ 文件后 12.14 秒，编译和链接各一次。 |
| L4 运行 TRELLIS | 推理耗时 32.024 秒，生成 547,474 个三角面的网格，未生成材质。 |
| T4 渲染 Blender | 历史任务已验证 CUDA 和 OptiX，整合后的工作区传输命令单独记录离线验证结果。 |
| Google Drive 跨所有者迁移 | 合法共享的 111 字节文件复制一次，重复迁移复用已有副本。两次从目标独立下载，SHA-256 均一致。验收范围限于小文件。 |

[机器可读证据](ai-game-studio/references/portable-evidence.json) · [能力矩阵](ai-game-studio/references/acceptance-matrix.zh-CN.md) · [版本说明与测量口径](ai-game-studio/references/release-v1.zh-CN.md)

## 常见问题

**会消耗谁的算力？** 云任务使用你自己授权的 Colab 账号，可能消耗算力单位 CU。硬件能否分配取决于供应情况。开始前核对计划、输入、余额和停止条件，结束后取回成果，确认本任务的实例已释放。

**可以换 AI 客户端或使用自己的 Drive 吗？** 有权限读取同一份本机配置的助手可以共享已登记的资源与任务 ID。Drive 文件仍需合法授权。多账号适配器依赖 macOS 钥匙串，并检查 `google-colab-cli==0.8.0` 和 `keyring==25.7.0`。[账号与预算](ai-game-studio/references/account-budget.md) · [资源库](ai-game-studio/references/portable.md)

**哪些内容要保留在本机？** 请把授权链接、令牌、账本、原始日志和私有工程放在仓库之外。项目不附赠账号、商业引擎、模型权重或算力额度。

## 许可

原创代码和文档采用 [MIT 许可证](LICENSE)。适配的 Real-ESRGAN 组件保留 [BSD 3-Clause 许可声明](ai-game-studio/references/realesrgan-license.md)。第三方工具、模型权重和服务适用各自的许可条款。
