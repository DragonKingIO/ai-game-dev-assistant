# AI Game Dev Assistant

[简体中文](README.zh-CN.md) · [Character rigging](ai-game-studio/references/rig.md) · [Try a sample](examples/lingxiao/README.md) · [SKILL.md](ai-game-studio/SKILL.md)

**Ask your coding agent to rig a 3D character, retarget motion, make sound effects or run Blender on a Google Colab GPU.** AI Game Dev Assistant is an Agent Skill and Python CLI for Codex, Antigravity, Claude Code and other agents with file and terminal access. MCP is optional.

![Sky Rider gliding above the water with his hands folded behind his back](examples/cloud/Sky-Rider.jpg)

**“Let him settle his feet before he folds his hands behind his back. It should look effortless.”** That was our direction for *Sky Rider*. With GPT-6.3 Astra in Codex, we adjusted the motion, checked all 804 frames for intersections between the left hand and the opposite bracer, and ran GPU rendering through the Skill. The reusable tools rig and retarget 23 body joints. This shot also used the character’s existing finger joints.

| [Home Lights · Chengqi Lou](examples/cloud/Home-Lights.jpg) | [Inside the Pagoda · Yingxian](examples/cloud/Inside-the-Pagoda.jpg) |
| --- | --- |
| ![Timber galleries inside the circular courtyard](examples/cloud/Home-Lights.jpg) | ![The wooden pagoda as the camera pulls away](examples/cloud/Inside-the-Pagoda.jpg) |
| 24 seconds from the gate through the galleries to a view of all four rings. | 36 seconds from an eaves bell into the inner hall and back out. |

These are frames from three cloud renders. Both architectural films use Blender Cycles and interpret details of real sites. Each film used custom scene and camera scripts. This repository ships the reusable tools. Private character assets and production projects remain separate.

[Watch the earlier 24-second local demo](examples/lingxiao/lingxiao.mp4) and [try its pagoda GLB](examples/lingxiao/pagoda.glb) to reproduce the Blender conversion and three sound effects. This sample is separate from the cloud films above.

## Try it with your AI assistant

On **macOS or Linux**, install Git and Python 3.12 or later. Clone the repository and open its folder in your coding tool.

```sh
git clone https://github.com/DragonKingIO/ai-game-dev-assistant.git
cd ai-game-dev-assistant
python3 ai-game-studio/scripts/studio.py --version
```

You can paste this request into any agent with file and terminal access.

> Read `ai-game-studio/SKILL.md`. Use the Skill to make a local 48 kHz wind whoosh named `flight.wav`. Report its duration, size and SHA-256. If Blender is available, convert `examples/lingxiao/pagoda.glb` to glTF, save a new ZIP and compare triangle counts after reimport. Do not start a cloud runtime.

You can also run the first task directly from the repository root.

```sh
python3 ai-game-studio/scripts/studio.py game-audio --preset whoosh --output flight.wav
```

Expect a **0.45-second mono WAV** and a JSON receipt. Use a new output filename each time. No Blender, GPU, cloud login, MCP server or model API key is needed for this CLI example.

## Install once for a game project

Keep the checkout in place. Replace the path with an existing project directory, then open a new agent session in that project.

```sh
python3 ai-game-studio/install.py install --client codex --project "/path/to/game"
```

| Coding tool | Value of `--client` | Project skill directory |
| --- | --- | --- |
| Codex, Antigravity | `codex`, `antigravity` | `.agents/skills/` |
| Claude Code, Gemini CLI | `claude`, `gemini` | `.claude/skills/`, `.gemini/skills/` |
| OpenCode, Cursor, Copilot | `opencode`, `cursor`, `copilot` | `.opencode/skills/`, `.cursor/skills/`, `.github/skills/` |

