"""Finite, message-free diagnostics for the SDXL object worker and its child."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys

STAGES = frozenset("""
    read_tickets runtime validate_objects validate_object check_disk cold_restore resume_partial
    verified_read stage_checkpoint sdxl_inference setup_venv setup_source setup_dependencies
    cuda_init comfy_imports checkpoint_load conditioning sampling vae_decode image_write
    metrics write_output unknown
""".split())
REASONS = frozenset("""
    CalledProcessError ModuleNotFoundError ImportError RuntimeError CUDAOutOfMemory
    ValueError TypeError OSError FileNotFoundError PermissionError JSONDecodeError
    KeyError AttributeError MemoryError Failure UnknownError
""".split())
MODULES = frozenset("""
    torch torchvision torchaudio torchsde av transformers tokenizers huggingface_hub
    safetensors einops scipy sentencepiece kornia kornia_rs trampoline numpy PIL
    folder_paths nodes comfy comfy_api yaml aiohttp psutil tqdm sqlalchemy alembic
    pydantic pydantic_settings spandrel soundfile
""".split())


def failure(stage, exc):
    reason = type(exc).__name__
    torch = sys.modules.get("torch")
    oom = getattr(getattr(torch, "cuda", None), "OutOfMemoryError", None)
    if isinstance(oom, type) and isinstance(exc, oom):
        reason = "CUDAOutOfMemory"
    record = dict(status="failed", stage=stage if stage in STAGES else "unknown",
                  reason=reason if reason in REASONS else "UnknownError",
                  returncode=exc.returncode if isinstance(exc, subprocess.CalledProcessError) else None)
    if isinstance(exc, ImportError) and isinstance(exc.name, str):
        module = exc.name.partition(".")[0]
        if module in MODULES:
            record["module"] = module
    return record


def valid(record):
    fields = {"status", "stage", "reason", "returncode"}
    return (isinstance(record, dict) and set(record) in (fields, fields | {"module"})
            and record["status"] == "failed"
            and isinstance(record["stage"], str) and record["stage"] in STAGES
            and isinstance(record["reason"], str) and record["reason"] in REASONS
            and (record["returncode"] is None or (type(record["returncode"]) is int
                                                  and -255 <= record["returncode"] <= 255))
            and ("module" not in record or (isinstance(record["module"], str) and record["module"] in MODULES)))


def write(path, record):
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(record))
    pending.replace(path)


def mark(path, stage):
    write(path, {"stage": stage})


def collect(path, exc, fallback):
    try:
        if path.stat().st_size > 512:
            return failure(fallback, exc)
        record = json.loads(path.read_bytes())
        if valid(record):
            if isinstance(exc, subprocess.CalledProcessError):
                record["returncode"] = exc.returncode
            return record
        if isinstance(record, dict) and set(record) == {"stage"} and record["stage"] in STAGES:
            fallback = record["stage"]
    except (OSError, ValueError, TypeError):
        pass
    return failure(fallback, exc)


if __name__ == "__main__":
    script = sys.argv[1]
    sys.argv[:] = [script]
    path = Path(os.environ["STUDIO_SDXL_DIAGNOSTIC"])
    try:
        runpy.run_path(script, run_name="__main__")
    except Exception as exc:
        write(path, collect(path, exc, "cuda_init"))
        sys.exit(1)
