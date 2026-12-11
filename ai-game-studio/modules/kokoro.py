"""Phoneme JSON to a mono 24 kHz WAV using staged Kokoro INT8 and a preset voice."""
import json
import os
from pathlib import Path
import tempfile
import wave
import time


def synthesize(source, model, dest):
    import numpy as np
    import onnxruntime as ort

    spec = json.loads(source.read_bytes())
    phonemes = spec["phonemes"]
    vocab = json.loads((model / "tokenizer.json").read_bytes())["model"]["vocab"]
    tokens = [vocab[c] for c in phonemes]
    styles = np.fromfile(model / "voices/zf_xiaobei.bin", dtype="<f4").reshape(-1, 256)
    if not 0 < len(tokens) < min(len(styles), 511):
        raise ValueError("Phoneme sequence outside supported length")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    start = time.monotonic()
    session = ort.InferenceSession(str(model / "onnx/model_quantized.onnx"), sess_options=options,
                                   providers=["CPUExecutionProvider"])
    loaded = time.monotonic()
    pcm = session.run(None, {session.get_inputs()[0].name: np.array([[0, *tokens, 0]], dtype=np.int64),
                             "style": styles[len(tokens):len(tokens)+1],
                             "speed": np.array([1], dtype=np.float32)})[0].reshape(-1)
    if not pcm.size or not np.isfinite(pcm).all() or not np.any(pcm):
        raise ValueError("Invalid waveform")
    inferred = time.monotonic()
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        path = Path(tmp) / "voice.wav"
        with wave.open(str(path), "wb") as out:
            out.setparams((1, 2, 24000, 0, "NONE", "PCM"))
            out.writeframes(np.rint(np.clip(pcm, -1, 1)*32767).astype("<i2").tobytes())
        os.link(path, dest)
    return dict(backend=session.get_providers(), model_load_s=round(loaded-start, 4),
                inference_s=round(inferred-loaded, 4), frames=int(pcm.size), hz=24000)


def main():
    # The staged worker owns its output and allows atomic replacement.
    dest = Path(os.environ["STUDIO_OUTPUT"])
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        out = Path(tmp) / "output.wav"
        synthesize(Path(os.environ["STUDIO_INPUT"]), Path(os.getenv("STUDIO_KOKORO", "models/kokoro")), out)
        out.replace(dest)


if __name__ == "__main__":
    main()
