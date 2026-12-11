# 客户端安装

## 核心安装原则

客户端安装的核心结果是一份可读取的 Skill 目录和一个可执行 CLI。MCP 配置是可选的。ChatGPT 网页插件、Cloudflare Tunnel 和网页 OAuth 不属于核心安装步骤。

解压后先执行以下命令，确认任何支持终端的 AI 都可以使用同一份技能。

```sh
python3 scripts/studio.py --version
python3 scripts/studio.py doctor
python3 scripts/studio.py capabilities
python3 scripts/studio.py plan asset-check
```
## 项目链接

在 macOS 或 Linux 上安装 Python 3.12 或更新版本。解压后保留整份技能目录，选择一个已存在的项目目录，从技能根目录执行以下命令。

```sh
python3 install.py install --client codex --project /path/to/game
python3 install.py install --client claude --client gemini --project /path/to/game
```

安装器在下列目录创建名为 `ai-game-studio` 的相对符号链接。项目根目录默认是当前工作目录。安装到用户范围时显式传入 `--home "$HOME"`。用 `--home /path/to/temp-home` 可以验证用户安装而不写入个人配置。

| 参数 | 相对于项目根目录 | 相对于用户根目录 |
|---|---|---|
| antigravity | .agents/skills | .gemini/config/skills |
| codex | .agents/skills | .agents/skills |
| claude | .claude/skills | .claude/skills |
| gemini | .gemini/skills | .gemini/skills |
| cursor | .cursor/skills | .cursor/skills |
| opencode | .opencode/skills | .config/opencode/skills |
| copilot | .github/skills | .copilot/skills |

重复相同安装会返回 `unchanged`。要切换到新版，先解压到新位置，再运行以下命令。移除时使用原来选择的范围和根目录。

```sh
python3 install.py upgrade --source /path/to/new/ai-game-studio --client codex --project /path/to/game
python3 install.py uninstall --client codex --project /path/to/game
```

`--client all` 处理表中的七个入口。安装器在根目录的 `.ai-game-studio-installer/` 记录它管理的链接。遇到他人已建的同名目录、文件或改指其他目标的链接时，命令退出并打印冲突路径。移除仅处理账本中登记的链接，保留技能源文件。Codex 和 Antigravity 共用项目链接。分开卸载时，最后一个登记的客户端释放链接。两者都已安装时，升级需同时指定两者。若分开移动技能源和项目，重新指定 `--source` 执行升级。

## 指定脚本或接入 MCP

在新会话里要求客户端读取项目链接中的 `SKILL.md`，从该链接执行 `python3 <技能目录>/scripts/studio.py capabilities`。Gemini CLI 的 `gemini skills list` 可以检查受信任项目中发现的技能及路径。对于只提供终端的 Agent，也可直接提供解压目录的绝对路径。

需要 stdio MCP 时，先输出该客户端的配置片段。将其中的 `<SKILL_ROOT>` 换成实际绝对路径，再将服务条目合并到客户端配置中。Codex 输出 TOML，其余客户端输出 JSON。安装和模板命令均保留已有的 MCP 配置。

```sh
python3 install.py template --client codex
python3 install.py template --client gemini
```

[三个 CLI 的实测入口与阻塞](../client-tests.md) · [MCP 工具与请求格式](mcp.md)

## Gemini CLI 与 Antigravity

