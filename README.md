# AI Game Dev Assistant · Game development on Google Colab

[中文说明](README.zh-CN.md) · [Agent instructions](ai-game-studio/SKILL.md) · [CLI](ai-game-studio/scripts/studio.py) · [Tested workflows](ai-game-studio/references/portable-evidence.json)

**AI Game Dev Assistant** is an Agent Skill and Python CLI for game developers. Use natural language to run local tools or schedule GPU work on Google Colab. Generate a sound effect on your laptop, plan a Blender GPU render, or resume a cloud build using your own authorized storage and compute.

It runs from a terminal. Codex, Claude Code, Antigravity and OpenCode can read the same instruction file. MCP is optional. The installed skill keeps its original name, `ai-game-studio`, for compatibility with AI Game Studio 1.0.0.

## Try it without a GPU

On macOS or Linux with Python 3.12+ installed, clone this repository using an authorized GitHub account. The launcher can find a compatible interpreter when the default Python is older.

```sh
git clone https://github.com/DragonKingIO/ai-game-dev-assistant.git
cd ai-game-dev-assistant/ai-game-studio
python3 scripts/studio.py --version
python3 scripts/studio.py game-audio --preset pickup --output pickup.wav
python3 scripts/studio.py plan blender-render
```

Listen to `pickup.wav` (0.46 s, mono, 48 kHz). Choose a fresh output filename on subsequent runs. The last command returns a JSON plan for rendering a packed Blender scene. These commands use **0 Colab compute units** and require no login or model API key.

## Give your coding agent a task

An agent with terminal access can follow [SKILL.md](ai-game-studio/SKILL.md). Try this prompt in your project.

> Use ai-game-studio to check whether this packed .blend file can run on a Colab T4. List any missing inputs and give me a plan. Do not start a runtime.

For project discovery, run the following from the skill directory. Replace the path with an existing project and keep this checkout available.

```sh
python3 install.py install --client codex --project "/path/to/project"
```

Use `claude`, `antigravity`, `opencode`, `cursor`, `gemini` or `copilot` for other client layouts. The installer creates links. A fresh Codex session ran both a local audio task and a Colab CPU task. Client layout support alone does not establish end-to-end testing. [Install, upgrade and remove](ai-game-studio/references/clients.md)

## What can I run?

| Task | Entry point | Scope |
| --- | --- | --- |
| Game audio | [game-audio](ai-game-studio/references/game-audio.md) | Local WAV effects and short loops, including footsteps, clicks and pickups. |
| Blender on Colab | [blender-render](ai-game-studio/references/adaptive-workspace.md) | The T4 render worker produced a PNG. The integrated transfer path has separate offline coverage. |
| AI assets | [Model recipes](ai-game-studio/references/capabilities.md) | SDXL images, TripoSR and TRELLIS meshes. Check the recipe for supported inputs, hardware and weight licenses. |
| Godot and web games | [Engine workflows](ai-game-studio/README.md) | Godot builds and fixed Three.js, Babylon.js and Phaser WebGL tests. |
| Unreal Engine 5 | [workspace-ue5](ai-game-studio/references/unreal.md) | Vulkan, Blueprint, PIE, C++ and Linux packaging on a **pinned private UE 5.8.4 test project**. The engine and project are excluded. Arbitrary projects require adaptation. |
| Google Drive | [Storage and migration](ai-game-studio/references/portable.md) | Restore verified archives. Cross-owner copying and deduplication were tested with a shared 111-byte file. |

## How much time did cache recovery take?

On a fresh Colab T4, restoring the 39.82 GB engine archive and baseline project took **1,656.645 s**. Restoring the separate 200 MB development cache took **15.625 s**. UnrealBuildTool then reported zero compile or link actions in **5.88 s**. Editing one C++ file took **12.14 s** for one compile and one link. These are single-run measurements on matching hardware. [Method and limits](ai-game-studio/references/release-v1.zh-CN.md)

## Before running cloud jobs

Use your own authorized accounts. The multi-account adapter uses macOS Keychain and checks for `google-colab-cli==0.8.0` and `keyring==25.7.0`. Check available hardware, account identity, task budget and lease ownership before allocating. A cloud job can consume paid compute units. Save outputs, verify checksums and confirm release of the owned runtime.

Keep tokens, sign-in URLs, financial records, raw logs and private projects outside Git. This source distribution omits operator identifiers. No cloud accounts, engines, model weights, licensed assets or compute credits are included.

[Account and budget guide](ai-game-studio/references/account-budget.md) · [Capability matrix](ai-game-studio/references/acceptance-matrix.zh-CN.md) · [Third-party notice](ai-game-studio/references/realesrgan-license.md)

## License

Original code and documentation are covered by the [MIT License](LICENSE). The adapted Real-ESRGAN component retains its [BSD 3-Clause notice](ai-game-studio/references/realesrgan-license.md). Third-party engines, weights and cloud services have their own terms.
