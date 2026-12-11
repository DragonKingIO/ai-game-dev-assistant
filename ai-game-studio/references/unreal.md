# Unreal 5.8.4 Linux 作业

## UE5 分阶段执行

标准入口为 `python3 scripts/studio.py campaign --state "$STATE" workspace-ue5`。工作区由已有的 `workspace-start` 调度，沿用正式账本及账号。完整工程恢复优先选择有足够主机内存和磁盘的 L4。私有 Drive 授权完成后，先确认 `workspace-status` 显示原工作区已就绪。然后部署包内执行器并按需执行阶段：

```sh
python3 scripts/studio.py campaign --state "$STATE" workspace-ue5 prepare --id "$WORKSPACE"
python3 scripts/studio.py campaign --state "$STATE" workspace-ue5 stage --id "$WORKSPACE" --name sysdeps
python3 scripts/studio.py campaign --state "$STATE" workspace-ue5 stage --id "$WORKSPACE" --name user
python3 scripts/studio.py campaign --state "$STATE" workspace-ue5 launch --id "$WORKSPACE" \
  --name restore --engine "$ENGINE_PATH" --project "$PROJECT_PATH" --timeout "$SECONDS"
python3 scripts/studio.py campaign --state "$STATE" workspace-ue5 poll --id "$WORKSPACE" --attempt "$ATTEMPT"
```

`--engine` 和 `--project` 是相对于 MyDrive 的文件路径。先用已授权资源库中的实际路径填写这两个参数。当前配方限于已固定 SHA-256 的 UE 5.8.4 和配套验收工程。独立阶段包括 Vulkan 截图、Blueprint、PIE、冷编译、无改动编译、改动后编译、打包及私有 Drive 持久化。暂停后用原 attempt ID 查询或取件。支持大结果分段取件的参数见 `workspace-ue5 fetch --help`。预编译 UE5 归档在实例高速磁盘上展开。

恢复指定 Linux 构建包时，可在同一账号的新工作区先运行 `prepare`、`sysdeps` 和 `user`，再独立运行：

```sh
python3 scripts/studio.py campaign --state "$STATE" workspace-ue5 stage --id "$WORKSPACE" \
  --name game --gpu "$GPU" --build-archive "$DRIVE_BUILD_PATH" \
  --build-sha256 "$BUILD_SHA256" --build-size "$BUILD_BYTES"
```