Use **`ai-game-studio`** in your prompts. This is the installed name retained from AI Game Studio 1.0.0. The installer creates links to one checkout. A fresh Codex session completed local audio and a Colab CPU speech task. Other client entries describe installation layouts, with separate runtime verification. [Upgrade or remove](ai-game-studio/references/clients.md) · [Optional MCP](ai-game-studio/references/mcp.md)

## What can I ask it to do?

| Ask your agent | What you get | Requirements |
| --- | --- | --- |
| “Rig this A-pose character and transfer a motion clip.” | [Animated GLB and optional static Rigify controls](ai-game-studio/references/rig.md) | Single humanoid mesh, compatible GLB animation, NumPy and SciPy. Blender for controls. |
| “Make footsteps, a pickup chime and a loop for a puzzle scene.” | [Local WAV files](ai-game-studio/references/game-audio.md) | Python. Procedural presets. |
| “Convert this tower GLB to glTF and check the mesh.” | [Model ZIP and geometry receipt](examples/lingxiao/README.md) | Blender on your PATH. |
| “Plan a GPU render of my packed Blender scene. Do not allocate yet.” | [T4 render plan](ai-game-studio/references/adaptive-workspace.md), then a PNG for an authorized render | Packed dependencies, active camera and available compute. |
| “Which model can turn my image into a mesh?” | [TripoSR or TRELLIS input and output requirements](ai-game-studio/references/capabilities.md). SDXL covers image generation. | Each recipe has its own GPU, weight and license requirements. |
| “Check the build path for my Godot project or WebGL scene.” | [Godot and web build guidance](ai-game-studio/README.md), including Three.js, Babylon.js and Phaser tests | Compatible project, templates and build tools. |
| “Resume the last authorized Unreal Engine workspace and retrieve its result.” | [Staged UE5 workflow](ai-game-studio/references/unreal.md) with per-stage results | Pinned private UE 5.8.4 test project. Other projects require adaptation. |

## What actually ran on Google Colab?

The following benchmarks come from separate runs with specific inputs.

| Recorded run | Observed result |
| --- | --- |
| UE5 on a fresh Tesla T4 | The engine and base project took 1,656.645 s to restore. The separate 200 MB development cache took 15.625 s. An unchanged build took 5.88 s with zero compile or link actions. A one-file edit took 12.14 s with one compile and one link. |
| TRELLIS on an NVIDIA L4 | Inference took 32.024 s and produced a 547,474-triangle mesh. The output had no materials. |
| Blender on T4 | CUDA and OptiX rendering were verified in earlier runs. The integrated workspace transfer command has separate offline coverage. |
| Google Drive migration | A shared 111-byte file was copied between owners, reused on a second transfer and independently downloaded twice with matching SHA-256. This only establishes small-file behavior. |

[Machine-readable evidence](ai-game-studio/references/portable-evidence.json) · [Capability matrix](ai-game-studio/references/acceptance-matrix.zh-CN.md) · [Version and measurements](ai-game-studio/references/release-v1.zh-CN.md)

## Costs, accounts and safety

**Who pays for cloud jobs?** You supply the authorized Colab account and compute units. Hardware depends on availability. Check the plan, inputs, balance and stop conditions before allocation. Retrieve outputs and verify that the runtime for your task was released.

**Can I use my own Drive or switch agents?** Agents with access to the same local configuration can reuse registered resources and task IDs. Google permissions still apply. The multi-account adapter uses macOS Keychain and checks for `google-colab-cli==0.8.0` and `keyring==25.7.0`. [Accounts and budgets](ai-game-studio/references/account-budget.md) · [Storage](ai-game-studio/references/portable.md)

**What stays private?** Keep credentials, sign-in URLs, ledgers, raw logs and private projects outside Git. No cloud accounts, proprietary engines, model weights or compute credits are distributed.

## License

[MIT](LICENSE) covers the original code and documentation. The adapted Real-ESRGAN component retains its [BSD 3-Clause notice](ai-game-studio/references/realesrgan-license.md). Third-party tools, weights and services have separate terms.
