# Colab 受控任务

入口为 `python3 scripts/compute.py run`。必填参数为 `--script FILE`、`--hardware cpu|L4|T4`、`--budget-cu CU`、`--timeout SECONDS` 和 `--output FILE`。预算与超时都必须是有限正数。脚本从环境变量 `STUDIO_INPUT`（省略 `--input FILE` 时为空）读取输入，并向 `STUDIO_OUTPUT` 写入结果。下载经过 SHA-256 校验和最后一次预算检查后才替换目标文件。

## Cycles 渲染前测速与自动选卡

收到长片或提速需求，先查现有工作区、已有测速包和可用时段。只用本人可核实来源的测速包。没有有效记录时，在用户授权的账号和费用内，按规格逐台实测。优先试同工程、同画质已有最好记录的规格。例如《雨战》4K 前轮镜头，L4 原片日志的三帧中位数为 13.747 秒，本轮 T4 复测为 48.362 秒。此工程先试 L4，库存不足时用已测的可用卡。历史日志只指导首选测速顺序。只测能完成部署、取件及释放的配置。某卡申请失败不等于渲染慢。禁止并发抢占、盲目重试、换账号绕过限制。原会话释放并对账后才能申请下一台。

在原工作区准备匹配版本的 bpy、Pillow 和已打包依赖的 .blend。用 `workspace-stage` 或可信恢复流程把文件放进对应工作目录。选同一组 3–12 帧，覆盖复杂镜头，首帧单列。以下路径和参数由 AI 依据已有账号、私有账本和实际素材填写。

```sh
studio_owner() { python3 -B scripts/studio.py campaign --state "$STATE" "$@"; }
studio_owner workspace-benchmark --id "$ID" --scene race.blend \
  --frames 1350 1379 1404 --size 960 540 --samples 8 --backend OPTIX --output "$REPORT"
```

测速只使用当前受监督、正常计量的单卡 GPU 工作区。默认 OptiX，可改 CUDA。脚本场景可把 `--scene` 换成 `--driver scene.py`，由可信云端脚本提供 `prepare_frame(index)`，每个额外依赖用一次 `--input 文件名`。所有路径限工作区内的文件名。固定随机种子和生成资产，列全外部输入。包内含 JPEG 原帧与 report.json，合计不超过 32 MiB。先验画面。测速完毕不会替你关机，按约定复用原实例或取件后执行 `workspace-stop --id "$ID"` 并确认结算。

```sh
studio_owner workspace-plan --account "$ACCOUNT" --hardware auto \
  --benchmarks "$REPORT_A" "$REPORT_B" --minutes 5 --batch-cap-cu 5
```

计划只读。拿同一组参数调用 `workspace-start --confirm-start --background` 才申请选中的一台。按需加 `--min-memory-mib`（总显存）或 `--exclude-gpu G4`（可重复）。仅比较 7 天内同输入摘要、帧号、分辨率、采样、后端及 Blender 版本的记录。每种卡取最新一份，排除时长或显存不足者。按首帧后每帧用时的中位数从低到高排序，包含逐帧场景更新和写图，同速优先首帧快的。一次只选一张。旧记录、破损包、混用场景会阻止自动启动。只有一种有效卡时只能作为基线。没有结果就报告缺口。预览速度仅供筛选，长片按目标分辨率复核，分批保存并留足回传时间。

## 启动确认与工作会话

所有者可用 `workspace-plan` 和 `workspace-start` 指定 T4、L4、A100、G4、H100。后三种属实验性规格，分别按至少 15、20、36 CU/小时规划。5 CU 单次上限扣除 75 秒释放预留后，分别最多计划 18、13、7 个整分钟，包含申请和部署。实际速率更高时会缩短时段。固定配方和 MCP 的范围不变。分配失败时按原 ID 执行 `workspace-stop`，用 `status --account` 确认余额、活动实例与费率。未确认释放前不要再次申请。

申请前核对账号、硬件、任务上限、最长时段和释放条件。已有持续授权覆盖本次任务时可直接运行。留机使用以下所有者 CLI。一次性任务使用完工即释放的固定配方。留机没有技能侧的空闲倒计时，子任务结束后也继续保留。空闲期间照常计量 CU。时段从分配前开始，含环境准备与使用时间，另计 75 秒释放余量。要中途休息半小时，请在启动前把准备、实际工作和休息时间都纳入计划。

