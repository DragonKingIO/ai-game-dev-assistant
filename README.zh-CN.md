# AI 游戏开发助手 · AI Game Dev Assistant

[English](README.md) · [安装](#怎么安装到自己的游戏项目) · [角色绑骨](ai-game-studio/references/rig.md) · [可复现的小样](examples/lingxiao/README.zh-CN.md) · [SKILL.md](ai-game-studio/SKILL.md)

**用自然语言让编程助手处理 3D 角色、制作音效、调用 Blender 和 Google Colab GPU。** AI 游戏开发助手是一套 Agent Skill 和 Python CLI。用 Codex、Antigravity、Claude Code 或其他能读文件、运行命令的助手就可以开始。MCP 可选。

![《凌霄》落剑后，人物负手穿过水面与红枫](examples/cloud/Sky-Rider.jpg)

**「站稳了再背手，看起来要毫不费力。」** 这是我们给《凌霄》的动作反馈。在 Codex 里，我们用 GPT-6.3 Astra 调整了动作，检查了 804 帧中左手与对侧护腕的穿插，并通过 Skill 调用云端 GPU 渲染。通用工具负责 23 关节身体绑定与动作重定向，本片另外复用了角色已有的手指骨骼。

| [家山入夜 · 承启楼](examples/cloud/Home-Lights.jpg) | [入塔听风 · 应县木塔](examples/cloud/Inside-the-Pagoda.jpg) |
| --- | --- |
| ![承启楼内院木廊](examples/cloud/Home-Lights.jpg) | ![从塔内退到远景](examples/cloud/Inside-the-Pagoda.jpg) |
| 24 秒，从门洞穿进内院，绕过木廊再看四环。 | 36 秒，从檐铃进入塔心，掠过莲座后退到远景。 |

三张图取自云端成片。两部建筑短片用 Blender Cycles 制作，取材于真实建筑，细部含艺术推演。三部片均使用专门的场景和镜头脚本，源码仓库提供可复用工具，私有角色和制作工程未随附。

想先试试？[打开早期 24 秒本地样片](examples/lingxiao/lingxiao.mp4)，用随附的[山塔模型](examples/lingxiao/pagoda.glb)复现 Blender 格式转换和三层音效。这个示例与上面的云端影片分开制作。

## 第一次用，直接把这段话交给 AI

在 **macOS 或 Linux** 上准备 Git 和 Python 3.12 或更高版本。下载项目，用 AI 编程工具打开仓库目录。

```sh
git clone https://github.com/DragonKingIO/ai-game-dev-assistant.git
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

## 我能让 AI 帮我做什么？

| 你可以这样说 | 能拿到什么 | 需要准备 |
| --- | --- | --- |
| 「给这个 A 姿角色绑骨，套用另一段 GLB 动作。」 | [带动画的 GLB，另可生成 Rigify 静态控制工程](ai-game-studio/references/rig.md) | 单人网格、兼容的动作源、NumPy 和 SciPy。控制工程另需 Blender |
| 「给解谜场景做脚步、拾取提示和一段循环配乐。」 | [本地 WAV 文件](ai-game-studio/references/game-audio.md) | Python，使用程序合成预设 |
| 「把这座塔从 GLB 转成 glTF，检查网格。」 | [模型 ZIP 和几何回执](examples/lingxiao/README.zh-CN.md) | 终端能找到 Blender |
| 「先评估这个 Blender 场景能否用 T4 渲染，不要开机。」 | [渲染计划](ai-game-studio/references/adaptive-workspace.md)，实际授权执行后可取回 PNG | 依赖已打包且有活动相机的场景、可用算力 |
| 「我有一张素材图，哪种模型能把它转成三维网格？」 | [TripoSR 和 TRELLIS 的输入与输出要求](ai-game-studio/references/capabilities.md)，生成图片可查 SDXL | 按模型准备显存、权重和许可 |
| 「检查这个 Godot 项目或网页场景怎么构建。」 | [Godot 构建与网页测试路径](ai-game-studio/README.md)，涵盖 Three.js、Babylon.js、Phaser | 兼容工程、导出模板或构建工具 |
| 「接着上次授权的 UE5 工作区做，先取回已完成的成果。」 | [UE5 分阶段操作](ai-game-studio/references/unreal.md)和各阶段回执 | 实测使用指定 UE 5.8.4 私有工程，其他工程需要适配 |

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
