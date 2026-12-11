# AI 游戏开发助手 · 用自然语言调用 Google Colab、Blender 和游戏引擎

[English](README.md) · [中文快速入门](ai-game-studio/references/quickstart.zh-CN.md) · [能力矩阵](ai-game-studio/references/acceptance-matrix.zh-CN.md) · [实测数据](ai-game-studio/references/portable-evidence.json)

**AI 游戏开发助手（AI Game Dev Assistant）** 是一套供 AI 编程助手调用的游戏开发技能和命令行工具。你可以让助手在本机生成音效，用自己的 Google Colab GPU 渲染 Blender 场景，或从授权的 Google Drive 恢复游戏开发环境。

本仓库沿用 AI Game Studio 1.0.0 的技能名 `ai-game-studio`。只要助手能读取 [SKILL.md](ai-game-studio/SKILL.md) 并执行终端命令，就可以使用。MCP 可选。

## 第一次使用，先听一个音效

在 macOS 或 Linux 上安装 Python 3.12 或更新版本，使用有仓库读取权限的 GitHub 账号克隆项目。系统默认 Python 较旧时，入口会查找兼容的已安装版本。

```sh
git clone https://github.com/DragonKingIO/ai-game-dev-assistant.git
cd ai-game-dev-assistant/ai-game-studio
python3 scripts/studio.py --version
python3 scripts/studio.py game-audio --preset pickup --output pickup.wav
python3 scripts/studio.py plan blender-render
```

打开 `pickup.wav`，你会听到一段 0.46 秒的游戏拾取音效。再次生成时请换一个文件名。最后一条命令只输出 Blender 渲染计划。整个示例无需账号或模型密钥，消耗 **0 CU**。

## 怎么让 Codex、Antigravity 或 OpenCode 调用？

让助手先读取 [SKILL.md](ai-game-studio/SKILL.md)。在项目里可以这样说。

> 用 ai-game-studio 检查这个打包好的 .blend 文件能否用 Colab T4 渲染。告诉我还缺哪些资源，先给出计划，不要启动实例。

要让助手在项目中发现技能，可在上面的技能目录中运行以下命令。将路径换成已有项目目录，保留安装链接所指向的源码目录。

```sh
python3 install.py install --client codex --project "/你的项目目录"
```

其他客户端可将 `codex` 换成 `antigravity`、`opencode`、`claude`、`gemini`、`cursor` 或 `copilot`。全新 Codex 会话已实际完成本地音效和 Colab CPU 语音任务。其他客户端的支持范围见[安装说明](ai-game-studio/references/clients.md)和[能力矩阵](ai-game-studio/references/acceptance-matrix.zh-CN.md)。

## 哪些工作可以交给它？

| 任务 | 入口和限制 |
| --- | --- |
| 制作拾取、脚步、按钮音效和短循环配乐 | [本地生成 WAV](ai-game-studio/references/game-audio.md)，无需 GPU。 |
| 渲染 Blender 场景 | [传输与渲染](ai-game-studio/references/adaptive-workspace.md)。独立执行器已在 T4 输出 PNG，整合后的传输入口单列离线验证。 |
| 生成图像和三维模型 | 参考 [SDXL、TripoSR、TRELLIS 等配方](ai-game-studio/references/capabilities.md)，按输入、显存和模型许可选择。 |
| 构建与运行游戏工程 | [Godot 和网页引擎](ai-game-studio/README.md)。Three.js、Babylon.js 和 Phaser 使用固定 WebGL 验收场景。 |
| 调用 Unreal Engine 5 | [UE5 分阶段执行](ai-game-studio/references/unreal.md)。Vulkan、蓝图、PIE、C++ 和 Linux 打包实测使用固定的 UE 5.8.4 私有工程。仓库不含引擎和该工程，其他工程需要适配。 |
| 恢复资源、核对副本 | [Drive 资源管理](ai-game-studio/references/portable.md)。跨所有者复制、去重和独立恢复仅验证了获准共享的 111 字节文件。 |

## 新实例恢复要多久？

在一台全新 Colab T4 上，39.82 GB 的引擎归档和基线工程恢复用时 **1,656.645 秒**，另行恢复约 200 MB 的开发缓存用时 **15.625 秒**。首次无改动构建耗时 **5.88 秒**，编译和链接次数均为零。修改一个 C++ 文件后，编译一次、链接一次，用时 **12.14 秒**。这是相同硬件环境的一次实测。[查看测量范围](ai-game-studio/references/release-v1.zh-CN.md)

## 谁提供 GPU 和模型？

云任务使用你自己授权的账号和算力，可能产生 CU 消耗。多账号适配器依赖 macOS 钥匙串，检查 `google-colab-cli==0.8.0` 和 `keyring==25.7.0`。启动前核对账号、硬件、预算和租约，完成后保存成果、校验摘要并确认释放本任务实例。[账号与预算说明](ai-game-studio/references/account-budget.md)

仓库不含账号、私有工程、引擎、权重和算力额度。请把授权链接、令牌、账本及原始日志保留在本机私有目录。[第三方许可](ai-game-studio/references/realesrgan-license.md)

## 许可

原创代码与文档采用 [MIT 许可证](LICENSE)。适配的 Real-ESRGAN 组件保留 [BSD 3-Clause 许可声明](ai-game-studio/references/realesrgan-license.md)。引擎、模型权重和云服务分别遵循各自的使用条款。
