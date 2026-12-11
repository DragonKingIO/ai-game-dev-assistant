# 《凌霄》制作拆解 · 复现山塔转换和三层音效

[English](README.md) · [播放 24 秒有声演示](lingxiao.mp4) · [运行回执与文件摘要](receipts.json) · [返回首页](../../README.zh-CN.md)

镜头跟随御剑者俯冲，穿过三道金色阵门。沿途反复出现的六层山塔让观众感受到速度和距离。你可以用片中同一份模型，复现 **一次三维格式转换和三段音效生成**。

| 时间 | 看什么、听什么 | 制作方式 |
| --- | --- | --- |
| 00:00–00:06 | 从斗笠近景拉开，俯冲进入云海 | AI 为这个镜头编写了角色几何、衣袂运动、山体和跟拍摄像机。 |
| 00:07–00:12 | 山塔从云中显现，注意发光的窗格与上翘的屋檐 | Skill 在后台调用 Blender。专用渲染器读取转换后的 glTF 和二进制缓冲区中的几何数据。 |
| 00:12–00:16 | 先听破风，再听低频撞击和明亮的提示音 | 在约 6.6 秒、12 秒和 16.5 秒处叠加三种 Skill 本地音效。背景音乐单独创作。 |
| 00:17–00:24 | 剑群自角色两侧掠过 | 本片使用专门编写的 Metal 渲染器，在 Apple M4 上以每帧四次采样渲染 576 帧。母版 1920 × 1080，仓库预览版 720p。 |

## 在仓库根目录运行

使用 macOS 或 Linux 和 Python 3.12 或更新版本。每次生成都使用新目录。前三段音效无需 Blender，模型转换需确保同一终端能执行 `blender --version`。

```sh
out=$(mktemp -d)
python3 ai-game-studio/scripts/studio.py game-audio --preset whoosh --output "$out/whoosh.wav"
python3 ai-game-studio/scripts/studio.py game-audio --preset impact --output "$out/impact.wav"
python3 ai-game-studio/scripts/studio.py game-audio --preset pickup --output "$out/pickup.wav"
python3 ai-game-studio/scripts/studio.py exchange-file --format gltf examples/lingxiao/pagoda.glb "$out/tower.zip"
python3 -m zipfile -e "$out/tower.zip" "$out/model"
echo "$out"
```

打开终端最后打印的目录，试听三段 WAV。将 `model.bin` 和 `model.gltf` 放在同一目录中，打开 `model/model.gltf` 查看模型。对照 `model/receipt.json` 和[本次实测回执](receipts.json)。

**如何判断结果？** 本次 Blender 5.3.0 在清空场景后重新导入，前后都是一个网格、32,912 个三角面。顶点数从 25,302 变为 66,938。三角面计数只验证一项几何指标，材质和明暗仍需打开模型检查。其他 Blender 版本导出的文件摘要可能不同。音效均为 48 kHz、16 位单声道，时长依次为 0.45、0.34 和 0.46 秒。

**能复现到哪一步？** 以上命令消耗 0 CU，输出模型包与音效。御剑画面是预渲染片段，运镜、专用场景渲染器、配乐和剪辑单独制作。Skill 没有内置一句话生成完整游戏或整部影片的功能。云端实测请看[历史证据索引](../../ai-game-studio/references/portable-evidence.json)。
