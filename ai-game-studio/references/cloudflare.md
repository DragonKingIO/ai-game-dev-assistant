# 通过 Cloudflare Access 将自托管 MCP 接入 ChatGPT

ChatGPT 的 **Server URL** 填工具服务的公网 HTTPS 端点，例如 `https://mcp.example.com/mcp`。**Allowed redirect URIs** 填 ChatGPT 管理页显示的 OAuth 回调。这两个地址分属不同站点。下文域名和端口均为示例。2026-12-04 核对官方文档与项目源码；目标工作区的端到端验收仍在进行。[OpenAI 接入说明](https://developers.openai.com/api/docs/guides/custom-mcp-server) · [OpenAI OAuth 说明](https://developers.openai.com/plugins/build/auth)

## 取回文件与 OAuth 重连

在目标工作区新建聊天，点名使用已安装的 `ai-game-studio` 技能，在输入框用 `@` 选中负责人提供的私有连接。可复制 [README 中的示例消息](../README.md#在-chatgpt-新聊天中取回一个模型)。以下各步都使用第一次提交返回的 `job_id`。

| 在聊天里看到什么 | 接下来怎么做 |
|---|---|
| `job_submit` 返回 `ok: true` 和 `job_id` | 保存 ID，让 ChatGPT 调用 `job_status` 查询进度。若任务失败，可用 `job_logs` 查看记录。 |
| `job_status` 返回 `succeeded` | 让 ChatGPT 调用 `job_result` 取回产物。 |
| 已归档云作业的清单列出 PNG | 用同一个 `job_id` 和 `artifact` 文件名请求原始图像。图片能否显示以及能否另存为附件，由实际客户端验收。 |
| `job_result` 返回 `filename`、`bytes`、`sha256` 和 `data_base64` | 这是工具回执。请 ChatGPT 解码文件；若有下一页，用 `next_offset` 作为下一次的 `offset`，逐页解码、顺序拼接，直至 `next_offset` 为 `null`。 |
| 回复中出现文件附件或下载链接 | 点击并保存。下载文件的长度和 SHA-256 应与工具回执一致。若当前聊天无法生成附件，请保留任务 ID，将文件交付记为待完成。 |

**提示重新登录时**，在当前聊天的连接提示或该私有插件的详情页重新连接，用原获准账号完成 Cloudflare Access 登录。返回聊天，选择同一插件，说“用原任务 ID 继续查状态并取回文件”。短期访问令牌通常可以自动刷新；刷新授权过期后，需要本人再次登录。若登录后仍提示无权访问，请负责人核对账号与 Access 策略。[Cloudflare 授权有效期](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/)

## 域名、Tunnel 与源站

1. 准备同一 Cloudflare 账号内由其管理 DNS 的域名、Zero Trust 组织及登录方式。在 Zero Trust → Access controls → Applications 新增 **Self-hosted** 应用，Public hostname 填专用主机名 `mcp.example.com`，覆盖整台主机。建立 Allow 策略，只包含获准的测试者邮箱或身份组。先保存保护策略，再发布路由。[自托管应用](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/self-hosted-public-app/) · [官方架构示例](https://developers.cloudflare.com/reference-architecture/design-guides/identity-gated-edge/)
2. 在 Networking → Tunnels 创建具名 tunnel，按控制台针对宿主系统生成的命令安装并运行 `cloudflared`，确认连接为 Healthy。运行凭据仅交给隧道主机。添加 Published application route，Hostname 填同一个域名，Service 选 HTTP，URL 填受信任的本机 HTTP 入口，例如 `127.0.0.1:8765`。保留请求路径，使公网的 `/mcp` 能到达源站。主机只需向 Cloudflare 建立出站连接。[Tunnel 设置](https://developers.cloudflare.com/tunnel/get-started/) · [发布路由](https://developers.cloudflare.com/tunnel/concepts/routing/)
3. 在路由的源站参数启用 **Protect with Access**，选择本组织的 team name 和该 Access 应用的 Audience（AUD）标签。这样 `cloudflared` 会在转发前校验 `Cf-Access-Jwt-Assertion`。ChatGPT 用 OAuth access token 访问边缘，Cloudflare 负责校验该不透明 token。源站可通过已验证的 Access JWT 识别用户。[源站参数](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/configure-tunnels/origin-parameters/) · [Managed OAuth](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/)

本项目的 Cloudflare 源站通过 `scripts/cloudflare_mcp.py` 复用 HTTP MCP 服务。配置文件只含 hostname、issuer、audience、email 和可选 port，权限 0600。源站校验 Access JWT，并在提交云任务前强制执行 0 CU。macOS 的 `scripts/cloudflare_service.py start --python /absolute/venv/bin/python --cloudflared /absolute/cloudflared` 启动两个专用后台服务。Python 环境需包含 PyJWT[crypto]>=2.10.1,<3。配置目录为 ~/.config/ai-game-studio/cloudflare，放入 origin.json 和 tunnel.token。status 显示 launchd 是否已加载；健康验收还需检查公网 401、OAuth 发现和实际工具调用。stop 只卸载这两个专用后台服务。默认账本与本机执行器共用，在设置 STUDIO_JOB_STATE 时应使用同一绝对路径。

## Managed OAuth、DCR 与回调

1. 编辑上述 Self-hosted 应用，在 **Advanced settings → Managed OAuth** 打开开关并保存。启用 Dynamic Client Registration（DCR）。API 中对应 `oauth_configuration.enabled` 和 `oauth_configuration.dynamic_client_registration.enabled`。ChatGPT 使用 HTTPS 回调，localhost 和 loopback 的通配选项均可关闭。[Cloudflare 设置与 API 字段](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/)
2. 在 ChatGPT 网页 Plugins → Add custom MCP server 中，Connection 选 **Server URL**，输入公网 `/mcp` 地址，Authentication 选 **OAuth**。使用 DCR 时留空静态 Client ID 和 Client Secret，在提供注册方式选择时选 DCR。ChatGPT 从发现文档读取 `registration_endpoint`，为此连接注册一次并复用其 client ID。隧道 token 和本机 Bearer 都不填入表单。[添加自定义 MCP](https://developers.openai.com/api/docs/guides/custom-mcp-server) · [注册方式](https://developers.openai.com/plugins/build/auth)
3. 在 ChatGPT 的 MCP 连接管理页复制**该连接显示的完整生产回调**，粘贴到 Access 的 **Allowed redirect URIs**（API 字段 `dynamic_client_registration.allowed_uris`），保存后再完成关联。常见形式为 `https://chatgpt.com/connector/oauth/{callback_id}`，其中 ID 来自实际连接。若授权元数据的 issuer 与受保护资源声明一致、授权服务器满足 RFC 9207 的 issuer 识别要求，ChatGPT 可使用 `https://chatgpt.com/connector_platform_oauth_redirect`；部分旧连接也沿用此地址。只放行实际显示的精确 URI。[回调选择规则](https://developers.openai.com/plugins/build/auth) · [Access 回调白名单](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/)

## 免费范围

| 项目 | 公开限制及影响 |
|---|---|
| Zero Trust Free | 包含最多 50 名用户。Free 的 Access 日志保留 24 小时，验收应及时保存脱敏回执。[免费席位](https://developers.cloudflare.com/changelog/post/2026-11-25-activate-pay-as-you-go-cli-mcp/) · [日志保留表](https://developers.cloudflare.com/cloudflare-one/insights/logs/) |
| Quick Tunnel | 临时随机域名，每条隧道上限 200 个在途请求，无可用性保证，也不支持 SSE。上文配置使用具名 tunnel 和稳定域名。[Quick Tunnel 限制](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/) |
| 总费用 | 官方 Managed OAuth 指南列出配置条件，未单列每次 DCR 或 OAuth 请求价格。50 个免费席位不能推导出域名、主机、ChatGPT 工作区或 Colab 免费。确认目标账号所选计划和工作区插件权限；本地 fixture 消耗 0 CU。[Managed OAuth](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/) · [ChatGPT 工作区要求](https://developers.openai.com/api/docs/guides/custom-mcp-server) |

## 如何验收

- **发现。** 向公网 `/mcp` 发起未认证的 MCP 初始化 POST。预期 HTTP 401，`WWW-Authenticate` 指向受保护资源元数据。按响应给出的 URL 获取 JSON，检查 `resource`、`authorization_servers`，再检查授权服务器的 `issuer`、授权端点、token 端点、DCR 注册端点和 PKCE `S256`。若出现 302 登录网页，先核对应用主机名及 Managed OAuth 开关。[Cloudflare 发现流程](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/) · [OpenAI 发现要求](https://developers.openai.com/plugins/build/auth)
- **身份。** 从 ChatGPT 开始关联，获准用户应完成登录并成功列出工具。未获准用户应在 Access 策略处被拒。注册报回调错误时，逐字比对当前连接回调与白名单；登录后才发生的 401/403 则分别检查 Access 日志、Tunnel 的 AUD 和源站鉴权。[OpenAI 排障](https://developers.openai.com/plugins/deploy/troubleshooting)
- **交付。** 在同一会话提交一次 fixture，按同一个 job_id 查询至成功，从 ChatGPT 下载恢复后的 GLB，独立核对字节数与 SHA-256。只记录脱敏结果，保留认证、工具发现和文件验收各自的状态。[项目验收步骤](chatgpt.md)

检查任务完成后，把 inspect 的 job_id 交给 job_result。服务返回原检查 JSON、PNG 字节回执和 MCP 图片内容。可让 ChatGPT 将 PNG 与恢复后的 GLB 分别作为可下载附件交付，并核对回执中的 SHA-256。PNG 是对该 GLB 实际三角形的正交投影，适用于受支持的小型静态网格。
