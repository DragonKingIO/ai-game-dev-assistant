"""Shape-only TripoSG with sequential DINOv2, DiT, VAE loading and CPU meshing."""
import gc
import os
from pathlib import Path
import tempfile


def main():
    import numpy as np
    from PIL import Image
    import torch
    import trimesh
    from skimage.measure import marching_cubes
    from transformers import BitImageProcessor, Dinov2Model
    from triposg.models.transformers.triposg_transformer import TripoSGDiTModel
    from triposg.models.autoencoders.autoencoder_kl_triposg import TripoSGVAEModel
    from triposg.schedulers.scheduling_rectified_flow import RectifiedFlowScheduler

    weights = Path(os.getenv("STUDIO_TRIPOSG", "models/triposg")).resolve(strict=True)
    def load(cls, folder):
        return cls.from_pretrained(str(weights/folder), torch_dtype=torch.float16, local_files_only=True).eval().to("cuda")

    rgba = Image.open(os.environ["STUDIO_INPUT"]).convert("RGBA")
    image = Image.new("RGB", rgba.size, "white")
    image.paste(rgba, mask=rgba.getchannel("A"))
    with torch.inference_mode():
        encoder = load(Dinov2Model, "image_encoder_dinov2")
        prep = BitImageProcessor.from_pretrained(str(weights/"feature_extractor_dinov2"), local_files_only=True)
        pixels = prep(image, return_tensors="pt").pixel_values.to("cuda", dtype=torch.float16)
        emb = encoder(pixels).last_hidden_state
        emb = torch.cat([torch.zeros_like(emb), emb])
        del encoder, pixels
        gc.collect()
        torch.cuda.empty_cache()
        dit = load(TripoSGDiTModel, "transformer")
        scheduler = RectifiedFlowScheduler.from_pretrained(str(weights/"scheduler"), local_files_only=True)
        scheduler.set_timesteps(36, device="cuda")
        latent = torch.randn((1, 2048, dit.config.in_channels), device="cuda", dtype=torch.float16,
                             generator=torch.Generator(device="cuda").manual_seed(42))
        for t in scheduler.timesteps:
            pred = dit(torch.cat([latent, latent]), t.expand(2), encoder_hidden_states=emb,
                       attention_kwargs=None, return_dict=False)[0]
            u, c = pred.chunk(2)
            latent = scheduler.step(u + 7*(c-u), t, latent, return_dict=False)[0].to(torch.float16)
        del dit, emb, pred, u, c
        gc.collect()
        torch.cuda.empty_cache()
        vae = load(TripoSGVAEModel, "vae")
        axis = torch.linspace(-1.005, 1.005, 128)
        pts = torch.stack(torch.meshgrid(axis, axis, axis, indexing="ij"), -1).reshape(1, -1, 3)
        sdf = vae.decode(latent, sampled_points=pts, num_chunks=2048, to_cpu=True).sample.float().reshape(128, 128, 128).numpy()
    v, f, _, _ = marching_cubes(sdf, level=0)
    if not len(f) or not np.isfinite(v).all():
        raise ValueError("Invalid mesh")
    mesh = trimesh.Trimesh(v*(2.01/127)-1.005, f, process=False)
    if mesh.is_watertight and mesh.volume < 0:
        mesh.invert()
    dest = Path(os.environ["STUDIO_OUTPUT"])
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        p = Path(tmp)/"shape.glb"
        mesh.export(p)
        p.replace(dest)


if __name__ == "__main__":
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    main()
