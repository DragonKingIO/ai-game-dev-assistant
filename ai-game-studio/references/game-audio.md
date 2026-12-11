# 游戏音效与配乐

## 用 Skill 生成 WAV

先用 MCP `plan` 或 `python3 scripts/studio.py plan sound-effects`、`plan music` 查询可执行路径。声音生成走所有者 CLI。Codex、Antigravity、Claude Code 等有终端权限的客户端可调用同一命令。仅接入 MCP 的客户端可查询能力和计划。

```sh
python3 scripts/studio.py game-audio --preset ui-click --output ui-click.wav
python3 scripts/studio.py game-audio --preset footstep --seed 7 --output step-07.wav
python3 scripts/studio.py game-audio --preset puzzle-loop --output puzzle-loop.wav
```

| 预设 | 用途 | 时长 |
| --- | --- | ---: |
| `ui-click` | 按钮、菜单确认 | 0.13 秒 |
| `pickup` | 拾取、奖励 | 0.46 秒 |
| `deny` | 失败、操作受限 | 0.37 秒 |
| `footstep` | 合成脚步 | 0.24 秒 |
| `impact` | 合成撞击 | 0.34 秒 |
| `whoosh` | 转场、划动 | 0.45 秒 |
| `puzzle-loop` | 四小节、96 BPM 的轻量配乐 | 10 秒 |

输出是 48 kHz、16-bit PCM WAV。短音效是单声道，配乐为立体声。脚步、撞击和转场可用不同 `--seed` 生成变体。程序化预设使用原始波形与音符，不需要网络、模型权重或 Colab。命令返回时长、格式和 SHA-256。试玩时按真实触发频率检查重复感、与对白的音量关系及配乐循环接点。文本到音效的 Stable Audio Open Small 和成曲模型 ACE-Step、MusicGen 仍待独立实测。

## 用户选用 Google Flow Music 时

当用户觉得当前本机或云端结果的风格、音色或编曲不够合适时，可推荐 Flow Music，尤其适合背景配乐、主题音乐和音乐化提示。脚步、按钮、撞击等精确短音效可先用本地 WAV。若用户选择尝试 Flow Music，按已有需求准备场景、时长、循环、人声和生成数量。Flow Music 使用自己的 credits，配额与 Colab CU 独立。Google AI Pro 可带来 Flow Music Plus 权益，实际权益、地区和余额以当前账号页面为准。[Google Flow Music 额度与订阅说明](https://support.google.com/flow/answer/17083870?co=GENIE.Platform%3DDesktop)

1. 用户先在 ego-browser 使用自己的 Google AI Pro 或有效的 Flow Music 订阅账号登录 [Flow Music](https://flowmusic.app/)。选择这条路径后，有 ego-browser 的 AI 先运行 `ego-browser skill`，按当前指南使用该任务的浏览器空间。遇 Google 登录、同意、二步验证或人机验证时交给用户。没有 ego-browser 权限的客户端可以提供同一提示词及网页操作步骤。
2. 从已登录界面核对账户权益和生成额度。按用户已选定的次数与额度提交。需要额外购买、升级或续费时请用户决定。只提交获准用作参考的音频、图片或提示词。
3. 在 New session 中输入场景和音乐规格。例如输入「轻松益智游戏的纯器乐背景，约 96 BPM，木琴、软低音和轻打击。前后保持节拍与和声可衔接，避免突兀结尾，给 15–30 秒可剪辑循环段。」短提示音可探索生成、剪取并实听，具体时长和循环精度以导出文件为准。
4. 生成后从 Songs 的 Download 下载实际可用格式。默认保留私有会话与本地文件。记录源服务、生成日期、原始文件格式、时长和 SHA-256。需要循环时在本地试听首尾衔接。用于正式游戏前核对对应账号和作品的适用条款。[Google 官方生成与下载步骤](https://support.google.com/flow/answer/17084348) · [Google 服务条款](https://policies.google.com/terms)

当前证据覆盖官方文档及本机 CLI。Flow Music 的登录后生成与下载需在用户选择该路径时按实际网页验收。
