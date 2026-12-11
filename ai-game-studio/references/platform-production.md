# 小游戏平台生产适配与独立复验

2026-12-04。本轮新增一个本地构建入口，将已构建的微信小游戏 ZIP 转成 TapTap 小游戏 ZIP。用原生微信、Cocos runtime 和 LayaAir 三个实际工程包跑通转换。TapTap 客户端启动、画面及真机触摸仍待验收。下文 `原/` 表示相邻工程 `ue5-colab-feasibility/stage2/`；`回执/` 表示本轮工作区包外目录 `tmp/platform-p2-Wla6Pt73/`。

## 可执行入口

从技能根目录运行。输入是所有者信任的**已导出**微信工程 ZIP，根部含 `game.js` 和 `game.json`。传入已安装依赖的 TapTap 官方扩展根目录，输出指定为已存在目录中的新文件。此入口在本机调用 Node，不经云调度或 MCP。

```sh
python3 -B modules/taptap_convert.py \
  --input wx-build.zip --output tap-game.zip \
  --extension /path/to/taptap-minigame-tools --version 0.2.1
```

适配器复用现有 `modules/game_build.py` 的 ZIP 解包校验及原工程 `platforms/scripts/{build-cpu,tap-cocos}.sh` 使用的 `convertWechatToTap` API。转换器会清理自己的目标目录，因此每次调用都分配私有临时目录。它也可能在缺少依赖时尝试 npm 安装，适配器会在启动前检查本地依赖。转换后检查 Babel 失败数、被跳过的插件、运行时注入、版本检查文件、产物版本和 ZIP CRC，再以原子方式创建新输出。标准输出是一条含输入、输出 SHA-256、大小及转换工具版本的 JSON 回执。技能主版本和模块目录中的规划 ID 沿用既有契约。

## 六个平台的证据

| 平台 | 已核对的适配器及实际产物 | 可据此交付的范围、下一道验收 |
|---|---|---|
| Unity 国际版 | `unity` 为目录参考项。原工程 `unity/package/beacon-payload.zip` CRC 正常，实际包含 FBX、PNG、两份 C# 与清单。历史 Unity CLI MCP 1.3.0 列出 `unity-cli-status`；状态回执指向未连接 Editor。见 `原/unity/evidence/tools.json` | 可交付待导入输入包。有授权的 Editor、Pipeline 和 Build Support 就绪后，才能验证 C#、保存场景、构建并运行 Player |
| 团结引擎 | `tuanjie` 为目录参考项。`原/unity/evidence/cn-tools.json` 有国内 CLI 记录；`tools.json` 有 Bridge 1.0.96 核对记录；`diagnostic.json` 记录 Codely stdio 初始化超时及认证诊断 | 能复查工具和客户端诊断。国内 Bridge、有效授权、编辑器会话、Player 构建及运行仍缺闭环。国际版的握手不计入团结 |
| Cocos | `cocos-wechat` 为目录参考项。原工程 Linux 编译 Cocos 3.8.8 runtime；本轮独立比对输入包内 cc.js 与云端清单的 SHA-256。原记录有微信开发者工具首屏，另有两次 Node 宿主适配失败回执。见 `原/cocos/{audit,cloud-attempts}.json` | 新入口可转换这个 runtime 微信包，保留航标 PNG。历史棋盘由 Canvas2D 绘制；Creator 项目导出、Cocos 微信触摸和 TapTap 宿主表现分别待验 |
| LayaAir | 既有 `laya-wechat` 经 `modules/game_build.py` 调用 Linux Laya CLI 导出 wxgame；原工程有 3.4.3 构建日志、首屏及两次点击中的一次匹配。见 `原/platforms/evidence/laya-build.log`、`laya-wx/touches.json` | 本轮首次用该封存微信包实跑新转换入口，核对 Scene.ls、航标图和 Laya 图片逐字节保留。本轮从导出包接续，未重新导出编辑器工程。微信撤销及 TapTap 运行待验 |
| 原生微信小游戏 | `wechat-build` 提供官方 SDK 本地编译和包体回执。原工程 esbuild 打包 Canvas 游戏，封存 `原/platforms/dist/wechat.zip`。模拟器 14 次交互中 13 次匹配，前两关通关，第三关末步未通过。见 `原/cocos/audit.json`、`原/platforms/evidence/wechat/` | 本轮将此包实际转为 TapTap 包，航标图字节相同。微信来源 ZIP 可复用；微信服务器上传、真机和第三关完整交互仍缺证据 |
| TapTap | 历史 `taptap-build` 目录项提供规划；原工程有原生微信和 Cocos 两个转换包，Maker MCP 握手回执可读，预览因未绑定 Maker 项目失败。见 `原/platforms/evidence/{maker-mcp,maker-preview}.json` | 新入口是独立可执行的离线转换器适配。三个新包均已取得字节回执；Maker 绑定、客户端装载、设备输入和发布属于后续独立验收 |

