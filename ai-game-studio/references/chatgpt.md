# ChatGPT 可选适配层与历史验收

本文件描述可选的 ChatGPT 网页适配层。它不属于 AI Game Studio 核心 Stable 门槛。核心用户直接安装 Skill 并运行 CLI，或在本地 AI 客户端中配置可选 stdio MCP。

在 ChatGPT 中将现有私有连接设为 **Server URL + OAuth**，使用 Cloudflare Tunnel 的 HTTPS `/mcp`。源站绑定回环地址，沿用现有的任务状态和 0 CU 保护。[Cloudflare Access Managed OAuth 与具名 Tunnel 配置](cloudflare.md)

## 权限、认证和费用

目标 ChatGPT 工作区需要允许添加、安装和使用自定义 MCP 插件。连接选择 OAuth，访问策略限制为已授权用户，源站再核验 Access JWT。ChatGPT 登录和 Cloudflare Access 身份分别由各自服务处理。[自定义 MCP](https://developers.openai.com/api/docs/guides/custom-mcp-server) · [源站和 OAuth](cloudflare.md)

网页验收使用本地 fixture，Colab 预算为零。工作区资格与 Cloudflare 费用条件按现有账户和部署核对。[Cloudflare 免费范围与条件](cloudflare.md#免费范围)

## ChatGPT 技能上传与打包交接

官方技能结构为独立目录，含 SKILL.md，YAML 头含 name 和 description，可随包提供脚本与参考资料。ChatGPT 帮助列出符合条件的 Business、Enterprise、Healthcare、Edu 用户，具体随工作区设置和开放情况而定。网页入口为 Plugins → Skills → Add → Upload from your computer。工作区可分别控制使用与上传；扫描可能进入 Needs Review 或 Blocked。所查 ChatGPT 帮助页未明确给出 ZIP 大小、成员数量或文件名硬限制。[技能结构](https://learn.chatgpt.com/docs/build-skills) · [ChatGPT 技能与扫描](https://help.openai.com/en/articles/20001066-skills-in-chatgpt)

本项目把技能文件置于单个 ai-game-studio/ 顶层目录。每次验收以实际上传的 ZIP 为准，记录 SHA-256，检查 CRC、唯一技能入口、引用文件和以下打包清单。客户端二进制、真实 profile、凭据和验收报告保存在包外。

- references/chatgpt.md
- configs/chatgpt/private-plugin.example.md
- configs/chatgpt/tunnel-stdio.example.txt

## 部署前须由负责人确认的输入

1. 目标 ChatGPT 工作区、本人角色、Skills 使用及上传权限、私有插件安装及使用权限。需创建或安装时确认授权范围。
2. 现有 Cloudflare HTTPS `/mcp`、允许的登录身份，以及 ChatGPT 为该连接显示的 OAuth 回调。隧道凭据继续由本机所有者保管。[OAuth 回调和白名单](cloudflare.md#managed-oauthdcr-与回调)
3. 确认可查询的 Colab 账号、只读余额查询权限、可写的本地任务目录，以及执行零 CU 的本地 fixture 和交付文件的授权。ChatGPT 和隧道的额外费用条件由相应账户负责人核实。

## 可选的 ChatGPT 独立验收

在目标工作区上传最终 ZIP，记录扫描结果、安装状态和实际选择该技能的新会话。选择已安装的私有插件，在该会话内发现工具，按实际 schema 调用。保存脱敏工作区别名、时间、技能包哈希及各步的工具回执。[连接和测试插件](https://developers.openai.com/plugins/deploy/connect-chatgpt)

| 检查 | 通过条件 |
|---|---|
| 余额 | 调用 balance，核对业务结果 ok、balance_cu、rate_cu_per_hour 和 compute_units_requested；记录真实查询值与时间。provider 不可用时记录失败。 |
| 任务 | estimate 指定 operation 为 fixture，确认零 CU。job_submit 提交一次 fixture，保存 job_id，以同一 ID 查询 job_status 至 succeeded，保存 job_logs。 |
| 文件 | 先用 job_result 的 metadata_only 查询文件摘要。实际取件从 offset 0 开始，逐页解码 data_base64 并按 next_offset 继续。由 ChatGPT 交付可下载的 asset.glb，再独立下载、读取 GLB 头并核对字节数及 SHA-256。 |

仅发现工具、得到路径或收到模型文字摘要时，只记录对应阶段。完整通过需要同一 ChatGPT 会话的余额、任务和文件证据。

### 0 CU 专用连接

Cloudflare 源站的 Streamable HTTP MCP 入口强制拒绝 `operation=cloud`，余额、计划和本地资产任务仍复用同一执行器。需要在本机验收同样的限制时，可给 stdio 启动命令加 `--zero-cu`。同一所有者的各入口使用同一绝对 `STUDIO_JOB_STATE`，可用一个客户端的 `job_id` 在另一个客户端核对状态、备份恢复和文件摘要。网页端按 [私有插件填写模板](../configs/chatgpt/private-plugin.example.md) 连接。
