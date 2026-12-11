"""Render-window telemetry tests with a local stand-in for nvidia-smi."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import t4_godot_vulkan as godot

GPU = {"gpu": "Tesla T4", "vram_mib": 15360}


class GodotGPUSampling(unittest.TestCase):
    def test_summary_matches_the_raw_device_samples(self):
        raw = b"0, Tesla T4, 24, 0\n0, Tesla T4, 530, 88\n0, Tesla T4, 330, [N/A]\n"
        metrics = godot._summarize_gpu_samples(raw, GPU)
        self.assertEqual(metrics, {"status": "sampled", "interval_ms": 200, "samples": 3,
                                   "sampled_peak_vram_mib": 530, "utilization_samples": 2,
                                   "sampled_peak_utilization_percent": 88})
        data = {godot.GPU_SAMPLES: raw}
        godot._check_gpu_sampling({"gpu_sampling": metrics}, data, GPU)
        with self.assertRaisesRegex(ValueError, "differs"):
            godot._check_gpu_sampling({"gpu_sampling": metrics | {"sampled_peak_vram_mib": 500}}, data, GPU)
        with self.assertRaisesRegex(ValueError, "unexpected legacy"):
            godot._check_gpu_sampling({}, data, GPU)
        godot._check_gpu_sampling({}, {}, GPU)

    def test_rejects_mixed_devices_and_out_of_range_values(self):
        for raw in (
            b"0, Tesla T4, 42, 6\n1, Tesla T4, 430, 90\n",
            b"0, NVIDIA L4, 333, 89\n",
            b"0, Tesla T4, 16000, 1\n",
            b"0, Tesla T4, 112, 105\n",
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                godot._summarize_gpu_samples(raw, GPU)

    def test_sampler_lifetime_and_missing_sampler(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            sampler = work / "nvidia-smi"
            sampler_pid = work / "sampler.pid"
            sampler.write_text(f"#!{sys.executable}\n"
                               "import os, time\n"
                               "from pathlib import Path\n"
                               "Path(os.environ['STUDIO_TEST_SAMPLER_PID']).write_text(str(os.getpid()))\n"
                               "while True:\n"
                               "    print('0, Tesla T4, 400, 20', flush=True)\n"
                               "    time.sleep(0.05)\n")
            sampler.chmod(0o700)
            env = dict(os.environ, PATH=str(work), STUDIO_TEST_SAMPLER_PID=str(sampler_pid))
            # The stand-in renderer waits for one observation, then exits.
            command = [sys.executable, "-c", """
import time
from pathlib import Path
path = Path("gpu-samples.csv")
deadline = time.monotonic() + 4
while path.stat().st_size == 0 and time.monotonic() < deadline:
    time.sleep(0.02)
assert path.stat().st_size > 0
"""]
            summary, raw = godot._sampled_render(command, work, env, work / "render.log",
                                                 time.monotonic() + 8, GPU)
            self.assertTrue(raw)
            self.assertEqual(summary["sampled_peak_vram_mib"], 400)
            self.assertEqual(summary["sampled_peak_utilization_percent"], 20)
            self.assertEqual((work / godot.GPU_SAMPLES).read_bytes(), raw)
            with self.assertRaises(ProcessLookupError):
                os.kill(int(sampler_pid.read_text()), 0)
            (work / godot.GPU_SAMPLES).unlink()
            sampler.unlink()
            summary, raw = godot._sampled_render([sys.executable, "-c", "print('render finished')"],
                                                 work, env, work / "no-sampler.log", time.monotonic() + 5, GPU)
            self.assertIsNone(raw)
            self.assertEqual(summary["reason"], "sampler_start_failed")
            godot._check_gpu_sampling({"gpu_sampling": summary}, {}, GPU)