```sh
python3 scripts/studio.py campaign --state "$STATE" workspace-plan --account "$ACCOUNT" --hardware T4 --minutes 30
python3 scripts/studio.py campaign --state "$STATE" workspace-start --hardware T4 --account "$ACCOUNT" --minutes 30 --batch-cap-cu "$APPROVED_CU" --confirm-start --background
python3 scripts/studio.py campaign --state "$STATE" workspace-status
python3 scripts/studio.py campaign --state "$STATE" workspace-exec --id "$WORKSPACE_ID" --script trusted-step.py
python3 scripts/studio.py campaign --state "$STATE" workspace-fetch --id "$WORKSPACE_ID" --artifact frame.png --output ./frame.png
python3 scripts/studio.py campaign --state "$STATE" workspace-stop --id "$WORKSPACE_ID"
```

`--confirm-start` 表示所有者已同意本次参数。`--background` 让监督进程独立于启动它的终端，返回 `start_requested` 和私有日志路径。等 `workspace-status` 或日志出现 `phase: workspace`，再用返回的会话 ID 执行。`workspace-status` 同时报告预计截止时间及剩余秒数，启动失败可查同一日志。省略 `--minutes` 时，用已批准的 CU 按费率推算时段，开机前也应向用户说明。额度不足会在分配前拒绝。

`workspace-exec` 在原实例运行所有者信任的短 Python 步骤。长任务可由该步骤启动后台子进程。此入口仅对所有者终端开放。固定配方与 MCP 作业按原先的完工释放方式运行。更换 AI 窗口后，使用原会话 ID 和同一正式账本继续。

需要从 Drive 恢复 UE 时，给 `workspace-start` 加 `--native-drive`。看门狗启动后挂载 Drive，收到挂载确认后才发布工作会话。`workspace-fetch` 从该会话的 `/content/studio-<attempt-id>/` 取回单个常规文件，限制为 32 MiB。发布到本地前校验字节数和 SHA-256，目标须为新文件。大型构建包通过已授权的持久化库归档，回传清单及摘要供核验。

