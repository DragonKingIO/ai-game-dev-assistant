# 在同一台 VM 上恢复模块运行环境

部分模块依赖已配置的 Linux 程序、Python 包、模型及已获许可的权重。在本地项目创建 runtime.json，以相对于 MyDrive 的私有 ZIP 路径和完整 SHA-256 指定工具快照。以根目录为起点，ZIP 只含普通目录和文件。打包时保留二进制的执行位。Python 包、原生库和解释器必须适合分配到的 Colab 镜像，不可直接归档 Mac 的虚拟环境。

```json
{
  "archive": "game-tools/comfy-runtime.zip",
  "sha256": "替换为该私有归档的64位小写SHA256",
  "env": {
    "PYTHONPATH": "python",
    "STUDIO_SDXL_WEIGHTS": "checkpoints"
  }
}
```

在统一 CLI 的 run 命令上附加 `--runtime ./runtime.json`。执行器先用官方 CLI 挂载 Drive，在实例高速盘校验并解包，再启动同一次作业的模块脚本，输出由统一执行器回传。只从本机传运行描述和任务输入。可通过可选字段 python 指定快照内的 Linux 解释器。快照只对本次 VM 有效。这个选项用于用户已准备好的依赖；不自动转换历史工具仓库格式、构建 ABI 或下载已授权模型。该路径本版按临时共享盘模拟测试，真实新 VM 耗时尚待验收。