Google 自 2026 年 6 月 18 日停止为个人免费版、Google AI Pro 和 Ultra 提供旧 Gemini CLI 的模型服务，个人账号使用已验证的 Antigravity CLI 接入同一份 Skill。有合法 Gemini Code Assist Standard 或 Enterprise 等既有授权的环境可以继续使用 Gemini CLI 的安装兼容入口。[Google 服务迁移公告](https://developers.googleblog.com/an-important-update-transitioning-gemini-cli-to-antigravity-cli/)

旧 Gemini CLI 的 MCP 配置在项目或用户的 `.gemini/settings.json`。项目需处于受信任状态，使用下列命令检查技能和连接。Streamable HTTP 字段为 `httpUrl`，Antigravity 的对应字段为 `serverUrl`。两个模板均指向已有服务，沿用其认证配置。[Gemini CLI MCP 配置](https://geminicli.com/docs/tools/mcp-server/#configuration-properties) · [Antigravity 配置迁移](https://antigravity.google/docs/cli/gcli-migration/)

```sh
python3 install.py template --client gemini --http-url https://example.org/mcp
gemini skills list
gemini mcp list
```

## 升级后核对正在使用的版本

连接中的 MCP 进程可能在升级安装路径后仍运行原版。先用 MCP `doctor` 查看返回的 `version`，与已安装的技能版本对照。具备终端权限时，从已部署的技能目录执行 `python3 scripts/studio.py doctor`。需要立即继续原任务时，用新版 CLI 的 `call job_status` 或 `call job_result`，保留原来的 `job_id` 和任务状态目录。正式云调度继续通过同一账本和启动确认。

客户端显示旧版本时，使用客户端支持的连接刷新，并用 `doctor` 复查。Codex App Server 的 `config/mcpServer/reload` 可从磁盘重读 MCP 配置。已在隔离 App Server 验证同一会话从旧版切到新版，并在新会话读取新版计划。[Codex App Server 的重载接口](https://developers.openai.com/codex/app-server)

## Cursor CLI

在项目目录使用 `python3 /path/to/ai-game-studio/install.py install --client cursor` 安装。合并模板到项目的 `.cursor/mcp.json`，再用作者已授权的 Cursor 命令读取工具目录。

```sh
python3 /path/to/ai-game-studio/install.py template --client cursor
python3 /path/to/ai-game-studio/install.py template --client cursor --http-url https://example.org/mcp
cursor-agent mcp list
cursor-agent mcp list-tools ai-game-studio
```

Cursor 的 HTTP 配置字段是 `url`。认证沿用目标服务的合法流程。真实 Cursor CLI 已在独立目录验证 stdio 和有认证的回环 Streamable HTTP 工具发现。交互模型主动调用和公网 OAuth 仍需各自的客户端回执。[Cursor 的项目 MCP 格式](https://cursor.com/guides/coding-agent-mcp)

## Google Antigravity CLI

从解压目录执行下列命令。在项目目录启动新的 `agy` 会话，直接描述游戏制作任务即可触发技能发现。全局安装可用 `--home /path/to/temp-home` 验证。安装器使用 Antigravity App、IDE 和 CLI 共用的全局技能目录。[Google 官方技能路径](https://antigravity.google/docs/skills)

```sh
python3 install.py install --client antigravity --project /path/to/game
python3 install.py template --client antigravity
python3 install.py template --client antigravity --http-url https://example.org/mcp
```

项目 MCP 配置位于 `.agents/mcp_config.json`，用户配置位于 `~/.gemini/config/mcp_config.json`。默认模板的 `command` 和 `args` 启动包内 stdio 服务。HTTP 模板的 `serverUrl` 应指向已部署的 Streamable HTTP MCP 服务，按需在同一服务条目加入 `headers`。模板只输出 JSON，合并时保留现有服务条目。[Google 官方 MCP 配置](https://antigravity.google/docs/cli/mcp/)

在开启终端沙箱的新 Antigravity 项目中，先把 `skill.zip` 解压到该项目内的目录，再从本项目内的解包位置执行上述安装。项目技能链接的实际目标也需要在工作区或已有授权的路径内。验收中，工作区外的解包目标曾被 `cat` 和 `read_file` 拒绝。遇到当前客户端明确拒绝的路径，要保留错误并等待所有者决定是否授权。[Antigravity CLI 沙箱](https://antigravity.google/docs/sandbox?tab=cli)

Codex 非交互验收保持本机 shell 只读。若 `approval_policy="never"` 且未预设工具许可，客户端会返回 MCP tool call requires approval。可在临时验收配置的 `mcp_servers.ai-game-studio.tools.<工具名>` 设置 `approval_mode="approve"`，仅针对所有者授权的零 CU 操作。这次验收使用未登记任何云配方的独立任务状态目录。保留生产客户端原有审批设置。[Codex MCP 配置](https://developers.openai.com/codex/mcp)