`workspace-stop` 按 ID 申请关闭。收到 `release_requested` 后继续查状态，直到关机与账本对账确认。监督进程中断时，远端预算看门狗仍可收尾。所有者可用原 ID 重试释放后，从同一账号执行 `campaign status` 对账。若 Colab 自己回收，进程会对账退出。保留模式遵循供应商的空闲及最长运行限制，暂停时只查询账号用量和会话清单。Colab CPU 曾实测闲置 30 分钟后重连原会话。[Colab 运行时限制](https://research.google.com/colaboratory/faq.html#resource-limits)

已进入工作状态的会话遇到只读查询超时或暂时服务错误时，最多重试两次。查询成功后恢复原会话。重试共用原有授权窗口和预算，不会重新申请实例或触发计算。观测到费率变化使剩余预算窗口明显缩短时，调度器优先收尾。持续故障会进入释放确认流程，查询与释放错误分别保留。释放无法确认时留存同一租约供所有者对账。

## Drive

需要访问 Google Drive 的任务显式传入 `--drive`。执行器核对本次会话身份、启动远端 watchdog，然后调用官方 `colab drivemount -s <会话名> /content/drive`。远端同时确认挂载点和 `/content/drive/MyDrive` 目录可用后才上传和启动脚本。运行环境需具备相应授权。挂载命令失败、超时或缺少确认时，执行器立即进入释放流程。省略该参数时跳过挂载。旧租约按未启用 Drive 处理。

## 超时与用量

新任务从本地输入检查开始计时。申请前的用量和会话查询、有次数上限的申请、挂载、传输、轮询及重试共用任务期限。恢复任务沿用原始开始时间。每次 CLI 进程的等待上限取剩余预算时间和命令上限中的较小值，申请上限 90 秒。TRELLIS 分段下载每段最多 45 秒。其余调用默认上限 20 秒。

执行器以 CPU 每小时 1 CU、L4 每小时 3 CU 作为规划下限，并取账户观测到的更高费率。估算消耗取耗时折算和账户扣减中的较大值，余额策略下，资金上限取单次任务上限和初始账号余额扣除安全预留后的较小值。账户还有其他作业时，其用量也可能提前触发退出。执行器按峰值费率预留 75 秒释放余量。这是客户端预算控制，实际扣费以服务端为准。

### 结果回传失败后的继续

TRELLIS 等分段回传任务会在本地租约目录保留 `.part` 文件和远端任务状态。下载失败会保留原租约，进入 `result_pending`，不会立即停止已经完成计算的实例。使用与原任务完全相同的 `campaign resume` 或底层 `compute.py run` 参数继续，分段从已保存字节偏移开始。完整文件通过 SHA-256 后才提交到目标路径。结果摘要不匹配会清除临时分段并保留租约，等待重新取件。

### 工作会话用量查询暂时中断

`workspace-status` 的 `metering` 字段显示计量处于正常状态还是有界降级状态。短暂无用量数据时，执行器继续独立核对实例名称、端点和硬件。只有确认同一账户仍只有该实例，且按最高已知费率外推的费用满足预算和释放预留，才可沿用已验证的远端 watchdog 期限继续。查询恢复后立即按新用量重算。降级最长至最近一次有效用量查询后的 120 秒，原租期与单任务授权保持有效。

实例清单无法确认、出现其他实例、确知权限错误或预算与租期安全条件失效时，执行器进入受控释放。UE5 阶段结果继续由 `workspace-ue5 poll` 独立查询，完成后用 `workspace-ue5 fetch` 分段取件并核对归档摘要。若取件暂时失败，沿用原尝试编号和归档名称，保留已收到的回执。

## 异常和恢复

`python3 scripts/compute.py status` 读取本地租约。任务失败、超时或收到 SIGTERM 时，执行器核对会话名、端点和硬件后释放会话。每次释放操作另有 75 秒共用期限，因此返回时间可能晚于任务超时。释放结果无法确认时保留 `release_pending` 租约。使用相同的 CLI 授权和状态目录执行 `python3 scripts/compute.py release` 可重试。并发运行期间调用 release 会发出取消请求，执行器在下一次预算检查时处理。

若进程被强制终止，可用相同任务参数和输入内容恢复，或直接调用 release。远端 watchdog 仅在成功启动后生效。申请结果未知时应保留租约并按错误提示重试释放。

如果 Colab 已停止 GPU、作业已成功但账本仍显示 `finished`，可由所有者使用同一账号执行 `studio.py campaign --state "$STATE" status --account "$ACCOUNT" --recover-stop "$ATTEMPT_ID"`。该恢复仅使用原租约的官方 CLI 关机记录，并再次确认当前无活动实例与费率。恢复后的账本保留整笔预提。正常释放仍使用自动保存的回执。

## 离线验证

在项目根目录执行 `python3 -B -m unittest discover -s tests -p test_compute.py -v`。测试将 CLI 指向临时模拟程序，在本地执行上传的 Python worker，并模拟挂载、计量、会话和释放回执。

预览版本单任务最多接受 5 CU。每次 run 仍必须显式传入当次授权数额。此限制不跨机器、不覆盖绕开此工具直接操作供应商 CLI 的进程。

## 跨会话统一账本

同一账号、同一台 CLI 控制机使用持久目录存放账本与执行器租约。用 `python3 -B scripts/studio.py campaign --state STATE init --baseline ORIGINAL_CU --total AUTHORIZED_CU --reserve RESERVED_CU` 登记一次原始授权，已有账本不能覆盖。之后用同一目录执行 `status`；`run -- ...` 转发给 acceptance.py，程序根据历史余额差、未结算预留和安全余量决定本次上限。运行前占用该额度，进程异常退出仍保留。活动实例、非零费率或额度不足会阻止新作业。已有租约可使用 `resume -- ...` 传入原参数继续。丢失账本或更换账号不能据此重建授权。实际扣费单列，以服务端余额为准。

服务端 503 经同笔申请回执、零实例、零费率和余额一致四项核对后，`status` 可解除该笔预留并保留外部阻塞记录。此时普通 run 会退出；待服务条件变化，明确再次申请时才使用 `retry-blocked -- ...`。不明确的费用仍占用原预留，最终余额单独记录。

低层 compute run 默认只提交一次申请。确有替代窗口时可传 `--allocation-attempts 2`，配合 `--hardware-candidate T4` 指明作业允许的替代硬件。每次尝试共用最初的余额、期限与最高观察费率，第二次申请先等 75 秒对账窗口，再核对会话和计量。T4 沿用保守的 3 CU/h 规划下限，实际费率以服务端为准。依赖 L4 的组合验收固定请求 L4，不使用候选硬件。申请仅返回服务不可用文字时保留该诊断，只有明确的 503 才适用有限重试。

原生挂载是显式备用选项。多次冷恢复优先使用已授权的单对象票据或公开资源，并在分配前做可读性预检。默认后台执行遇到实例级 Drive 同意提示时，报告 `official Drive authorization required` 并进入释放流程。[恢复方式](unattended-storage.md)

所有者终端可在已明确获准的 `--native-drive` 作业上设置 `STUDIO_INTERACTIVE_DRIVE=1`。正式账号路径将 Google 为当前实例签发的同意地址写入该次租约私有目录 `STATE/subject-routes/studio-<attempt-id>/drive-authorization.url`。所有者打开文件中的 Google 地址完成同意后，在同一目录创建空文件 `drive-authorization.done`。CLI 随后核对实例的实际挂载点。等待最多 180 秒，也受作业和 CU 时限约束。超时会释放该租约。挂载进程退出时删除临时链接和确认文件。本模式由本机所有者启用。使用 MCP 发起的后台调用沿用默认处理。

账本对已确认终止的作业按运行区间、峰值费率和 75 秒释放余量估算预提，向上取整至 0.01 CU，再核对余额差。

一次性本机授权可包含 batch_cap_cu，实际授予额取该子上限与累计可用额度的较小者。新任务在启动前持久化预占数；恢复原任务不得提高该数。MCP 参数依然不能指定或修改审批金额。

组合 L4 验收将 Blender 进程实际选中的设备名、Cycles 后端和 Blender 版本写入回执，并采样 nvidia-smi 的整设备显存用量（间隔约一秒）。无可用样本时显示空值；该值与推理进程的 PyTorch 峰值分别统计。控制端在标记管线通过前，逐成员核对产物、阶段顺序、文件大小和摘要；视觉签收仍需实际打开本次产物。

### P0 与 ChatGPT 网页分开调度

具备本地终端权限的所有者使用 `studio.py campaign --state <正式累计账本目录> status` 对账。该入口要求目录已经有 campaign.json，使用同一份 campaign.py 和排他锁。一次合法批次选择 run，遇到已对账的供应商阻塞且获准重试时选择 retry-blocked；每批传入任务的 batch-cap-cu。网页 OAuth 与本机官方 Colab 授权互相独立，网页登录不影响任务进入执行器。网页端的 0 CU 限制继续生效。生产任务需要新的 Drive 同意时，使用执行器在该次租约内提供的 Google 官方流程。

preview.6 的一次正式申请已由全新 Codex CLI 通过上述入口执行。官方事件为 503；执行器记录 service unavailable。清理阶段先保留“分配结果未知”的诊断，随后确认零实例、零费率并解除本次预占。没有进入驱动、模型或渲染流程。后续版本的离线回归和本地 H5 实测不会改变这次云端结果。

### 独立 T4 Blender 帧渲染

主控在前一任务结束结算后，继续使用原账号和原 campaign 的绝对 state 路径。从本包运行以下命令。STATE 指向已有 campaign.json 所在目录，BLEND 指向带活动相机、资源已打包的场景，CAP 是该任务的 CU 安全上限。

```sh
python3 -B scripts/studio.py campaign --state "$STATE" run --recipe t4-blender-render --batch-cap-cu "$CAP" --blend "$BLEND"
```

此配方按原账本剩余额度与本次上限的较小值预留，复用原 compute 租约目录，申请一次 T4。场景快照和 SHA-256 随 attempt 保存，产物位于 STATE/<attempt-id>-t4-blender-render.png。远端使用固定摘要的 Blender 4.3.2、活动相机、当前帧和 Cycles，仅启用实际名称匹配 T4 的 CUDA 或 OptiX 设备。compute 验证上传和回传文件摘要。

优先使用实例已校验的安装目录。无有效安装时，默认下载 Blender 官方 Linux 包。若所选 Colab 账号已能挂载包含原 P0–P1 工具快照的 Drive，可在所有者命令中显式添加 `--native-drive`。该路径从 Drive 读取同一官方包，核验 SHA-256 后在实例磁盘解包。挂载失败或安装包无效时结束任务并按原预算流程释放。选择原生挂载可能需要 Google 实例级确认，启动前应计入该时间。此选项的跨实例 GPU 联合验收待完成。

切换过工具库时，可同时带 `--native-drive --resource-registry "$PROFILES"`。`$PROFILES` 指向所有者的私有登记目录。提交时读取已选 `input` 的库目录，按 `blobs/<SHA 前两位>/<SHA>` 寻找固定版本的 Blender 安装包。该目录须能从本次官方挂载的 `MyDrive` 访问。算力账号仍由 campaign 单独指定。任务续跑沿用原先保存的库目录，命令只需带原有 `--native-drive` 选项。

通过正式账本提交的 Blender 渲染同时返回 `.evidence.json`。回执记录 Blender 版本、Cycles 实际选中的设备与后端、运行时来自 Drive、官方发行源或已验证的实例缓存，以及准备和渲染耗时。显存字段为 `nvidia-smi` 整卡采样峰值，采样不可用时留空。`archive-attempt` 校验 PNG 和回执后，用同一任务 ID 归档两份文件。新实例的 Drive 恢复验收要求回执的 `runtime.source` 为 `drive`。

上一笔为 externally_blocked 时，由主控确认条件已变化，再将 run 改为 retry-blocked。若本次 Blender attempt 已预留且租约仍在，主控核对最后一项 recipe 为 t4-blender-render 且 ID 与 job.json 的 campaign_attempt_id 一致后，可用同一 state 执行 `python3 -B scripts/studio.py campaign --state "$STATE" resume`，复用已登记的场景快照与原上限。原任务选了 `--native-drive` 时，恢复命令也须带同一选项。

### T4 TripoSR

沿用已有 campaign 和本次批准的 CU 上限，INPUT 指向固定的 tripo-input.png。运行时从官方固定提交下载配置与权重，逐文件验证字节数和 SHA-256。在同一 T4 上执行重建，回传 model.glb 和含设备、耗时、显存及网格摘要的 receipt.json。

```sh
python3 -B scripts/studio.py campaign --state "$STATE" run --recipe t4-triposr --batch-cap-cu "$CAP" --tripo-input "$INPUT"
```

输出路径为 STATE/<attempt-id>-t4-triposr.zip。中断且仍有对应租约时，以同一发行包执行 resume --tripo-input "$INPUT"。释放记录由同一 attempt ID 关联。

同一运行实例内，固定配置和权重存放在 `~/.cache/ai-game-studio/triposr/5b521936`。已校验文件可直接复用。短暂下载失败保留 .part，支持 Range 的发布源接续剩余字节，写入最终缓存前验证完整字节数和 SHA-256。回执中的 model_cache 记录命中文件与恢复耗时。释放 Colab 实例后，本地运行时缓存随之回收；新实例需要重新恢复，Python 环境准备仍由原配方执行。

### 单次 Colab GPU 硬件取证

官方 CLI 0.8.0 的 `colab new --help` 列出 T4、L4、G4、H100、A100；框架可以用 `colab new -s NAME --gpu G4` 或 `--gpu A100` 指定规格。该命令会申请资源。列入帮助只证明参数受支持，库存、账号权限和价格均需另行确认。[官方会话命令](https://github.com/googlecolab/google-colab-cli/blob/main/docs/01_session_management.md)

`colab usage` 提供账户级余额、当前 CU/h 及活动分配数。规划费率仅用于预留，无法提前确定指定卡的实际单价，也无法承诺服务端硬性封顶。若任务要求服务端硬封顶，停止申请。[官方计费显示实现](https://github.com/googlecolab/google-colab-cli/blob/main/src/colab_cli/consumption.py)

**运行条件。** 主控已有明确授权、在原有成本控制及释放安排下运行的命名会话，且同一账号只运行这一台。须在该会话已批准的剩余时间内安排取证；脚本不负责延长租期或停止会话。主控选择规格、最低 CUDA compute capability（major.minor）、最低可见总显存（MiB）、允许的账号费率与取证窗口 CU。原 CLI 会话索引需包含所选名字。探针在临时目录使用索引副本。空闲、无费率、费率超限、活动数或会话身份不符都会拒绝。窗口估算使用显示费率加 0.005 CU/h、显示余额减 0.005 CU；取证前后重复读数。这是基于当前费率的 45 秒窗口检查，不能保证服务端最终扣费；要求硬性扣费封顶的任务应继续阻断。

以下命令用于已有会话，变量由主控按上述条件提供。从包根目录执行，标准输出可由主控存为 JSON。

```sh
python3 -B scripts/gpu_preflight.py --gpu "${GPU:?G4 或 A100 等规格}" \
  --session "${SESSION:?已授权会话名}" --sessions-file "${SESSIONS_FILE:?当前账号的原 CLI 会话索引}" \
  --max-cu-per-hour "${MAX_RATE:?批准的 CU/h}" --window-cu "${WINDOW_CU:?批准的取证窗口 CU}" \
  --min-cc "${MIN_CC:?最低计算能力}" --min-vram-mib "${MIN_MIB:?最低显存 MiB}"
```

探针只发一次远端 exec，查询 nvidia-smi 和 PyTorch 的单卡型号、计算能力及总显存，并执行一个 CUDA 标量操作。G4 只接受明确的 RTX PRO 6000 Blackwell Server Edition 名称；此候选映射依据 Google 的 G4 产品说明，仍需 Colab 实例现场验证。A100 接受有界的 A100 型号含 SXM4/PCIe 后缀。L4/T4 分别匹配本型号，未知名称阻断。显存筛选取两端可见总量的较小值。JSON 的 passed=false 保留实测数值且退出非零。取证结果不代表 SDXL 或 Blender 通过。[Google G4 规格说明](https://docs.cloud.google.com/compute/docs/accelerator-optimized-machines)

### 已结清的 GPU 分配拒绝

固定 SDXL 对象配方可通过 `campaign ... retry-blocked --recipe l4-object-infer --retry-attempt ORIGINAL_ID --batch-cap-cu CU --weight-url-file TICKET` 提交一次受限申请。指定同一算力账号，并保留原来的公有权重及可选工具输入组合。该尝试必须是此账号和配方最近一笔有效申请，原申请须已结清、外部阻塞且预留为零。中间可有其他已结算任务。执行前仍核对正式账本、当前用量、现存租约和权重文件，只有一笔申请机会。若用同一旧 ID 重试过，它已被更新的记录替代，需依据更新后的供应商结果决定。

### 第一代 TRELLIS 固定验收

使用已绑定正式账本的同一算力身份。`INPUT` 为历史验收的 150,842 字节透明背景 PNG，SHA-256 为 `a75f6cf0435eaa75d19532c48d548693abe775287a59effdde5d197420d77763`。此配方需要 Linux x86_64、glibc 2.35 或以上、CUDA 12.1 兼容驱动和单张 L4。11 个固定权重及配置来自 Microsoft 和 Facebook 的公开仓库，下载后逐文件校验，实例内缓存重验摘要。Python、稀疏扩展和版本锁随配方安装。

preview.55 的网格配方使用固定修订的 Apache 2.0 FlexiCubes。校验源文件后，本地处理解码器所需的张量形状检查，避免旧 Kaolin wheel 在导入时加载另有非商业条款的组件。[固定 FlexiCubes 许可](https://github.com/MaxtirError/FlexiCubes/blob/815e075a2a400d06c48d94c347674344ed6ae5c5/LICENSE.txt) · [Kaolin 0.17.0 许可范围](https://github.com/NVIDIAGameWorks/kaolin/blob/v0.17.0/README.md#licenses)

```sh
python3 -B scripts/studio.py campaign --state "$STATE" run --account current \
  --recipe l4-trellis --batch-cap-cu "$CAP" --trellis-input "$INPUT"
```

首次申请已结算、无实例，且原账号的分配条件变化时，可在已有授权覆盖时进行一次同账号复验。把上面的 `run` 换成 `retry-blocked --retry-attempt ORIGINAL_ID`。用 stdio MCP 调度时，由所有者在登记授权写入同一原作业 ID。执行器检查原结算记录与私有凭证归属。原预提继续留在账本作历史对账。第一次复验提交后，同一配方不再用原 ID 发起下一次申请。第一次失败的供应商原始状态仍会保存。[MCP 所有者授权](mcp.md)

有带原身份绑定的一次性授权时，stdio MCP 可提交同一 `l4-trellis` 配方。以原执行器 3 CU/h 规划费率估算，1,800 秒运行窗口及 75 秒清理窗口合计约 1.57 CU。实际费率以供应商实时读数为准。按原账本保留安全预留。确认释放后可通过 `studio.py archive-attempt --state STATE --sha256 ZIP_SHA ATTEMPT_ID` 共享取件。ZIP 包含 `model.glb`、GPU 指标和获取权重、环境准备及推理耗时。RC2 已完成固定配方真机安装、推理、分段回传和实例释放。TRELLIS.2、其他硬件与生产质量仍需单独验收。

TRELLIS 结果以至多 4 MiB 的分段通过官方 CLI 返回。本地拼接后查验完整 ZIP 的 SHA-256。续跑沿用原租约和传输模式。所有者 CLI 可以用 `--diagnose-trellis-retrieval ATTEMPT_ID` 对同账号刚结束、具备原 L4 停止回执且缺少结果的运行发起一次诊断。
