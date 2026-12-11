"""Fixed read-only Colab CPU probe, uploaded only by the campaign CPU recipe."""
import json
import os
from pathlib import Path
import platform
import zipfile


def main():
    from google.colab import runtime

    if not os.environ.get("TBE_RUNTIME_ADDR") or not getattr(runtime, "_IS_EXTERNAL_COLAB", False):
        raise RuntimeError("Expected a hosted Colab runtime")
    if platform.system() != "Linux" or list(Path("/dev").glob("nvidia[0-9]*")):
        raise RuntimeError("Expected a Linux CPU runtime")
    cpus = len(os.sched_getaffinity(0))
    machine = platform.machine()
    if not cpus or not machine:
        raise RuntimeError("Missing CPU hardware information")
    drive = Path("/content/drive")
    mounted = os.path.ismount(drive) and (drive / "MyDrive").is_dir()
    if os.environ.get("STUDIO_REQUIRE_DRIVE") == "1" and not mounted:
        raise RuntimeError("Requested Drive mount is unavailable during CPU probe")
    receipt = {"recipe": "cpu-probe", "system": "Linux", "architecture": machine,
               "available_cpus": cpus, "colab_runtime": True, "drive_mounted": mounted}
    with zipfile.ZipFile(os.environ["STUDIO_OUTPUT"], "x") as result:
        result.writestr("receipt.json", json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    main()
