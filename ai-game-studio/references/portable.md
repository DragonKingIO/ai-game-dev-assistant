# AI Game Studio · Portable Skill / CLI
1.0.0 Stable 可在本地解包使用。支持读取 Skill 并执行 CLI 的 AI 可沿用本机已经登记的账号、资源与任务状态。 [能力矩阵](acceptance-matrix.zh-CN.md)

## 离线开始
1. 使用可信分发方另行提供的 SHA-256 校验 `skill.zip`，解压到项目内一个持久、新建的目录。不要移动或删除安装链接指向的技能目录。
2. 在 `ai-game-studio/` 中运行：
   ```sh
   python3 scripts/studio.py --version
   python3 scripts/studio.py portable describe
   python3 scripts/studio.py portable evidence
   python3 scripts/studio.py plan asset-check
   python3 scripts/studio.py tools
   ```
   后四条输出 JSON；不连模型、不用 CU。不清楚该做什么，先 `plan`，不要先 `run cloud`。
3. 生成一个本地可交付的游戏音效：
   ```sh
   python3 scripts/studio.py game-audio --preset pickup --output pickup.wav
   ```
   选一个尚不存在的输出文件。高级入口保留原有授权及预算控制；不要为了试玩调起收费服务。

## 选择调用方式
| 办法 | 操作（终端位于技能根目录） | 能证明什么 |
|---|---|---|
| 任意可调用终端的 AI | 让它读取 `SKILL.md` 并调用上面同一 CLI。没有自动发现机制也可用。 | CLI 契约与数据格式。 |
| Codex | `python3 install.py install --client codex --project "/path/to/project"`，生成 `.agents/skills/ai-game-studio/SKILL.md` 入口。 | 全新 Codex 会话已通过此入口生成本地游戏音效和 Colab CPU 语音。 |
| Gemini CLI | `--client gemini`，生成 `.gemini/skills/ai-game-studio/SKILL.md`。Gemini 也识别同级 `.agents/skills`；按其文档，同一范围的共享别名优先。 | 针对 Google 的 Gemini CLI；不是所有 Google 产品，也不是模型已加载。 |
| Claude Code | `--client claude`，生成 `.claude/skills/ai-game-studio/SKILL.md`。 | Claude Code 项目发现布局；无需给本工具 Claude API Key。 |
| 其他客户端 | 安装器另有 `cursor`、`opencode`、`copilot` 与 `antigravity` 目录适配；不依赖这些产品即可直接调用 CLI。 | 仅验证安装/清理和入口调用，不代表对应厂商背书或在线模型运行过。 |
| 可选 MCP | 通过你自己的 MCP 客户端启动 `python3 /absolute/path/to/ai-game-studio/scripts/mcp_server.py`，使用默认 stdio；或用 `python3 install.py template --client claude` 打印模板，手工替换占位符。 | 不需要外网监听或隧道；不自动修改任何客户端配置。 |

安装器仅写入你显式指定的项目或 home。卸载使用相同范围的 `python3 install.py uninstall --client gemini --project "/path/to/project"`（按需替换客户端）。支持 POSIX 文件链接/锁；普通命令行集成不等同 Windows 原生安装支持。完整流程需要 Python 3.12+，入口脚本会自动选择已安装的兼容解释器；UE 证据 PNG 在没有 Pillow 时用标准库解码校验；Blender、引擎、Drive 与 Colab 仅对应各自可选工序。应用本身的沙盒和用户权限始终适用。官方发现说明：[OpenAI Skills](https://developers.openai.com/plugins/concepts/skills)、[Gemini CLI Skills](https://geminicli.com/docs/cli/skills/)、[Claude Code Skills](https://code.claude.com/docs/en/skills)。

## 离线检查与准备
- `portable review-plan --frames 48 --fps 24 --cuts 1 --motion 0 1` 根据剪辑表返回每镜首中尾、切点两侧和动作区间。仅生成选帧清单，后续由助手[实际查看并对照](quality.md#创作和审片)。
- `portable blender-source --parts-dir /path/to/parts`：只检验四段大小与 SHA；仅有分段而未确认挂载完整对象时，JSON 为部分通过，退出码 2，不代表运行时可读或 GPU 渲染。已挂载 Drive 时可显式指定 `--drive-root` 以及相对 MyDrive 的 `--vault-relative`。
- `portable blender-join --parts DIR --out NEW.tar.xz`：先核对四段和总摘要，再写不覆盖的本地结果；可选 `--extract-to NEWDIR` 使用安全解包过滤（Python 3.12+）。不启动 Blender 或申请 GPU。
- `portable ue-validate --help`：离线核对 render、editor、pie、compile、package、recovery 证据。新租约恢复必须传入从可信发行记录获得的 `--candidate-sha256`，不能用相同待验数据自证。成功仅说明内容门槛匹配，并非云端部署认证。
- `portable ue-payload --bundle /path/to/skill.zip --bundle-sha256 TRUSTED_HASH WORKSPACE_ID cold --project-archive MY_PROJECT_PATH`：只向 stdout 产生 Python worker payload 文本，不执行。仅支持已审查的 UE 5.8.4 worker 与固定项目/地图；读取未来阶段仍需合法引擎及实际授权。不要把 payload 文本当成部署成功回执。
- `portable drive-plan METADATA.json`：依据调用方提供的脱敏元数据离线检查是否跨所有者、目标可写且去重清单完整。不会登录、复制、改权限或声称已完成真实迁移。输入字段见同包 `scripts/migration_plan.py` 的 `evaluate` 与 `tests/test_portable_migration.py` 的虚构示例；不要把真实所有者/对象 ID 写入分发包。
- 查看 `portable evidence`，核对当前验收结果和各历史版本的实测范围。个人账号、Drive 对象 ID、私有工件和平台令牌保存在私有环境。

## 在已授权的 Drive 资源库间迁移

使用目标所有者已登录的 Google Drive 工具或官方 Drive API。先确认源文件允许复制和下载，目标是可写的私有目录。查询目标目录中的完整 SHA-256 命名空间，并完成分页。将真实元数据交给 `portable drive-plan`。

- 返回 `copy_once_then_reinspect` 时，调用一次 Google `files.copy`，再读取新对象的所有者、父目录、字节数和摘要。
- 返回 `reuse_same_object_then_refetch` 时，按返回的目标文件 ID 重新下载。用 `--restored-bytes` 复核独立下载文件的完整摘要。

验收覆盖两个所有者之间的私有小文件。软件和工程归档仍须核对各自的权限、下载方式、容量和摘要。

可复用给任意助手的提示：**“读取这个项目的 AI Game Studio SKILL.md，先用 portable describe 和 plan 确认入口；只做本地零 CU 的步骤，把结果文件和 SHA-256 告诉我。涉及权限、上传或收费时先停下。”**
