# AI Game Dev Assistant

[![Star AI Game Dev Assistant on GitHub](https://img.shields.io/github/stars/DragonKingIO/ai-game-dev-assistant?style=social&label=Star)](https://github.com/DragonKingIO/ai-game-dev-assistant#repo-content-pjax-container) · If this Skill helps you build a game, click **Star** at the top of the repository.

[简体中文](README.zh-CN.md) · [Engines and platforms](#engines-and-platforms) · [Quick start](#try-it-with-your-ai-assistant) · [Cloud showcase](#cloud-showcase) · [All 38 capabilities](#capability-index) · [SKILL.md](ai-game-studio/SKILL.md)

**Build and test games across engines with your AI coding agent.** AI Game Dev Assistant is an open-source Agent Skill and Python CLI for local game development and Google Colab CPU/GPU jobs. It works with agents that can read files and run commands, including Codex, Claude Code, Antigravity and OpenCode. MCP is optional.

- **Engines and platforms** — Compile Unreal Engine 5 C++, export Godot projects, build Cocos Web runtimes and export LayaAir games. Check WebGL interaction in Three.js, Babylon.js and Phaser. Compile WeChat Mini Games and convert packages for TapTap.
- **Make assets** with SDXL, TripoSR and TRELLIS. Rig characters, retarget motion, render in Blender, and create game audio.
- **Manage compute** — Choose an authorized account, check the budget, restore caches and retrieve verified outputs by task ID.

## Cloud showcase

**Click a cover to play the film.** Use **Play with sound** to hear the score.

**[▶ Rainline · 60 seconds with sound · 4K](https://dragonkingio.github.io/ai-game-dev-assistant/rainline.html)**

[![Red No. 27 draws alongside teal No. 08 on a wet circuit](examples/cloud/Rainline.jpg)](https://dragonkingio.github.io/ai-game-dev-assistant/rainline.html)

Follow No. 27 through the spray into a late pass. Switch between 4K and 1080p, or jump to **00:22** for tyre spray, **00:40** for the onboard view and **00:51** for the overtake.

The Skill ran Blender Cycles with OptiX on Colab L4 and T4 GPUs to render all 1,440 frames of this fictional race. A fluid simulation at the tyre contact patch supplied droplet positions and velocities. Volume scattering approximated the distant mist. Saving every eight frames let each new instance pick up at the first missing segment. Sound and final assembly also ran in the cloud.

[Inspect the tyre shot frame by frame](https://dragonkingio.github.io/ai-game-dev-assistant/rainline-study.html) · [4K MP4](https://dragonkingio.github.io/ai-game-dev-assistant/Rainline-Cycles-4K.mp4) · [1080p MP4](https://dragonkingio.github.io/ai-game-dev-assistant/Rainline-HD.mp4)

**[Watch the 48-frame cloud comparison](https://dragonkingio.github.io/ai-game-dev-assistant/rainline-review.html)** · [Original shot sheet](https://dragonkingio.github.io/ai-game-dev-assistant/rainline-shots.jpg)

> Use AI Game Studio to make this wet race feel more real. Keep the original and work in the cloud.

Give a vision-capable agent the film and editable scene. The [review workflow](ai-game-studio/references/quality.md) starts with the hardest moments. Here, 30 stills covered all nine cuts and exposed a frozen-looking tyre at the edit. We tested the wheel and spray on the same T4. The comparison shows selected previews. The original 4K film is unchanged. A film alone supports critique. Rendering revisions requires scene assets.

| [![A rider glides above the water with his hands behind his back](examples/cloud/Sky-Rider.jpg)](https://dragonkingio.github.io/ai-game-dev-assistant/index.html)<br>**[▶ Sky Rider · 0:27](https://dragonkingio.github.io/ai-game-dev-assistant/index.html)** | [![An astronaut approaches a glowing portal](examples/cloud/Meridian.jpg)](https://dragonkingio.github.io/ai-game-dev-assistant/meridian.html)<br>**[▶ Meridian · Gate 07 · 0:12](https://dragonkingio.github.io/ai-game-dev-assistant/meridian.html)** |
| :---: | :---: |
| [![Timber galleries inside a circular courtyard](examples/cloud/Home-Lights.jpg)](https://dragonkingio.github.io/ai-game-dev-assistant/home-lights.html)<br>**[▶ Home Lights · Chengqi Lou · 0:24](https://dragonkingio.github.io/ai-game-dev-assistant/home-lights.html)** | [![The wooden pagoda as the camera pulls away](examples/cloud/Inside-the-Pagoda.jpg)](https://dragonkingio.github.io/ai-game-dev-assistant/inside-the-pagoda.html)<br>**[▶ Inside the Pagoda · Yingxian · 0:36](https://dragonkingio.github.io/ai-game-dev-assistant/inside-the-pagoda.html)** |

**[▶ Compare the original and retargeted arm motion at half speed](https://dragonkingio.github.io/ai-game-dev-assistant/sky-rider-motion.html)** · Same character and camera. Original animation on the left, optical capture with keyframe edits on the right.

- **Character animation.** “Let him settle his feet before he folds his hands behind his back.” We used GPT-6.3 Astra in Codex to refine *Sky Rider* and checked all 804 frames for contact between the left hand and the opposite bracer. The [rigging and retargeting tools](ai-game-studio/references/rig.md) handled 23 body joints. The shot also used existing finger bones.
- **Cloud rendering.** A single camera pushes toward the portal in *Meridian*. Blender 4.3.2 and Cycles OptiX rendered 288 frames at 2560 × 1080 on a Colab T4. The Skill retrieved them in six batches of 48.
- **Architectural walkthroughs.** Follow the timber galleries into the courtyard of Chengqi Lou, or travel from an eaves bell into the heart of the Yingxian Wooden Pagoda. Both films interpret details of real sites.

All five films used custom scene and camera scripts in staged cloud workspace jobs. The standard `blender-render` command outputs one PNG. The repository includes the reusable tools. Production projects stay private.

[Watch the earlier 24-second local demo](examples/lingxiao/lingxiao.mp4) and [try its pagoda GLB](examples/lingxiao/pagoda.glb) to reproduce the Blender conversion and three sound effects. This sample is separate from the cloud films above.

## Choose a cloud GPU with a real racing shot

> Benchmark the front wheel close-up in 4K. Keep the quality and motion blur. Use my authorized account and pick the fastest measured GPU with enough memory and time.

[Pre-render benchmarking](ai-game-studio/references/compute.md#cycles-渲染前测速与自动选卡) runs Blender Cycles inside an existing supervised Colab workspace. `workspace-benchmark` returns frames and timings. `workspace-plan --hardware auto` compares matching inputs and settings from the last seven days. `workspace-start` can request one card using the same ranking. T4, L4, A100, G4 and H100 can be requested. The last three are experimental. Failed allocations have no speed rank.

**Rainline frame times in seconds** · 3840 × 2160, Cycles OptiX, 8 samples.

| GPU | 541 | 542 | 543 | Median |
| :-- | --: | --: | --: | --: |
| L4 original log | 13.924 | 13.747 | 13.725 | 13.747 |
| T4 | 48.362 | 47.317 | 48.900 | 48.362 |

The original L4 run and the new sample used the same scene scripts in separate sessions. Each session simulated its own spray, so individual droplets may differ. Timing includes frame updates and image writes, excluding setup, warm-up and transfer. Historical logs are for context. Only new benchmark archives enter automatic selection.

## Edit a 3D game prop with a prompt

> “Change the mint radio to coral. Reduce the grille from 13 bars to 9. Keep the knobs separate and export a new GLB.”

Your agent edits a [Sculta](https://github.com/wrong-nebula/sculta) script. The Skill builds and checks the GLB on CPU. Click a model to compare variants, watch the turntable and download both models and scripts. Blender on a cloud T4 rendered these images with OptiX.

| [![Survey rover](examples/sculta/rover.jpg)](https://dragonkingio.github.io/ai-game-dev-assistant/sculta/#rover)<br>[Survey rover · 100 parts](https://dragonkingio.github.io/ai-game-dev-assistant/sculta/#rover) | [![Field radio](examples/sculta/radio.jpg)](https://dragonkingio.github.io/ai-game-dev-assistant/sculta/#radio)<br>[Field radio · 44 parts](https://dragonkingio.github.io/ai-game-dev-assistant/sculta/#radio) | [![Armillary sphere](examples/sculta/orbit.jpg)](https://dragonkingio.github.io/ai-game-dev-assistant/sculta/#orbit)<br>[Armillary sphere · 41 parts](https://dragonkingio.github.io/ai-game-dev-assistant/sculta/#orbit) |
| :---: | :---: | :---: |

[Install the optional CLI and reproduce the examples](ai-game-studio/references/sculta.md)

## Engines and platforms

**9 engines and web frameworks · 2 mini game platforms.** Seven have recorded builds or test runs on specific projects. Unity and Tuanjie are experimental.

| Engine or target | What ran | Scope and requirements |
| --- | --- | --- |
| [Unreal Engine 5](ai-game-studio/references/unreal.md) | Restored the editor, project and caches. Captured 1080p Vulkan frames, edited Blueprints, ran Play In Editor (PIE), compiled C++ and launched a packaged Linux game. | Colab L4/T4, licensed UE 5.8.4 and a pinned project. Other projects need adaptation. Editor control needs the UE adapter. |
| [Godot](ai-game-studio/README.md#云端-godot-cpu-验收) | Edited a scene, imported assets, exported and ran a Linux executable on Colab CPU. Captured Vulkan frames on T4. Exported to Web on macOS. | Tested projects and matching templates. Android export has a worker but lacks a verified cloud run. |
| [Cocos Creator](ai-game-studio/references/platform-production.md) | Built a Cocos 3.8.8 Web runtime ZIP and checked WebGL frames. | Runtime only. Full Creator editor export is pending. The WeChat example is historical. |
| [LayaAir](ai-game-studio/references/platform-production.md) | Exported Web and WeChat projects with CLI 3.4.3 on macOS. Tested interaction in WebGL. | WeChat export does not confirm device behavior. |
| [Three.js · Babylon.js · Phaser](ai-game-studio/README.md#h5-本地构建与无头测试) | Verified click responses in each demo using hardware WebGL on T4 and software rendering on CPU. | Cloud runs use fixed demos. Locally, `h5-check` runs a trusted project’s existing npm build and test scripts. |
| [Unity](ai-game-studio/references/platform-production.md) | **Experimental.** Historical asset bundle and CLI checks. | No runnable Skill entry. Licensed Editor and Player builds unverified. |
| [Tuanjie Engine · 团结引擎](ai-game-studio/references/platform-production.md) | **Experimental.** CLI and bridge diagnostics. | No runnable Skill entry. Editor connection and builds unverified. |
| [WeChat Mini Games](ai-game-studio/README.md#微信小游戏本地构建) | Compiled a game offline with `miniprogram-ci` on macOS. | Local output only. Test in the WeChat host and on devices separately. |
| [TapTap Mini Games](ai-game-studio/references/platform-production.md) | Converted exported WeChat packages with the TapTap extension. | Package conversion only. TapTap client launch and touch input remain unverified. |

> “I changed one C++ file. Restore the UE5 build cache, check which files recompiled, and return the Linux build and its log.”

On the tested UE 5.8.4 project, the unchanged build took **5.88 seconds** with zero compile or link actions. The one-file edit took **12.14 seconds** with one compile and one link. These are build times after [environment recovery](#what-actually-ran-on-google-colab).

## Try it with your AI assistant

[Download the Skill](https://dragonkingio.github.io/ai-game-dev-assistant/skill.zip) · [SHA-256](https://dragonkingio.github.io/ai-game-dev-assistant/SHA256SUMS) · [MIT](https://dragonkingio.github.io/ai-game-dev-assistant/LICENSE.txt)

On **macOS or Linux**, install Git and Python 3.12 or later. Clone the repository and open its folder in your coding tool.

```sh
git clone --single-branch https://github.com/DragonKingIO/ai-game-dev-assistant.git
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

## Capability index

The **38 entries** in the [catalog](ai-game-studio/references/catalog.json) include verified operations, partially tested workflows and planning references. Run these commands from the repository root to check inputs, dependencies and test scope without starting a cloud runtime.

```sh
python3 ai-game-studio/scripts/studio.py plan ue5-compile
python3 ai-game-studio/scripts/studio.py plan godot-web
python3 ai-game-studio/scripts/studio.py plan h5-webgl
```

| Workflow | IDs for `plan` | Outputs and limits |
| --- | --- | --- |
| [UE5 · Editor and rendering](ai-game-studio/references/unreal.md) | `ue5-restore` · `ue5-render` · `ue5-mcp` · `ue5-pie` | Vulkan stills, editor control, Blueprint save and reopen, PIE |
| [UE5 · Builds](ai-game-studio/references/unreal.md) | `ue5-compile` · `ue5-package` | Cold, unchanged and incremental C++ builds, Linux packaging |
| [Godot](ai-game-studio/references/capabilities.md) | `godot-edit` · `godot-linux` · `godot-web` · `godot-android` | Scene edits, Linux and Web exports. Android cloud export pending |
| [H5 / WebGL](ai-game-studio/references/capabilities.md) | `h5-webgl` | Shared entry for Three.js, Babylon.js and Phaser |
| [Cocos · LayaAir](ai-game-studio/references/platform-production.md) | `cocos-web` · `cocos-wechat` · `laya-web` · `laya-wechat` | Web and WeChat targets. Cocos WeChat is reference only |
| [Mini games](ai-game-studio/references/platform-production.md) | `wechat-build` · `taptap-build` | Local WeChat compile and TapTap conversion |
| [Experimental engines](ai-game-studio/references/platform-production.md) | `unity` · `tuanjie` | Planning only |
| [Images](ai-game-studio/references/capabilities.md) | `sdxl` · `upscale` | SDXL with ComfyUI nodes on T4, Real-ESRGAN 4× on local CPU |
| [Image to 3D](ai-game-studio/references/capabilities.md) | `triposr` · `trellis` · `triposg` | TripoSR produced an importable GLB but missed the art target. TRELLIS v1 produced geometry only. TripoSG cloud run pending |
| [Blender and assets](ai-game-studio/references/capabilities.md) | `asset-check` · `blender-render` · `mesh-lod` · `pbr-animation` | GLB checks, Cycles CUDA or OptiX stills. LOD and PBR animation tested on specific assets |
| [Sculta](ai-game-studio/references/sculta.md) | `sculta` | Parametric modeling on CPU, with checked multi-part GLB export. Requires the standalone Sculta CLI. |
| [Character animation](ai-game-studio/references/rig.md) | `auto-rig` | A-pose humanoid GLB, skinning, motion transfer, optional CMU C3D, video capture and Rigify controls |
| [Audio](ai-game-studio/references/game-audio.md) | `music` · `sound-effects` · `kokoro` | Local loops and effects, [Kokoro](ai-game-studio/references/capabilities.md) speech from Mandarin phonemes on Colab CPU |
| [Google Drive](ai-game-studio/references/unattended-storage.md) | `drive-sync` · `drive-restore` | Snapshots and integrity checks. Generic cloud workers still need verification beyond specific workflows |
| [Model candidates](ai-game-studio/references/capabilities.md) | `trellis2` · `hunyuan3d` · `promo-video` | TRELLIS.2, Hunyuan3D and Wan video are unverified. No runnable Skill entry |

[Accounts and budgets](ai-game-studio/references/account-budget.md) · [Start, resume and release a workspace](ai-game-studio/references/compute.md) · [Large files](ai-game-studio/references/adaptive-workspace.md) · [Jobs and artifacts](ai-game-studio/README.md#账本平台构建与结果归档)

**Try these requests with your agent**

> “Read `ai-game-studio/SKILL.md`. I want Linux and Web exports of my Godot project. Check the editor version, templates and export presets first. List missing requirements without starting a runtime.”

> “Transfer the running jump to my character. Keep bone lengths fixed and check for elbow flips and foot sliding. Stop if the performer is obscured.”

[Motion capture](ai-game-studio/references/rig.md) accepts single-performer CMU C3D marker files. Experimental video input uses a local MediaPipe model and produces hip-relative body motion. Author world travel, grips and foot contacts in the shot.

> “Rig this A-pose humanoid GLB and transfer the first animation from my other GLB. Check foot placement and joint flips. Save a new file and keep the original.”

> “Take my packed Blender scene, check the active camera and dependencies, then estimate the T4 render budget. Wait for approval before allocating compute.”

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
