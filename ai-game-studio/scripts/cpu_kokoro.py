"""Fixed CPU synthesis acceptance using the pinned public Kokoro distribution."""
import array
import hashlib
import io
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import time
import urllib.request
import wave
import zipfile

ROOT = "https://huggingface.co/onnx-community/Kokoro-82M-v1.0-ONNX/resolve/1939ad2a8e416c0acfeecc08a694d14ef25f2231/"
FILES = {
    "tokenizer.json": (3497, "77a02c8e164413299b4b4c403b14f8e0e1c1b727db4d46a09d6327b861060a34"),
    "voices/zf_xiaobei.bin": (522240, "5dde6e1c9c4f12c8b327bc29c0cee361a23b52b952c04636858ba637ec66e640"),
    "onnx/model_quantized.onnx": (92361116, "fbae9257e1e05ffc727e951ef9b9c98418e6d79f1c9b6b13bd59f5c9028a1478"),
}
PHONEMES = "xa↗ŋpjau→ tjɛ↓nlja↘ŋ."


def bundle(output):
    here = Path(__file__).resolve()
    with zipfile.ZipFile(output, "x", zipfile.ZIP_DEFLATED) as z:
        z.write(here, "__main__.py")
        z.write(here.parents[1]/"modules/kokoro.py", "kokoro.py")


def materialize(cache):
    hits = 0
    for name, (size, sha) in FILES.items():
        path = cache/name
        if path.is_file() and path.stat().st_size == size and hashlib.sha256(path.read_bytes()).hexdigest() == sha:
            hits += 1
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
            tmp = Path(out.name)
        try:
            digest = hashlib.sha256()
            with urllib.request.urlopen(ROOT+name+"?download=true", timeout=45) as src, tmp.open("wb") as f:
                for data in iter(lambda: src.read(1 << 20), b""):
                    if f.tell()+len(data)>size:
                        raise ValueError("Model exceeds pinned size")
                    f.write(data)
                    digest.update(data)
            if tmp.stat().st_size!=size or digest.hexdigest()!=sha:
                raise ValueError("Model integrity check failed")
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)
    return hits


def validate(path):
    with zipfile.ZipFile(path) as z:
        if sum(i.file_size for i in z.infolist())>2<<20:
            raise ValueError("Oversized receipt")
        if z.namelist()==["failure.json"]:
            failure=json.loads(z.read("failure.json"))
            raise ValueError(f"Worker failed at {failure['stage']} ({failure['type']})")
        if sorted(z.namelist())!=["receipt.json","voice.wav"]:
            raise ValueError("Missing CPU audio evidence")
        row=json.loads(z.read("receipt.json"))
        audio=z.read("voice.wav")
    if (row["system"]!="Linux" or row["backend"]!=["CPUExecutionProvider"] or
            row["weights"]!={k:v[1] for k,v in FILES.items()} or row["cached_recheck"]!=len(FILES)
            or row["sha256"]!=hashlib.sha256(audio).hexdigest()):
        raise ValueError("Invalid backend, model or artifact receipt")
    with wave.open(io.BytesIO(audio)) as f:
        if (f.getnchannels(),f.getsampwidth(),f.getframerate())!=(1,2,24000) or not 2400<=f.getnframes()==row["frames"]<=240000:
            raise ValueError("Invalid speech format or duration")
        samples=array.array("h",f.readframes(f.getnframes()))
        if sys.byteorder!="little": samples.byteswap()
        if len(samples)!=row["frames"] or math.sqrt(sum(n*n for n in samples)/len(samples))<100:
            raise ValueError("Truncated or silent speech")
    return row


def main():
    output=Path(os.environ["STUDIO_OUTPUT"])
    cache=Path.home()/".cache/ai-game-studio/kokoro/1939ad2"
    stage="dependencies"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp=Path(tmp)
            deps=tmp/"deps"
            subprocess.run([sys.executable,"-m","pip","install","--disable-pip-version-check","--only-binary=:all:",
                            "--target",str(deps),"--no-deps","onnxruntime==1.23.2"],check=True,timeout=120)
            sys.path.insert(0,str(deps))
            from kokoro import synthesize
            stage="weights"
            started=time.monotonic()
            hits=materialize(cache)
            elapsed=time.monotonic()-started
            stage="inference"
            spec=tmp/"input.json"
            spec.write_text(json.dumps({"phonemes":PHONEMES}))
            wav=tmp/"voice.wav"
            result=synthesize(spec,cache,wav)
            stage="verify_cache"
            result.update(system=platform.system(),machine=platform.machine(),cache_hits=hits,
                          cached_recheck=materialize(cache),restore_s=round(elapsed,3),
                          weights={k:v[1] for k,v in FILES.items()},sha256=hashlib.sha256(wav.read_bytes()).hexdigest())
            with zipfile.ZipFile(output,"x") as z:
                z.write(wav,"voice.wav")
                z.writestr("receipt.json",json.dumps(result))
    except Exception as exc:
        if output.exists():raise
        with zipfile.ZipFile(output,"x") as z:
            z.writestr("failure.json",json.dumps(dict(stage=stage,type=type(exc).__name__,
                                                      http_status=getattr(exc,"code",None))))

if __name__=="__main__":
    main()
