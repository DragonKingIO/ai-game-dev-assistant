# 单人角色自动绑骨和动作重定向

给 AI 一条指令就能开始。例如「把 hero.glb 绑好骨，套用 take.glb 的第一段动作，输出到新目录。另存一个能用 Blender 改姿势的工程，先检查脚底和关节，不要渲染。」

## 准备资产

- 使用有权处理的二进制 GLB。单人、单个三角面网格、一个图元、贴图内嵌。先应用物体变换。角色正对 +Z，+Y 朝上，解剖左侧在 +X。保持自然下垂的 A 姿，手腕与腰部大致同高，双臂与腰、双小腿之间都能看见空隙。
- 自动识别依靠横截面和关节比例。适合常规体型的双足角色。侧身、长袍完全遮住双腿、手掌贴身、持物、多人、多层独立衣物和非人形角色需要先整理。保留原件。此流程不会从一张照片生成 3D 模型，也不推测原图中看不见的动作。
- 动作来源是另一份带骨架与动画的 GLB。要有相同朝向的静止参考姿势。先烘焙约束和非线性曲线，应用缩放，采样为 LINEAR 或 STEP。若对停顿精度有要求，先按目标帧率烘焙。导出仅保留所选动作，生成线性采样曲线。
- 本机 CPU 处理模型，命令不会上传文件、申请 GPU 或渲染。准备 Python 3.12 或更高版本的隔离环境，安装 NumPy 和 SciPy。已安装的环境可用 STUDIO_RIG_PYTHON 指向解释器绝对路径。命令默认识别以下目录。

```sh
python3.13 -m venv "$HOME/.local/share/ai-game-studio/rig-venv"
"$HOME/.local/share/ai-game-studio/rig-venv/bin/python" -m pip install numpy scipy
```

## 由 AI 从技能目录调用

```sh
python3 scripts/studio.py plan "自动绑骨和动作重定向"
python3 scripts/studio.py auto-rig bind hero.glb --output out/body.glb
python3 scripts/studio.py auto-rig retarget out/body.glb --motion take.glb --clip 0 --fps 30 --output out/acting.glb
python3 scripts/studio.py auto-rig rigify out/body.glb --output out/controls.blend
```

只需要带动作的模型时可合并前两道工序。

```sh
python3 scripts/studio.py auto-rig bind hero.glb --motion take.glb --output out/full.glb
```

每次写到新路径。保留 CLI 输出中的文件摘要、骨骼数、帧数、缩放比、最大关节转角和异常所在帧。比例换算按两侧髋踝高度。重定向会限制肢体拉长，伸展阶段优先转移屈肘姿态，近身时优先保留手腕相对髋部的位置。不同体型上的接触仍需检查。

## 骨骼与调整

- 自动骨架含 Root、Hips、Spine、Spine1、Chest、Neck、Head，两侧各含 Thigh、Shin、Foot、Toe、Clavicle、UpperArm、LowerArm、Hand，后缀为 .L 和 .R。网格每顶点最多四个影响权重。动作源可以没有 Root。支持部分 Mixamo 风格名称，包括 Spine2、LeftUpLeg、LeftLeg、LeftFoot、LeftToeBase、LeftShoulder、LeftArm、LeftForeArm、LeftHand 和对应右侧。FBX 需先转换。身体绑定不提供独立手指、面部或发丝控制。
- 可选的 rigify 命令使用 [Blender Rigify](https://docs.blender.org/manual/en/5.3/addons/rigify/basics.html) 的基础人形模板。使用安装了 Rigify 的 Blender，实测 5.3.0。若无法从 PATH 查到程序，附加 --blender 和可执行文件路径。保存后重新打开，验证四肢控制器与变形。FK 适合摆姿势，IK 适合固定手和脚，极点控制弯曲方向。工程用于编辑静态绑定。带动画的交付件是 acting.glb，切勿假定动作已自动转给 Rigify 控制器。
- 真实样本从 1,185,171 个顶点、1,994,216 个三角面的原始 GLB 绑定到 23 个关节，保留三张贴图，并从另一个 55 关节动作源重定向 804 帧。网格中 10 个顶点没有面引用，Blender 导入时省略这些点。这个角色的测试不能代表所有体型。

## 验收要点

重开模型，比较外观与原件。抽查正侧背、肩胯、膝肘、腕部、脚掌。检查起跳、脚尖接触、落稳、收手等转折前后的连续帧。站在移动物体上时，在支撑物的局部坐标下测靴底滑动。检查手掌与服饰的距离、穿插和快速翻转。需要独立指尖表演时保留已有精细骨架，单独调手指。先修姿态和权重，再提交用户允许的云端渲染。
