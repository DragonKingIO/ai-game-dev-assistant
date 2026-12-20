---
name: ai-game-studio
description: 创作或改善 3D 场景、角色动作、动画和影片，按镜头审片、对比与返修。复用已登记的游戏构建、资产检查与格式转换、Sculta 参数化建模、角色自动绑骨和动作重定向、游戏音效与循环配乐、Blender GPU 渲染、AI 模型推理、Colab 算力和 Drive 恢复流程。适用于需要这些工序、想确认当前游戏任务能否使用现成工具，或要凭任务 ID 继续作业及取回结果时。
metadata:
  version: "1.0.0"
---

## 客户端无关入口
本机 `python3` 低于 3.12 时（例如 macOS 的 `/usr/bin/python3` 3.9），入口脚本会自动改用已安装的 3.12+ 解释器，依次查找 `STUDIO_PYTHON`、官方 Colab CLI 环境、`python3.14/3.13/3.12` 和 uv 管理的版本，不需要手动指定。找不到时以退出码 3 返回 JSON 安装提示。`doctor` 的 `python` 字段显示实际使用的版本。

在解包后的技能根目录运行 `python3 scripts/studio.py portable describe`，读取机器可读的命令和返回格式；再用 `python3 scripts/studio.py portable evidence` 区分已验证和待验证范围。离线发现不需要 Codex、Gemini、Claude、模型 API Key 或 MCP。与已安装项目的权限一致，不要因看见某个模型或工具名字就自行登录、购买或启动云资源。安装、通用终端、stdio MCP 和兼容性边界见 [跨客户端快速开始](references/portable.md)。

快速上手见 [中文快速入门](references/quickstart.zh-CN.md)；真机、历史和候选结果见 [统一能力矩阵](references/acceptance-matrix.zh-CN.md)。

