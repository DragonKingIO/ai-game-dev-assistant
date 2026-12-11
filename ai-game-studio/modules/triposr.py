"""Single centered foreground image to a vertex-color GLB using a staged TripoSR."""
import json
import os
from pathlib import Path
import tempfile
import time


def main():
    import numpy as np
    from PIL import Image
    import torch
    import trimesh
    from tsr.system import TSR
    from omegaconf import OmegaConf
    from skimage.measure import marching_cubes

    weights = Path(os.getenv("STUDIO_TRIPOSR", "models/triposr")).resolve(strict=True)
    config = OmegaConf.load(weights / "config.yaml")
    OmegaConf.resolve(config)
    model = TSR(config)
    model.load_state_dict(torch.load(weights / "model.ckpt", map_location="cpu", weights_only=True))
    model.eval().to("cuda")
    model.renderer.set_chunk_size(8192)
    rgba = Image.open(os.environ["STUDIO_INPUT"]).convert("RGBA")
    image = Image.new("RGB", rgba.size, (128, 128, 128))
    image.paste(rgba, mask=rgba.getchannel("A"))
    with torch.inference_mode():
        scene = model([image], device="cuda")[0]
        if not scene.is_cuda:
            raise RuntimeError("TripoSR scene encoding did not use CUDA")
        radius = model.renderer.cfg.radius
        axis = torch.linspace(-radius, radius, 128, device="cuda")
        grid = torch.stack(torch.meshgrid(axis, axis, axis, indexing="ij"), -1).reshape(-1, 3)
        density = torch.cat([model.renderer.query_triplane(model.decoder, pts, scene)["density_act"].cpu()
                             for pts in grid.split(8192)]).reshape(128, 128, 128).numpy()
        started = time.monotonic()
        verts, faces, _, _ = marching_cubes(density, level=25, allow_degenerate=False)
        extraction_seconds = time.monotonic() - started
        verts = verts * (2 * radius / 127) - radius
        pts = torch.from_numpy(verts.copy()).to("cuda")
        colors = torch.cat([model.renderer.query_triplane(model.decoder, block, scene)["color"].cpu()
                            for block in pts.split(8192)]).numpy()
    mesh = trimesh.Trimesh(verts, faces, vertex_colors=np.uint8(np.clip(colors, 0, 1)*255), process=True)
    if mesh.volume < 0:
        mesh.invert()
    if len(mesh.faces) == 0 or not np.isfinite(mesh.vertices).all():
        raise ValueError("Empty or nonfinite reconstruction")
    dest = Path(os.environ["STUDIO_OUTPUT"])
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        glb = Path(tmp) / "model.glb"
        mesh.export(glb)
        glb.replace(dest)
    receipt = os.environ.get("STUDIO_TRIPO_BACKEND_RECEIPT")
    if receipt:
        Path(receipt).write_text(json.dumps({
            "inference_device": scene.device.type,
            "mesh_backend": "skimage.measure.marching_cubes/cpu",
            "mesh_seconds": extraction_seconds,
        }))


if __name__ == "__main__":
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    main()
