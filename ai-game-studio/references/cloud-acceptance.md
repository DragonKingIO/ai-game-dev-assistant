# 独立 ZIP 的 L4 端到端验收

解压分发 ZIP，在解压出的 ai-game-studio 目录运行。作业在同一台 L4 上挂载已授权 Drive，按需恢复缓存，用 SDXL 生成概念图，把该 PNG 交给 TripoSR，随后由 Blender 导入生成的 GLB，用 Cycles CUDA 渲染当前模型。无需提供 .blend 或另行上传模型。渲染帧供人工检查构图、轮廓和顶点色。

## 运行前输入

历史工程模式使用包外的私有 profile.json。下表给出字段来源，便于在另一套已授权 Drive 上复核。分发包只含执行代码与测试夹具。

|字段|来源及用途|
|---|---|
|source.archive、sha256、member_sha256|用 stage2/cloud/recover.py 的 MyDrive 相对归档路径和固定归档摘要，外加从归档取出的 h5/src/beacon.ts 的 SHA-256。作业先验证整个 tgz，再只提取这一普通文件并独立校验。|
|models.vault、snapshot|按 multi-pilot/恢复与使用.md 及工程 tgz 内的 model-cache-receipt.json 指定基础模型快照。读取 weights/sd_xl_base_1.0.safetensors、tsr-weights/config.yaml、tsr-weights/model.ckpt 及 dino-config.json。|
|tools.vault、snapshot|同一恢复指南及 tool-cache-receipt.json 指定的工具快照。读取 Blender 4.3.2 Linux x64 归档，并核对 Blender 模块固定的官方摘要。|
|sdxl.repo、tag、revision|Comfy-Org/ComfyUI，v0.3.59，固定提交 `72212fef660bcd7d9702fa52011d089c027a64d8`。只按提交获取，checkout 后复核 HEAD。|
|triposr.vault、snapshot、revision、python|vault 来自 stage2/cloud/cache_environment.py 的发布目录，其他三项取自 stage2/evidence/overlay-receipt.json。固定提交 `107cefdc244c39106fa830359024f6a2f1c78871`，历史 Python 为 3.13.16。|
|prompt、seed|本次生成要求和无符号 64 位种子。|

SDXL 在继承 VM 系统包的独立 venv 内准备历史原生节点使用的 Python 依赖。需要允许访问公开 Git 和 Python 包源。TripoSR 使用 Drive overlay 内的已校验源码、runtime.json、requirements.txt 和 wheels，在独立 venv 中通过 pip --no-index 安装四个固定包。作业检查 Python 主次版本和平台，并适配历史代码以加载恢复出的 DINO 配置。两段推理均开启 Hugging Face 离线模式，权重由 Drive 提供。

运行输入还包括已获授权的 Colab CLI、上述 Drive 目录的读取权限、可挂载 Drive 的 L4 Linux x86_64 镜像，以及本次预算、超时和输出路径。镜像需提供兼容的 CUDA PyTorch、基础科学计算依赖、git、tar/xz、venv 及 pip。overlay 仅保存历史环境相对镜像增加的包。实例本地盘需容纳权重、两套工作环境、Blender 和输出。

## 运行及退出状态

先设置本次获准的 CU 上限和超时秒数，选择一个尚未存在、父目录已存在的输出路径。验收 CLI 将参数交给本包的 compute.py run，启用 L4 和 Drive。预算、传输校验、租约和释放遵循统一执行器。[执行器说明](compute.md)

```sh
python3 scripts/acceptance.py --native-drive --profile /path/to/profile.json \
  --budget-cu "$APPROVED_CU" --timeout "$APPROVED_SECONDS" \
  --output /path/to/new-result.zip
```

历史工程模式完整结果含恢复的 beacon.ts、report.json、concept.png、model.glb 和 render.png。报告记录各段耗时、恢复字节数、推理设备及 PyTorch 峰值分配显存、渲染后端、图片尺寸、各产物长度和 SHA-256。显存是对应模型子进程的 PyTorch 分配峰值。compute.py 的本地回执另外记录账户用量观测与释放情况。

作业阶段异常时，报告会标出失败阶段、异常类型和跳过的后续阶段，保留此前通过检查的产物。远端正常交回此 ZIP，本地 CLI 随后以非零状态退出。申请或挂载失败、VM 中断、预算耗尽或下载失败时，可能没有本地结果 ZIP；查看执行器错误及租约状态。首次用量与超时应给释放及产物下载留出余量。

## 离线定向测试

```sh
python3 -B -m unittest discover -s tests -p test_cloud_acceptance.py -v
```

测试用临时缓存和模块替身检查数据交接、损坏检测与部分回传，并通过模拟供应商 CLI 执行上传的独立 worker。真实模型画质、运行包 ABI 和 L4 性能需用上述输入另行验收。

## 同一 VM 的可选工序

profile 顶层可指定 `"extensions":["optix","glb","fbx"]`。核心 CUDA 图像完成后再执行所选工序。OptiX 记录 Cycles、GPU 设置和实际 L4 设备；交换工序清空场景再导入，记录对象、顶点和三角形数量。请同时检查 core_status、各阶段状态和返回字节。本轮真实出租车在本机 Blender 5.3.0 完成两种格式交换；该结果不覆盖云端版本或 OptiX。

T4 TripoSR 作业回执中的 backends 区分 CUDA 场景编码与 CPU 等值面提取。本配方明确调用 skimage.measure.marching_cubes 处理从 GPU 复制的 NumPy 密度场；后续顶点颜色在 CUDA 上查询。mesh_seconds 仅覆盖等值面提取，总推理计时还包含权重加载与导出。旧回执没有此字段。