## 本轮真实构建

macOS，本地 Node 26.13.1，扩展 1.2.2，转换脚本 2.0.4-ts，测试产物版本 0.2.1。在禁止网络的系统沙箱中使用预装工具，0 CU。保留三个输出的 SHA-256 以标识本轮文件，重新打包时 ZIP 元数据可能影响摘要。

| 来源 ZIP | 新产物字节 | Babel 成功 / 失败 | 新产物 SHA-256 |
|---|---:|---:|---|
| 原生微信 | 152,368 | 1 / 0 | `6b63d73b1fcebaccd74d2afd8cf64977b6c147d3379a3bdc0b1e16190ec7dfa9` |
| Cocos runtime 微信 | 533,809 | 3 / 0 | `56399b4cb24d95404b9787583a7677cb4b435a236e9b77e65573aa49c9ea28ea` |
| LayaAir 微信 | 571,621 | 7 / 0 | `7927e157cbb26e53307d47e225646c982ab66ae0fa5ef1d58409f37698da1eab` |

三个工程的入口均已改变。独立逐成员检查 CRC，用 `node --check` 检查全部 14 个输出 JS 文件，核对输入包中全部 PNG 与 Laya 场景的字节。来源哈希、转换回执与实际包分别在 `回执/{wechat,cocos-wx,laya-wx}.json` 及对应 ZIP；逐成员核对见 `回执/artifact-comparison.json`、`回执/js-check.json`。语法检查不运行宿主 API。

专项回归使用真实转换器：含嵌套资源的独立工程可转换，重复调用保留已有输出；混有语法错误的工程即使上游生成 ZIP，也会因部分 Babel 失败被拒绝；缺少支持的项目插件会被拒绝。3 项全部通过，见 `回执/special-tests.log`。可用 `STUDIO_TAPTAP_EXTENSION=/path/to/taptap-minigame-tools python3 -B tests/test_taptap_convert.py -v` 复验。

### 后台所有者 CLI 构建工程

用 `python3 scripts/studio.py engine-build 工程.zip 新产物.zip` 构建可信工程。Godot 项目根目录需有 `project.godot`、导出预设和对应版本模板，`studio-target.json` 的 `target` 可选 `Web`（默认）或 `Android`（debug）。LayaAir 项目根目录需有一个 `.laya` 文件与匹配版本的 CLI，使用 `STUDIO_LAYA` 指向已安装的命令。默认构建微信小游戏。如需浏览器包，在 ZIP 根目录添加 `studio-target.json`，内容为 `{"target":"Web"}`。已有输出文件受到防覆盖保护。构建日志写入 stderr，成功后 stdout 返回产物位置和字节数。项目可能执行自身脚本，入口仅供所有者在受信工程上使用。[LayaAir 官方 CLI](https://github.com/layabox/layaair-cli)
