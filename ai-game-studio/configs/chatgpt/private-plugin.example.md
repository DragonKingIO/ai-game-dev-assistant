# ChatGPT 私有插件填写模板

在目标工作空间的 Plugins → Add → Add custom MCP server 填写。先完成 Cloudflare Access 策略与源站身份验证，使用实际部署的域名。

| 字段 | 值 |
|---|---|
| Name | AI Game Studio |
| Connection | Server URL |
| Server URL | https://已部署的专用子域名/mcp |
| Authentication | OAuth |
| Access | 仅所有者，源站再次检查 Access 签名、受众和允许的身份 |

通过新对话实际读取余额、提交 GLB 检查、备份与恢复任务，以回传字节、任务 ID 与摘要验收。[Cloudflare 部署](../../references/cloudflare.md)