编辑器和独立游戏使用普通权限账户。编辑器、编译和打包在仅有回环接口的 Linux 网络命名空间内运行。独立游戏用进程级过滤禁止创建套接字。隔离检查失败时停止执行。Drive 恢复由已授权工作区处理。验收工程的 Epic 自动崩溃上报已关闭。 [Epic 崩溃报告设置](https://dev.epicgames.com/documentation/unreal-engine/crash-reporting-in-unreal-engine?lang=en-US)

已有编译回执时，使用 `workspace-ue5 stage --name cache-save --output-drive "$DRIVE_OUTPUT"` 保存原生工程、编译产物和文件型 DDC。新实例先完成 `restore`，再用 `stage --name cache-restore --cache-archive "$DRIVE_CACHE" --cache-sha256 "$CACHE_SHA256"` 恢复。环境、SDK、显卡、项目路径与 DDC 作用域均须匹配。接着运行 `compile-unchanged` 和 `compile-edited`。前者要求 UBT 报告目标已是最新状态且编译和链接次数均为零，后者要求只编译一次指定的源文件。两项均已在从新 T4 启动的工作区验证。 [验收与耗时](release-v1.zh-CN.md)

新版开发缓存同时保存固定验收工程中 UBT 生成的三个默认配置文件及原始文件时间，恢复回执以 `ubt_configuration_files: 3` 标明。旧缓存仍可恢复工程、DDC 和编译产物，但缺少这些配置。新实例首次构建时，UBT 可能重新生成 Makefile、链接并写入目标元数据。在这种情况下，报告首次构建结果，以通过验收的工程重新保存缓存。

`unreal/job.py` 每次在 Linux VM 执行一个动作。通过环境变量 `STUDIO_INPUT` 读取 JSON 或 ZIP，通过 `STUDIO_OUTPUT` 写结果 ZIP。成功时 `report.json` 含动作、产物相对路径、字节数和 SHA-256。调用方应同时检查退出码与 `ok`。输出路径应指向新的文件。

## 工程与引擎恢复

只恢复已有固定工程和文件型 DDC 时，使用统一 CLI 的 `cpu-ue-project`。新 Colab CPU 恢复过 4,284 个归档文件，其中 DDC 文件为 3,943 个。RC6 的 4,283 是同一 SHA-256 归档中由 `manifest.json` 逐项列出并校验的文件数。唯一未列入清单的归档文件是 `manifest.json` 自身。

```sh
python3 scripts/studio.py campaign --state "$STATE" run --account "$ACCOUNT" \
  --recipe cpu-ue-project --scene-ticket "$PRIVATE_TICKET" --batch-cap-cu "$APPROVED_CU"
```

票据使用现有获授权连接器签发的单对象短时链接，保存在所有者私有文件内。申请新实例前先检查文件大小、下载权限及 SHA-256。UE 编辑器、编译和 GPU 截图还需要引擎可用性预检，可使用已合法预置的 `STUDIO_UE_ENGINE` 或按下文恢复官方 ZIP。工程与 DDC 文件恢复的回执只涵盖文件校验和快照，编辑器运行时的 DDC 命中按引擎日志验收。[Drive 下载权限说明](https://developers.google.com/workspace/drive/api/guides/manage-downloads) · [Epic Linux 预编译安装](https://dev.epicgames.com/documentation/en-us/unreal-engine/linux-development-quickstart-for-unreal-engine)

## 引擎工作进程

| action | 必需条件及输入 | 成功产物与检查范围 |
|---|---|---|
| restore | 已准备引擎和项目，指定相对路径 `uproject` | 校验项目文件，保存或重用 VM 本地内容寻址快照，返回 `project/` 和快照键。跨 VM 恢复需要另存归档。 |
| render | 项目地图 `map`，可选唯一 CameraActor 标签 `camera`。每轴 64–4096，默认 1920×1080。需要 NVIDIA Vulkan、编辑器动态库及 PythonScriptPlugin、EditorScriptingUtilities。 | 编辑器加载指定地图，离屏截一张 `frame.png`。检查 PNG 分块、CRC、尺寸和日志中的已选 NVIDIA 设备。构图、画面是否全黑另行检查。 |
| compile | 可工作的 .NET 10、Epic Linux 工具链及项目 target。默认项目名加 Editor，也可显式指定 `target`。 | UBT 构建 Linux Development，禁用 UBA、最多三个并行动作；返回 `Binaries/Linux/`，至少有一个 ELF。 |
| package | 同上，需可烹制的 `/Game/...` 地图和游戏 target。原生项目先构建 Editor，再构建游戏。 | UAT BuildCookRun 执行 cook、stage、pak、package、archive。归档须含游戏 ELF 与非空 PAK。独立启动、输入、帧率需要另测。 |
| mcp | 同一 VM 已运行配置好 Epic ModelContextProtocol 插件的编辑器，在 IPv4 回环端口 8000 的 /mcp 接受连接。 | 初始化会话、发现工具、执行一次 list_toolsets（默认）、describe_toolset 或 call_tool。嵌套工具和 arguments 取决于编辑器已注册的工具集。脚本不会启动编辑器或注册项目工具。 |

## 准备 VM 与输入

1. 云端运行先取得本次 CU 上限及已有 Colab 授权。脚本本身只处理 VM 上的作业；实例分配、挂载及释放由外层负责。Linux 进程最终以普通用户运行；root 启动时默认创建或使用 ue5lab，自定义 STUDIO_UE_USER 需预先存在。STUDIO_UE_STATE 默认位于 /var/tmp 下的用户专属目录，须归该用户所有且仅该用户可访问。
2. 除 mcp 外，每项均需 UE 5.8.4。可提供普通用户可用的 STUDIO_UE_ENGINE（检查 Build.version 和可执行编辑器），或从授权挂载提供 engine_archive。也可复用同一 state 中带校验标记的引擎。首次展开需要 unzip 及至少「ZIP 字节数 + 排除 .sym/.debug 后按块取整的文件大小 + 6 GiB」可用空间。挂载归档固定为 39,819,212,076 字节，SHA-256 为 `cdff1e0c02010eb4fcf9c38d293cfd0f1afda09272256c146d73db52f570f607`。这个值来自历史收据及代码固定值，本次核对的是收据字节。
3. 编译和打包会探测引擎 SDK。脚本管理的本地引擎在内置 dotnet 启动失败时可使用已装的 /usr/bin/dotnet（10.x SDK）。预置引擎须事先配好 SDK。渲染须提供可工作的 Vulkan ICD；脚本可为 /usr/lib64-nvidia 中与驱动版本匹配的库生成临时 ICD。
4. 输入 ZIP 根部只放一个 job.json，项目文件放在 project/ 下。也可单传 JSON，给出挂载内的 project_archive 和小写 project_sha256，或填同一 state 中已有的 snapshot。engine_archive 和 project_archive 均相对于 STUDIO_UE_DRIVE（默认 /content/drive/MyDrive）。uproject 始终相对项目内容根目录。若根部有 manifest.json，脚本还核对其中的引擎哈希及全部项目文件哈希。

例如，输入 ZIP 含 project/Demo/Demo.uproject 和相应地图、依赖资源，VM 已准备好引擎。根部 job.json 可写为

```json
{"action":"render","uproject":"Demo/Demo.uproject","map":"/Game/Maps/Garage","width":1280,"height":720}
```

在已准备好的 VM 和技能根目录中运行以下入口。

```sh
STUDIO_INPUT=/tmp/demo-input.zip STUDIO_OUTPUT=/tmp/demo-frame.zip python3 unreal/job.py
```

验证增量编译时，使用 `action: compile` 并指定 `incremental_source`，值为相对于 `.uproject` 的 `Source/…/*.cpp` 文件路径。使用未包含 `Binaries` 和 `Intermediate` 的工程，并选择 UBT 日志能单独识别的源码文件。入口在同一个暂存工程和 UBT 目标下执行冷构建、无改动复跑、追加注释后的源码构建，三次沿用相同构建配置。回执含每阶段的壁钟耗时、编译与链接动作数及源码摘要。三份原始成功日志随编译产物保存在 `logs/`。输入工程和原快照保留原样。

冷构建日志须包含指定源码，无改动复跑须报告目标为最新且没有编译或链接动作，改动后须重新编译指定源码且总编译动作少于冷构建。渲染回执记录 `engine_prepare_s` 和 `launch_to_frame_s`，包含编辑器日志 `logs/render.log`。用同一实例、引擎和项目连续运行两次渲染，从日志另行核对 DDC 命中。真实 UBT 与 Colab 验收仍待完成。

渲染作业可为已启用 Epic ModelContextProtocol 插件的工程设置 `"verify_mcp": true`。编辑器生成有效帧并记录 `127.0.0.1:8000` 监听后，入口在同一进程生命周期内执行一次 `list_toolsets`，将返回值加入 `report.json`。使用与编辑器端口隔离的独立工作会话。

## 历史验收边界

原工程第四轮的 L4 编辑器日志、截图、UBT 和 UAT 日志可独立复查。独立 Linux 游戏日志记录 10.004 秒内行驶 203.441 米；最终归档在新 CPU 上恢复并逐项核验 4,283 项。这些记录来自原工程脚本。当前包装器的本地测试使用夹具，真实引擎、独立游戏运行及新 L4 冷恢复需分别验收。执行 `python3 scripts/verify_history.py` 可核对原工程文件字节；原工程位置不同时传 `--source-root DIR`。清单见 [provenance.json](provenance.json)。

## 同一 VM 的本地 DDC

作业在普通 worker 的私有 STUDIO_UE_STATE 下保留文件系统 DDC 与单独的 Zen 数据目录。首次建立文件系统缓存时，仅在引擎来自固定 SHA-256 的托管 ZIP、项目含已验证 manifest.json 时导入 Cache/FilesystemDDC。预置引擎和缺少清单的项目会建立空缓存。已有同策略分区保留运行中生成的数据。策略升级后旧分区保留在盘上。project/、HOME、Zen 安装文件和作业运行目录仍按次暂存。结果中的 ddc.scope 是所选分区的键，ddc.isolation 是身份来源；两者均不计量 UE 命中率。

默认按完整项目 snapshot 及 uproject 相对路径隔离，任何文件字节变化都会产生新分区。需要在受信任的同一项目修订之间复用时，由启动 worker 的所有者显式设置环境变量 STUDIO_UE_CACHE_PROJECT（1–96 位，首位字母或数字，其余可含 .、_、-）。同一项目保持该标识与 uproject 路径稳定。不同来源、租户或不受信任的分支使用不同 worker UID 和私有 state；同一 UID 下的分区是缓存命名范围，无法隔离任意执行的工程代码。job.json 不接受项目身份声明。引擎身份变化或 worker UID 变化会另选分区；状态目录丢失后仍需从归档恢复。

Zen 使用独立的数据路径覆盖，实际采用的 data dir、ZenLocal 状态及命中数须从目标 Linux UE 日志确认。每个分区占用 VM 本地磁盘，归档里的 .udd 不会导入 Zen 数据库。
