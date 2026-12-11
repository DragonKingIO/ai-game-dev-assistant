"""First-generation TRELLIS local mesh decoder, with the historical HF DINO adapter.

Use a filename distinct from the upstream trellis package on sys.path.
"""
import json
import os
from pathlib import Path
import tempfile
import time


def main():
    from PIL import Image
    import numpy as np
    import torch
    import trimesh
    from torchvision import transforms
    from transformers import AutoModel
    from trellis import models
    from trellis.pipelines import TrellisImageTo3DPipeline, samplers
    from trellis.pipelines.base import Pipeline

    class Registers(torch.nn.Module):
        def __init__(self, path):
            super().__init__()
            self.encoder = AutoModel.from_pretrained(path, local_files_only=True, trust_remote_code=False)

        def forward(self, image, is_training=True):
            return {"x_prenorm": self.encoder(image, output_hidden_states=True).hidden_states[-1]}

    metrics = os.environ.get("STUDIO_TRELLIS_METRICS")
    if metrics:
        if torch.cuda.device_count() != 1 or torch.cuda.get_device_name(0) != "NVIDIA L4":
            raise RuntimeError("Expected a single CUDA NVIDIA L4")
        torch.cuda.reset_peak_memory_stats()
    started = time.monotonic()
    root = Path(os.getenv("STUDIO_TRELLIS", "models/trellis")).resolve(strict=True)
    args = json.loads((root / "pipeline.json").read_bytes())["args"]
    components = {"image_cond_model": Registers(str(root / "dinov2"))}
    for key in ("sparse_structure_flow_model", "sparse_structure_decoder", "slat_flow_model", "slat_decoder_mesh"):
        prefix = Path(args["models"][key]).name
        if not (root / (prefix + ".safetensors")).is_file():
            raise FileNotFoundError(prefix)
        components[key] = models.from_pretrained(str(root / prefix))
    pipe = TrellisImageTo3DPipeline()
    Pipeline.__init__(pipe, components)
    pipe.image_cond_model_transform = transforms.Normalize([.485, .456, .406], [.229, .224, .225])
    pipe.rembg_session = None
    for key in ("sparse_structure_sampler", "slat_sampler"):
        cfg = args[key]
        setattr(pipe, key, getattr(samplers, cfg["name"])(**cfg["args"]))
        setattr(pipe, key + "_params", cfg["params"])
    pipe.slat_normalization = args["slat_normalization"]
    image = Image.open(os.environ["STUDIO_INPUT"]).convert("RGBA")
    if image.getchannel("A").getextrema() != (0, 255):
        raise ValueError("Provide a cutout with transparent background and opaque foreground")
    pipe.cuda()
    with torch.inference_mode():
        result = pipe.run(image, num_samples=1, seed=42, formats=["mesh"], preprocess_image=True,
                          sparse_structure_sampler_params={"steps": 8}, slat_sampler_params={"steps": 8})["mesh"][0]
    vertices = result.vertices.detach().cpu().numpy()
    faces = result.faces.detach().cpu().numpy()
    colors = result.vertex_attrs
    if not len(faces) or not np.isfinite(vertices).all():
        raise ValueError("Invalid mesh")
    if colors is not None:
        colors = np.uint8(255 * colors[:, :3].detach().float().cpu().numpy().clip(0, 1))
    mesh = trimesh.Trimesh(vertices, faces, vertex_colors=colors, process=False)
    dest = Path(os.environ["STUDIO_OUTPUT"])
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        path = Path(tmp) / "model.glb"
        mesh.export(path)
        path.replace(dest)
    if metrics:
        torch.cuda.synchronize()
        Path(metrics).write_text(json.dumps(dict(device=torch.cuda.get_device_name(0), cuda=torch.version.cuda,
            torch=str(torch.__version__), peak_allocated_bytes=torch.cuda.max_memory_allocated(),
            inference_seconds=time.monotonic() - started, seed=42)))


if __name__ == "__main__":
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    main()
