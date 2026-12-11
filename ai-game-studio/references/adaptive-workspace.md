# Stage a large artifact, or render a .blend through the standard CLI

Any terminal-capable assistant calls the same `scripts/studio.py`. This is an **owner-terminal** operation on an explicitly selected, already budgeted and supervised workspace. It does not start a replacement instance, enroll an identity, grant Drive access, change a quota, infer the authority to spend, or require a ChatGPT plugin. Do not send credentials, temporary Drive URLs, or inputs to a third-party relay.

## Render a private archive and user-owned packed scene

1. Have the official Blender **4.3.2 Linux x64** archive locally (including an authorized copy reconstructed with `studio.py portable blender-join`) and your packed .blend. The CLI independently checks the 368,852,356-byte archive against SHA-256 **4da1c956673c0485e63054e563ee69198cc8f80d8157dd7592dffc8a6a5592e6**. Set the scene hash from your trusted source.
2. Use an **existing authorized T4 workspace**. Inspect the official campaign using `python3 scripts/studio.py campaign --state "$STATE" workspace-status`. Copy the exact active workspace ID and check the selected account/hardware/budget. Starting or paying for a workspace is a separate explicit owner decision; never use task failure as permission for another one.
3. From the installed Skill root run:

```sh
python3 scripts/studio.py campaign --state "$STATE" workspace-blender \
  --id "$WORKSPACE_ID" --archive "$BLENDER_TAR_XZ" \
  --scene "$PACKED_BLEND" --scene-sha256 "$TRUSTED_SCENE_SHA256" \
  --output "$NEW_PNG" --release-on-finish
```

Supply an existing local directory for the output. This command stages and verifies all inputs via the official account-bound Colab CLI, runs only the packaged worker, asks Blender for Cycles CUDA on the assigned Tesla T4 with .blend script auto-execution disabled, validates the returned PNG, and stops/reconciles **that same ID**. With `--release-on-finish` the CLI also requests release on validation failure or Ctrl-C after it has taken exclusive control and authenticated the workspace. Without that flag, it preserves the owner’s existing workspace for same-ID recovery or further work; its original metered supervisor/deadline still applies. Always issue `workspace-stop --id "$WORKSPACE_ID"` when finished with a retained workspace and check the final campaign status and provider rate. `workspace-status` alone is not billing evidence.

Only call success after seeing the matching local PNG, scene/archive pin, Cycles device/backend and final release evidence. If a retained workspace is interrupted, **repeat the same invocation/ID**, not workspace-start. A durable local intent records each PUT before it goes out. Unknown acknowledgements are probed on the original remote by exact byte count and SHA; a verified matching write is adopted, missing/partial data gets a fresh immutable name. Checking an already published artifact for the same digest does not re-upload. The render has a session/input/worker-specific exclusive claim; a lost download or acknowledgement does not spawn a second render. If a claim remains inconclusive after the bounded wait, stop the exact ID; automatic replay on a new session is intentionally unavailable.

## Stage a verified large file without rendering

```sh
python3 scripts/studio.py campaign --state "$STATE" workspace-stage \
  --id "$WORKSPACE_ID" --input "$LOCAL_FILE" --sha256 "$TRUSTED_SHA256" \
  --artifact input-model.bin
```

Returns a JSON receipt only after the **assembled remote file** matches the entire local pin. No overwrite of different content; the same request is idempotent. Single filenames only; `ags-` is reserved for internal transactions. Current supported size is 1 byte to 2 GiB, subject to remaining session time and disk. Adaptive transfer starts at 1 MiB, operates between 0.5 and 2 MiB, and re-estimates remaining time after 8 MiB. A six-minute finish reserve, bounded retries and the supervisor budget/deadline can stop it earlier. It intentionally does not transfer an OS tree, grant cross-account access, or prove a native Drive mount. Surface any quota, lease, or throughput error rather than retrying allocation.

## Evidence boundary

The earlier separate V2 acceptance run transferred a verified private archive and rendered a real frame on a Tesla T4. The **shipped entry points** are validated against the same corruption, timeout and recovery cases using deterministic fixtures through the real CLI and campaign dispatch. That is not a new hosted GPU run; no new CU was requested for integration.
