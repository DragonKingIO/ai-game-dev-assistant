# 三客户端离线资产验收

2026-12-04，macOS arm64，Studio 0.1.0-preview.1。三个客户端分别使用空项目、独立用户目录和项目级技能链接。每个客户端都实际启动了本地资产脚本。Codex 另完成一次订阅模型发起的工具调用。此次使用 CPU，未提交 Colab 作业、分配 CU 或操作桌面。

| CLI 与实际入口 | 客户端实测 | 无历史订阅模型会话 |
|---|---|---|
| Codex 0.174.0，Homebrew 的 `codex` | `codex exec --ephemeral --skip-git-repo-check -s workspace-write` 产生真实 `command_execution`，退出 0。另用 `codex sandbox` 独立跑通一次。 | 通过。临时 Codex 目录仅带 ChatGPT 会话认证，以新会话启动。首次在 Codex 沙箱内再套一层 Seatbelt 时启动失败，重测使用 Codex 自带沙箱。 |
| Claude Code 2.1.334，Claude 安装数据中的 `claude.app/Contents/MacOS/claude` | 无网络权限的 `claude -p --no-session-persistence` 在 SessionStart 钩子中运行资产脚本。原件、备份和恢复件均落盘。 | 阻塞。隔离配置和原用户范围的只读 `auth status --json` 均返回 `loggedIn: false`，模型步骤返回 `Not logged in · Please run /login`。钩子成功发生在登录错误之前。 |
| Gemini CLI 0.72.0，临时 npm 前缀内的 `@google/gemini-cli` | 临时信任文件仅信任测试项目。`gemini skills list` 显示项目技能 Enabled。在禁止联网的 `gemini mcp list` 中，stdio 启动命令先验收资产，再启动正式 MCP 服务，客户端报告 Connected。 | 阻塞。单独的无历史目录仅引入已有 Google OAuth 凭据。直接连接和继承既有代理两次尝试均返回 `Manual authorization is required but the current session is non-interactive`。未确认刷新失败的根因。 |

Gemini CLI 的软件包在验收前从 npm 下载到外置盘临时目录。订阅推理和 OAuth 验证需要网络。Claude、Gemini 的成功本地验收均在 macOS `sandbox-exec` 拒绝网络的进程内完成。另一次 Gemini 诊断使用无效占位字符串并禁止网络，未使用计费密钥。客户端钩子与 MCP 启动命令是测试夹具，由验收者配置。模型自主选择技能的行为仍待验证。

## 核验资产

三份独立生成的原件与各自的恢复件均为 528 字节。三次检查均得到 1 个网格、1 个图元、1 个三角形。逐份读取 ZIP 确认包含 `asset.glb` 和 `manifest.json`。六份 GLB 的 SHA-256 相同。

```text
1acc4dd88c3fbbde803aaf33fcc651fc0459ab00d2b4437bd6dec43f63897479
```

从空项目按下列步骤复测脚本。将 `skill` 设为相应客户端的安装链接。每次使用新的输出目录，已有同名资产会触发覆盖保护。

```sh
set -eu
skill="$PWD/.agents/skills/ai-game-studio"
python3 -B "$skill/tests/make_fixture.py" sample.glb
python3 -B "$skill/scripts/studio.py" analyze-file sample.glb
python3 -B "$skill/scripts/studio.py" backup-file sample.glb sample.zip
python3 -B "$skill/scripts/studio.py" restore-file sample.zip recovered.glb
cmp sample.glb recovered.glb
shasum -a 256 sample.glb recovered.glb
```

安装器独立回归命令为 `python3 -B tests/test_install.py -v`。覆盖六种项目及用户安装路径、相对链接、重复安装、切换源、移除、冲突与批量预检、并发安装、模板输出。Cursor、OpenCode 和 Copilot 仅验证安装器行为，未运行这三个客户端。
