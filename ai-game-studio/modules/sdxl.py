"""Prompt JSON to PNG, using ComfyUI native nodes and a staged SDXL checkpoint."""
import json
import os
from pathlib import Path
import tempfile


def stage(name):
    path = os.environ.get("STUDIO_SDXL_DIAGNOSTIC")
    if path:
        from sdxl_diagnostics import mark
        mark(Path(path), name)


def main():
    stage("comfy_imports")
    import folder_paths
    import nodes
    import numpy as np
    from PIL import Image
    import torch

    stage("checkpoint_load")
    request = json.loads(Path(os.environ["STUDIO_INPUT"]).read_bytes())
    prompt = request["prompt"]
    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("A nonempty prompt is required")
    weights = Path(os.getenv("STUDIO_SDXL_WEIGHTS", "models/checkpoints")).resolve(strict=True)
    checkpoint = "sd_xl_base_1.0.safetensors"
    if not (weights / checkpoint).is_file():
        raise FileNotFoundError(checkpoint)
    folder_paths.add_model_folder_path("checkpoints", str(weights), is_default=True)
    with torch.inference_mode():
        model, clip, vae = nodes.CheckpointLoaderSimple().load_checkpoint(checkpoint)
        stage("conditioning")
        pos = nodes.CLIPTextEncode().encode(clip, prompt)[0]
        neg = nodes.CLIPTextEncode().encode(clip, request.get("negative", ""))[0]
        latent = nodes.EmptyLatentImage().generate(896, 768, 1)[0]
        stage("sampling")
        sample = nodes.KSampler().sample(model, int(request.get("seed", 42)), 23, 6,
                                         "euler", "normal", pos, neg, latent)[0]
        stage("vae_decode")
        pixels = nodes.VAEDecode().decode(vae, sample)[0][0].detach().cpu().numpy()
    stage("image_write")
    if not np.isfinite(pixels).all():
        raise ValueError("Nonfinite generated pixels")
    dest = Path(os.environ["STUDIO_OUTPUT"])
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        frame = Path(tmp) / "frame.png"
        Image.fromarray(np.uint8(np.clip(pixels, 0, 1) * 255)).save(frame)
        frame.replace(dest)
    stage("metrics")


if __name__ == "__main__":
    main()
