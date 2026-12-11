"""Run the fixed Real-ESRGAN general-x4v3 model on CPU."""
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import resource
import tempfile
import time


WEIGHT_SHA256 = "8dc7edb9ac80ccdc30c3a5dca6616509367f05fbc184ad95b731f05bece96292"
WEIGHT_BYTES = 4885111


def upscale(source_path, weight_path, dest):
    started = time.monotonic()
    if os.path.lexists(dest):
        raise FileExistsError(dest)
    with weight_path.open("rb") as stream:
        checkpoint = stream.read(WEIGHT_BYTES + 1)
    if len(checkpoint) != WEIGHT_BYTES or hashlib.sha256(checkpoint).hexdigest() != WEIGHT_SHA256:
        raise ValueError("Incorrect general-x4v3 checkpoint")

    import numpy as np
    from PIL import Image
    import torch
    from torch import nn
    from torch.nn import functional as F

    # Fixed SRVGGNetCompact variant only. Real-ESRGAN's BSD notice is shipped
    # in references/realesrgan-license.md. Body keys match the upstream weights.
    class GeneralX4(nn.Module):
        def __init__(self):
            super().__init__()
            layers = []
            for index in range(33):
                layers.extend([nn.Conv2d(3 if index == 0 else 64, 64, 3, padding=1), nn.PReLU(64)])
            layers.append(nn.Conv2d(64, 48, 3, padding=1))
            self.body = nn.Sequential(*layers)

        def forward(self, x):
            residual = F.pixel_shuffle(self.body(x), 4)
            return residual + F.interpolate(x, scale_factor=4, mode="nearest")

    torch.set_num_threads(4)
    model = GeneralX4().cpu().eval()
    model.load_state_dict(torch.load(io.BytesIO(checkpoint), map_location="cpu", weights_only=True)["params"])
    image_data = source_path.read_bytes()
    input_sha256 = hashlib.sha256(image_data).hexdigest()
    with Image.open(io.BytesIO(image_data)) as decoded:
        image = decoded.convert("RGB")
    source = torch.from_numpy(np.array(image)).permute(2, 0, 1)[None].float() / 255
    inference_started = time.monotonic()
    with torch.inference_mode():
        result = model(source)
    inference_s = time.monotonic() - inference_started
    pixels = result[0].clamp(0, 1).permute(1, 2, 0).mul(255).round().byte().numpy()
    output = Image.fromarray(pixels)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        temporary_output = Path(tmp) / "upscaled.png"
        output.save(temporary_output)
        output_sha256 = hashlib.sha256(temporary_output.read_bytes()).hexdigest()
        os.link(temporary_output, dest)
    return dict(model="realesr-general-x4v3", backend="PyTorch CPU", device=str(result.device),
                torch=str(torch.__version__), system=platform.system(), architecture=platform.machine(),
                input_px=list(image.size), output_px=list(output.size), input_sha256=input_sha256,
                output_sha256=output_sha256, weight_sha256=WEIGHT_SHA256,
                inference_s=round(inference_s, 3), elapsed_s=round(time.monotonic() - started, 3),
                peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1024 if platform.system() == "Linux" else 1),
                output=str(dest))


def main():
    weight = Path(os.getenv("STUDIO_REALESRGAN", "models/realesr-general-x4v3.pth"))
    print(json.dumps(upscale(Path(os.environ["STUDIO_INPUT"]), weight, Path(os.environ["STUDIO_OUTPUT"]))))


if __name__ == "__main__":
    main()
