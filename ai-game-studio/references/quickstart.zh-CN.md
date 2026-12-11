# AI Game Studio 中文快速入门

## 1. 校验并解包

使用一起交付的 SHA-256 校验安装包，再解压到项目内一个长期保留的新目录。macOS 可用 `shasum -a 256 <安装包>`，Linux 可用 `sha256sum <安装包>`。需要 Python 3.12 或更新版本。系统 `python3` 较旧时，入口脚本会自动改用已安装的 3.12+；找不到时返回安装提示（退出码 3），也可以用 `STUDIO_PYTHON` 指定。以下命令在解压后的 `ai-game-studio/` 下运行。

```sh
python3 scripts/studio.py --version
python3 scripts/studio.py portable describe
python3 scripts/studio.py portable evidence
python3 scripts/studio.py plan asset-check
```

先跑这些本地命令确认入口和版本；它们不会申请 Colab 或启动厂商模型。离线试用可执行：

```sh
python3 scripts/studio.py game-audio --preset pickup --output pickup.wav
```

输出路径应是新的。把 `SKILL.md` 给能调用终端的 AI，它可用同一 CLI；不需要 AI 厂商插件。

## 2. 可选：放入客户端的项目技能目录

```sh
python3 install.py install --client codex --project "/path/to/project"
```

把 `codex` 换成 `claude` 或 `gemini` 即可安装对应布局。使用相同参数和 `uninstall` 撤销安装。不要删除链接指向的技能目录。验证过的是目录布局和其中的 CLI，不等于运行了各厂商 AI，也不是公开上架。

## 3. 云端与资产的使用边界

先运行目标命令的 `--help`。仅使用你已经授权的 Colab、Drive 与 Epic 内容。不要把账号凭据、私有链接或临时签名放进命令示例或发给其他 AI。先确认本次任务的账号、租约归属和可用余额，禁止自动充值或购买服务。不要把本地准备命令、离线校验或历史证据当作当前云端成功。

使用随包的能力矩阵区分冻结历史实测、独立执行器真实实测、新包离线回归，以及尚缺条件的云端验收。

## 4. 用标准入口执行 Blender

对已授权且正在监管的 T4 租约，只用包内 CLI；不必再单独运行 V2 验收脚本。先用 `--help` 查参数和释放选项：

```sh
python3 scripts/studio.py campaign --state "$STATE" workspace-stage --help
python3 scripts/studio.py campaign --state "$STATE" workspace-blender --help
```

实际示例、同一租约重试规则和停止步骤见 [自适应传输说明](adaptive-workspace.md)。上代 RC4 验证的是该入口的离线行为，独立 V2 才是早前真正的 T4 渲染。

## 5. 调用 UE5 并查看验收结果

可以直接告诉 AI「使用 AI Game Studio，从已授权的私有 Drive 恢复 UE5 验收工程，继续现有工作区里的渲染阶段，保存图片和日志」。标准入口、续跑和独立取件步骤见 [UE5 分阶段执行](unreal.md#ue5-分阶段执行)。

- `portable evidence` 可离线查看证据。RC6 已在真实 L4 上验证私有引擎恢复、硬件 Vulkan 编辑器、编辑器控制、PIE、C++ 增量和 Linux 打包。
- 已从私有 Drive 在新 T4 实例恢复 Linux 构建包，校验后用 Vulkan 独立运行。全新 Codex 项目已通过自然语言调用标准 CLI，完成本地音效和 Colab CPU 语音生成。
- T4 已验证 Blueprint 完整往返、两档 NVIDIA Vulkan 编辑器画面，以及新实例从私有 Drive 恢复开发缓存后的无改动构建和单文件增量构建。跨所有者 Drive 小文件已验证复制、去重及独立恢复。 [能力矩阵](acceptance-matrix.zh-CN.md)
- 更新时解包到新目录并执行 `install.py upgrade --source 目录 --client codex --project 项目目录`。回滚时使用同一命令指向之前保留的解包目录。卸载使用 `install.py uninstall --client codex --project 项目目录`。 [客户端说明](clients.md)

选择算力账号、切换资源库及工作会话操作见 [账号和资源库](quickstart-zh.md#账号资源库和运行状态)。已有工作会话沿用原账号和租约。合法共享的 Drive 文件可按 [跨所有者迁移流程](portable.md#在已授权的-drive-资源库间迁移) 从目标账号复制、去重和独立恢复。