UE5 云端任务统一使用 `campaign workspace-ue5`。续接时先核对原工作区和阶段回执。已经完成的阶段可以继续取件。运行所需账号、资源、阶段及取件参数见 [UE5 分阶段执行](references/unreal.md#rc6-分阶段执行)。

## 核心使用方式

AI Game Studio 是一份独立、可迁移的 Agent Skill。客户端只需读取本文件并执行包内 CLI，就可以使用已登记的本机、Colab、Drive、模型和游戏引擎入口。MCP 是可选适配层，网页插件、Cloudflare Tunnel 和任何特定 AI 服务商账号都不是核心依赖。

没有 MCP 时，直接从技能根目录运行 `python3 scripts/studio.py ...`。账号凭据、预算账本、资源登记和租约状态由所有者本机保存，客户端只读取技能说明并调用 CLI。

## 创作和审片默认流程

收到“做一段动画”“优化这个角色”“让镜头更真实”等简短需求时，先读[创作和审片](references/quality.md#创作和审片)，角色动作加读[绑定与重定向](references/rig.md)。自行提炼观众应看懂的事件和最难的细节，在用户指定环境先试最难的一小段。实际查看输出，按同一时刻和机位对照返修，再决定是否批量制作。从已有剪辑表选帧用 `python3 scripts/studio.py portable review-plan`，必要时检查连续动作和声音。记录看过的范围和未解决的问题。沿用用户的授权和云端限制，无需用户逐项指定工序。仅取件、按定稿执行或查询能力时跳过创作步骤。

## 判断当前任务是否需要这个技能

1. 有 `job_id` 时先查 `job_status`。任务成功后，用 `job_result` 的 `metadata_only: true` 查询文件名、大小、SHA-256 和归档清单。查看已归档的 PNG 时，给同一工具传 `artifact: "文件名.png"`。需要完整文件时，从 `offset: 0` 取件，后续沿用返回的 `next_offset`。运行中的任务可用 `job_logs` 查看进度。跨窗口继续使用同一个任务 ID。
2. 按当前输入和目标产物，从下表找模块 ID。从技能目录运行 `python3 scripts/studio.py plan blender-render`。如果客户端已配置可选 MCP，也可以使用对应的 `plan` 工具。需要比较多个模块时再查 `capabilities`。这些查询消耗 0 CU。
3. 查看返回的 `verification.invocation`、`verification.current_skill` 和依赖，确认本客户端可用的入口、输入格式和已实测范围。只读匹配行对应的操作指南。普通代码修改、设计讨论等可直接沿用当前工程流程。若这次只是问「用不用得上」，给出判断、匹配能力和所需输入即可。

| 当前需要做什么 | 模块 ID 或工具 | 按需查阅 |
| --- | --- | --- |
| 参数化建模、机械道具、零件阵列或可编辑硬表面 GLB | 本机 CPU，`sculta`，仅在已安装可选原生程序时使用 | [安装、脚本和 3 个示例](references/sculta.md) |
| 检查、备份或恢复 GLB，转换 GLB、FBX、glTF | `asset-check`，格式转换用所有者 CLI `exchange-file` | [MCP 资产与任务接口](references/mcp.md) · [格式转换](README.md#当前发布状态) |
| 用 Blender 渲染打包好的 `.blend`，或从已登记的 Drive 工具库恢复 Blender | `blender-render`，T4 Cycles CUDA／OptiX | [GPU 渲染及资源库选择](references/compute.md#独立-t4-blender-帧渲染) |
| 按固定航标配方烘焙 PBR 贴图并验证刚性动画 GLB | `pbr-animation`，所有者 CLI `blender-pbr` | [航标 PBR 贴图及刚性动画](references/capabilities.md#航标-pbr-贴图及刚性动画) |
| 给单人 GLB 自动绑骨、重新绑定静态 AniGen 导出、从 GLB、CMU C3D 或单人视频转移动作、创建 Rigify 控制器 | 本机 CLI `auto-rig bind`、`auto-rig retarget`、`auto-rig rigify` | [格式、命令和动作验收](references/rig.md) |
| 生成原画、音频或网格，处理现有素材 | `sdxl`、`kokoro`、`triposr`、`trellis`、`upscale`、`mesh-lod` | [输入与实测范围](references/capabilities.md#有入口的工序) · [SDXL](references/unattended-storage.md#公开-sdxl-的直接调用) · [图生 3D](references/compute.md#t4-triposr) |
| 制作游戏交互音效、音乐循环，或试听后选更合适的生成方式 | `sound-effects`、`music` 用 `game-audio` CLI。用户选择后可用 ego-browser 操作 Google Flow Music。 | [游戏音效、配乐与可选的 Flow Music 流程](references/game-audio.md) |
| 构建或测试游戏 | `godot-web`、`godot-linux`、`h5-webgl`、`cocos-web`、`laya-web`、`laya-wechat`、`wechat-build`、`taptap-build`。UE5 按 `ue5-restore`、`ue5-render`、`ue5-compile`、`ue5-package` 查询 | [引擎能力与环境](references/capabilities.md) · [Godot Vulkan](README.md#云端-godot-vulkan-验收) · [平台构建](references/platform-production.md) · [UE5](references/unreal.md) |
| 检查算力、选账号、恢复项目或更换资源库 | `balance`、`estimate`、`drive-restore`，所有者 CLI `account-list` 及 `profiles copy-snapshot` | [算力账号](references/account-budget.md) · [资源库切换](references/unattended-storage.md#资源库切换) |
| 长片、Cycles 渲染提速、比较 H100 / G4 / A100 / L4 / T4 | 所有者 CLI `workspace-benchmark`、`workspace-plan --hardware auto` | [渲染前测速与自动选卡](references/compute.md#cycles-渲染前测速与自动选卡) |
| 连续使用一台云实例，中途离席后继续，或手动关机 | 所有者 CLI `workspace-plan`、`workspace-start`、`workspace-status`、`workspace-stop` | [启动确认与工作会话](references/compute.md#启动确认与工作会话) |

## 执行与交接

- 优先从技能目录直接执行 CLI。有终端时，可用 `python3 scripts/studio.py tools` 查可选 MCP 参数，或用 `python3 scripts/studio.py call NAME 'JSON参数'` 访问同一任务服务。所有者专用 CLI 按各模块指南执行。只有文档访问时，可以查能力和前置条件。[客户端安装](references/clients.md) · [ChatGPT 私有连接](references/chatgpt.md)
- 新装或升级后首次调用，先用 CLI `doctor` 核对实际服务器版本。仍连到旧版时，优先用已部署新版的 CLI 访问同一任务库。有终端限制时，等客户端刷新连接并复核 `doctor` 后再提交任务。[连接版本检查](references/clients.md#升级后核对正在使用的版本)
- 申请实例前核查已有授权、账号、CPU/GPU、任务安全上限和最长时段。已有明确持续授权时，按授权范围执行，无需再次请示。需要持续留机时核对用户选择的保留时段。留机用所有者 CLI 的 `workspace-start --confirm-start --background`。任务完成、切换窗口、短暂离席都不触发 Skill 侧关机。已有会话先查状态，再按原 ID 续用。用户说关机时停止原会话，核对释放与扣费。保留期间继续计量，预算或时段到期以及 Colab 回收仍可能结束实例。[启动确认与工作会话](references/compute.md#启动确认与工作会话)
- 云任务沿用已授权账号、登记配方和同一预算账本。先用 `balance` 分别读取 Colab 账户余额和当前账本策略下的可调度额度，再用 `estimate` 检查登记配方的任务授权。缺少算力授权时保持 0 CU。公开 SDXL 走官方仓库，私有资源走登记的访问通道。原生 Drive 挂载由所有者显式选择，临时票据通过私有渠道处理。遇到 503 时保存原始错误和清理结果。[预算与释放](references/compute.md) · [Drive 恢复](references/unattended-storage.md)
- 跨窗口交接时保留项目目录或输入位置、当前目标、模块 ID、`job_id`（CLI 云作业为 attempt ID）、最后状态、产物与 SHA-256，以及下一步。将已有项目说明作为项目进度来源。需要视觉验收时打开实际产物。由所有者 CLI 执行的云成果可按指南归档后从 MCP 取回。[归档与取件](references/account-budget.md#godot-任务的授权与结果)
- 验收基础设施时使用最小测试工程。遇到部分通过、仅历史实测或无执行入口的能力，按目录注明限制，继续可用的工序。[验收顺序](references/infrastructure.md)

### Large inputs and private Blender renders in an existing workspace
Use the normal owner CLI, not a separate acceptance script: `python3 scripts/studio.py campaign --state "$STATE" workspace-stage --help` stages a SHA-pinned file; `workspace-blender --help` stages the official archive and packed scene, dispatches the packaged CUDA worker, verifies the PNG and optionally releases the exact T4. For standard invocation, interruption recovery and when **not** to retry, read [Adaptive workspace transfer](references/adaptive-workspace.md). These commands do not allocate an instance or prove a native Drive mount.

查看 `portable evidence` 可核对原生 Drive 同账号记录与跨所有者迁移的实际范围。安装核验可以直接使用本地 CLI。
