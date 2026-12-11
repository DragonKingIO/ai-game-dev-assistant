# Above the Clouds · Recreate the pagoda and sound workflow

[中文](README.zh-CN.md) · [Play the film with sound](lingxiao.mp4) · [Receipts and file hashes](receipts.json) · [Project home](../../README.md)

A sword rider dives through a mountain pass and crosses three golden gates. This 24-second cinematic uses a six-story pagoda as a repeated landmark. You can reproduce **the model conversion and three sound effects** with the same source asset.

| Time | What to watch or listen for | How it was made |
| --- | --- | --- |
| 00:00–00:06 | The camera pulls away from the rider into a wide descent. | An agent wrote the character geometry, moving fabric, terrain and chase camera for this shot. |
| 00:07–00:12 | Look for the lit windows and curved eaves coming out of the clouds. | The Skill ran Blender in the background. The renderer used geometry from its exported glTF and binary buffer. |
| 00:12–00:16 | Listen for a sweep, a low impact and a bright short note. | Three local Skill presets were layered at the gates around 6.6, 12 and 16.5 seconds. The score was composed separately. |
| 00:17–00:24 | A formation of light trails splits around the rider. | A separate Metal renderer on an Apple M4 produced 576 frames at 1920 × 1080, with four samples per frame. The repository copy is 720p. |

## Run from the repository root

Use Python 3.12+ on macOS or Linux. Each output must be new. The WAV steps work without Blender. For the model step, make sure `blender --version` works in the same terminal.

```sh
out=$(mktemp -d)
python3 ai-game-studio/scripts/studio.py game-audio --preset whoosh --output "$out/whoosh.wav"
python3 ai-game-studio/scripts/studio.py game-audio --preset impact --output "$out/impact.wav"
python3 ai-game-studio/scripts/studio.py game-audio --preset pickup --output "$out/pickup.wav"
python3 ai-game-studio/scripts/studio.py exchange-file --format gltf examples/lingxiao/pagoda.glb "$out/tower.zip"
python3 -m zipfile -e "$out/tower.zip" "$out/model"
echo "$out"
```

Listen to the WAVs in the printed folder. Open `model/model.gltf` with `model.bin` beside it. Compare `model/receipt.json` with [our run](receipts.json).

**Expected results.** Blender 5.3.0 read one mesh and reimported one mesh with 32,912 triangles. Vertex counts changed from 25,302 to 66,938. Matching triangle counts verify a narrow geometry check. Inspect materials and shading separately. Other Blender versions can produce different bytes. The audio files are mono, 16-bit, 48 kHz, lasting 0.45, 0.34 and 0.46 seconds respectively.

**Scope.** These commands use 0 Colab compute units. The flight is a rendered shot. The camera, custom scene renderer, music and edit are separate production work. The core Skill does not generate a finished game or this entire movie from one prompt. For actual cloud runs, see the [evidence index](../../ai-game-studio/references/portable-evidence.json).
