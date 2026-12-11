"""Focused CPU-only checks of the diagnostic boundary. No provider calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "modules")]
import cloud_acceptance as cloud
import l4_object
import sdxl_diagnostics as diag


class Diagnostics(unittest.TestCase):
    def test_setup_stages(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            status = work / "status.json"
            for command, stage in (("venv", "setup_venv"), ("fetch", "setup_source"),
                                   ("install", "setup_dependencies")):
                def run(argv, **kwargs):
                    if command in argv:
                        raise subprocess.CalledProcessError(23, argv, stderr=b"PRIVATE")
                with self.subTest(stage=stage), patch.object(subprocess, "run", run), patch.object(
                        subprocess, "check_output", return_value=cloud.COMFY_REV), self.assertRaises(
                        subprocess.CalledProcessError) as error:
                    cloud.setup_historical("sdxl", {"diagnostic": status}, work)
                self.assertEqual(diag.collect(status, error.exception, "unknown"), dict(
                    status="failed", stage=stage, reason="CalledProcessError", returncode=23))

    def test_child_to_verified_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            status = work / "status.json"
            script = work / "inference.py"
            archive = work / "out.zip"
            for stage, code, reason, module in (
                ("checkpoint_load", "raise ModuleNotFoundError('PRIVATE', name='safetensors.torch')",
                 "ModuleNotFoundError", "safetensors"),
                ("comfy_imports", "raise ImportError('PRIVATE', name='/PRIVATE')", "ImportError", None),
                ("sampling", "import types\nclass OOM(RuntimeError): pass\n"
                 "sys.modules['torch']=types.SimpleNamespace(cuda=types.SimpleNamespace(OutOfMemoryError=OOM))\n"
                 "raise OOM('PRIVATE')", "CUDAOutOfMemory", None),
                ("vae_decode", "os._exit(31)", "CalledProcessError", None),
            ):
                script.write_text("import os, sys\nfrom pathlib import Path\nimport sdxl_diagnostics as d\n"
                                  f"d.mark(Path(os.environ['STUDIO_SDXL_DIAGNOSTIC']), {stage!r})\n" + code)
                with self.subTest(stage=stage), self.assertRaises(subprocess.CalledProcessError) as error:
                    subprocess.run([sys.executable, "-B", diag.__file__, str(script)], check=True,
                                   env=dict(os.environ, STUDIO_SDXL_DIAGNOSTIC=str(status)))
                failure = diag.collect(status, error.exception, "unknown")
                def fail(context):
                    context["failure"] = failure
                    raise error.exception
                with patch.object(l4_object, "run", fail), patch.dict(os.environ, STUDIO_OUTPUT=str(archive)):
                    l4_object.main()
                with zipfile.ZipFile(archive) as z:
                    raw = z.read("receipt.json")
                self.assertNotIn(b"PRIVATE", raw)
                self.assertNotIn(str(work).encode(), raw)
                self.assertEqual(json.loads(raw).get("module"), module)
                for hardware in ("L4", "T4"):
                    with self.assertRaisesRegex(ValueError, f"{hardware} failed: {stage} / {reason}"):
                        l4_object.verify(archive, hardware=hardware)

    def test_real_infer_wrapper_reports_comfy_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            tree = work / "comfy"
            tree.mkdir()
            (tree / "torch.py").write_text("class cuda:\n"
                "    get_device_name = staticmethod(lambda: 'NVIDIA T4')\n"
                "    synchronize = reset_peak_memory_stats = staticmethod(lambda: None)\n")
            (tree / "folder_paths.py").write_text("raise ModuleNotFoundError('PRIVATE', name='av')\n")
            status = work / "status.json"
            profile = {"diagnostic": status}
            def setup(name, profile, folder):
                return sys.executable, tree
            with patch.dict(os.environ, STUDIO_EXPECT_GPU="T4"), self.assertRaises(
                    subprocess.CalledProcessError) as error:
                cloud.infer("sdxl", profile, work, work / "input", work / "output", setup=setup)
            self.assertEqual(diag.collect(status, error.exception, "unknown"), dict(
                stage="comfy_imports", status="failed", reason="ModuleNotFoundError", module="av", returncode=1))

    def test_reject_unlisted_data(self):
        base = diag.failure("sampling", RuntimeError("PRIVATE"))
        for change in ({"stage": "private"}, {"reason": "private"}, {"module": "private"},
                       {"stderr": "private"}, {"module": ["private"]}):
            self.assertFalse(diag.valid(dict(base, **change)))


if __name__ == "__main__":
    unittest.main()
