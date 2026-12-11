# AI Game Studio 中文快速入门

## 安装与发现能力

在 macOS 或 Linux 上解压 `skill.zip`，进入解压后的 `ai-game-studio` 目录。需要 Python 3.12+（入口脚本会自动选择已安装的兼容版本），使用 Colab 时沿用官方 Colab CLI 的 Python 环境与本机合法授权。

```sh
python3 install.py install --client codex --client antigravity --project /path/to/project
python3 scripts/studio.py doctor
python3 scripts/studio.py capabilities
python3 scripts/studio.py plan blender-render
```

Codex 和 Antigravity 可共享一个项目链接。用 `--client claude`、`--client gemini`、`--client cursor` 或 `--client opencode` 选其他客户端。支持读取文件并运行终端的 AI 也可直接读取解压目录中的 `SKILL.md`。MCP 为可选适配。

在新 AI 会话里说「用 AI Game Studio 查看现有能力，检查这个 GLB，备份后恢复并验证 SHA-256」。做云端任务时可说「用已授权的算力账号 B 跑 Blender OptiX，复用已校验资源，返回 PNG 和耗时，做完释放实例」。有任务 ID 时可交给新会话继续取件。

## 账号、资源库和运行状态

用 `account-list` 核验已授权账号，通过 `profiles select --compute ALIAS` 切换默认值，也可在单次 `campaign run` 指定 `--account ALIAS`。新任务使用新选择，续跑沿用原租约及原账号。通过 `campaign status --account ALIAS` 查正式账本和所选账号余额。可用额度取决于登记的授权策略、余额安全预留、硬件与任务时限。

Drive 输入和输出账号独立配置。通过 `profiles select --input INPUT --output OUTPUT` 指定现有资源库。可访问的 POSIX 资源库支持以 SHA-256 去重迁移、回读校验和切换。跨所有者 Drive 写入需要已获授权的私有目标。大型模型和引擎保存在合法的外部资源库。新云实例优先恢复已校验的缓存。停机后的 Colab 实例需要用持久归档重新恢复。

工作会话可凭原 ID 查询、执行、取件和关机。申请时根据任务计划设置留机时段，空闲期间继续计量。供应商的闲置回收和最长运行限制仍适用。云作业失败后先核对原租约和释放回执。

## 升级、回滚与卸载

```sh
python3 install.py upgrade --client codex --client antigravity --project /path/to/project --source /path/to/updated/ai-game-studio
python3 install.py upgrade --client codex --client antigravity --project /path/to/project --source /path/to/previous/ai-game-studio
python3 install.py uninstall --client codex --client antigravity --project /path/to/project
```

先结清当前云作业。升级与回滚只切换技能目录，安装器管理自己的链接。账本策略、任务记录与账号配置仍在本机私有目录。旧版回退后可查阅既有任务。余额策略调度需使用支持该策略的版本。

[安装细节](clients.md) · [账号授权与账本](account-budget.md) · [资源库迁移](unattended-storage.md) · [工作会话与释放](compute.md) · [能力及运行条件](capabilities.md)
