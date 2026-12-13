# Sculta · 可编辑的硬表面模型 / Editable hard-surface props

Use the native [Sculta](https://github.com/wrong-nebula/sculta) CLI for measured parts, repeated details and editable game props. The adapter takes a trusted UTF-8 Sculta-Pipe script and writes a multi-part GLB. It uses CPU only. No Colab session, GUI, MCP service or API key is needed. The gallery lighting and videos were made separately in Blender.

## 安装 / Install

可选依赖。已验证原生 CLI 0.4.6，macOS arm64。上游可执行文件和源码不随本包分发。先检查上游代码，再用 Cargo 从已测提交构建。以下命令在新目录中执行。已有兼容的 sculta 时跳过编译。

The upstream engine is licensed separately under [GPL-3.0-or-later](https://github.com/wrong-nebula/sculta/blob/ad920b892b0e4db71b7876c4367418a1d02ffeca/Cargo.toml). Review the source before building. Skip this step if a compatible binary is already installed.

```sh
git clone https://github.com/wrong-nebula/sculta.git
cd sculta
git checkout --detach ad920b892b0e4db71b7876c4367418a1d02ffeca
cargo build --locked --release -p sculta-cli
export STUDIO_SCULTA="$PWD/target/release/sculta"
"$STUDIO_SCULTA" --version
```

查找顺序为 STUDIO_SCULTA 绝对路径、PATH、~/.local/bin/sculta。供其他终端长期使用时，把程序放在用户的可执行目录或将绝对路径配置给对应客户端。Skill 不会自动安装或联网下载程序。

## 直接对 AI 说 / Ask your agent

> 用 ai-game-studio 的 Sculta 做一台复古收音机。复制示例，把格栅从 13 条改成 9 条，保留独立旋钮。导出新的 GLB，告诉我零件数和 SHA-256。

> Use ai-game-studio with Sculta. Copy the radio example, reduce the grille from 13 bars to 9 and keep the knobs separate. Export a new GLB and report the part count and SHA-256.

在 Skill 根目录运行 / Run from the skill directory.

```sh
python3 scripts/studio.py plan sculta
python3 scripts/studio.py sculta examples/sculta/radio.sculta --output out/radio.glb
python3 scripts/studio.py sculta examples/sculta/orbit.sculta --output out/orbit.glb
python3 scripts/studio.py sculta examples/sculta/rover.sculta --output out/rover.glb
```

| Example | Edit in a copy | Named parts |
| --- | --- | ---: |
| [Coast · 收音机](../examples/sculta/radio.sculta) | ribs = 13 → 9 | 44 |
| [Meridian · 星轨仪](../examples/sculta/orbit.sculta) | ticks = 72 → 36, latitude = 24 → -26 | 41 |
| [Pebble · 探测车](../examples/sculta/rover.sculta) | treads = 20 → 12, bolts = 8 → 5 | 100 |

输出必须使用新路径。修改前保留原稿。parts_checked 统计 Sculta 对零件的检查，asset.meshes 统计 GLB 中的网格定义，多个节点可复用一个网格。零件通过拓扑校验不保证装配无穿插或满足制造标准。GLB 是带材质的静态资产。动画、绑定、灯光和拍摄是后续工序。

Use a new path on every export. The CLI uses --strict --no-fs --scene. Input is capped at 256 KiB, evaluation at 60 seconds and accepted GLB size at 64 MiB. It checks the engine report and embedded indexed triangle data before publishing. Repeated nodes can share mesh definitions. These are static assets, with no implied rigging, manufacturing clearance or collision guarantee. File imports are disabled. This is not an OS sandbox, so review scripts and executables before use.
