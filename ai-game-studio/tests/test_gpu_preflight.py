"""Offline fixtures only. No CLI process is launched."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import gpu_preflight as probe


class ProbeTests(unittest.TestCase):
    def simulate(self, gpu="G4", name="NVIDIA RTX PRO 6000 Blackwell Server Edition",
                 rate="2.00", end="ep", cc="12.0", memory=4096, count="1"):
        args = SimpleNamespace(session="fixture", gpu=gpu, max_cu_per_hour=3,
            window_cu=0.1, min_cc="8.0", min_vram_mib=4096)
        def rows(ep):
            return f"[fixture] {ep} | Hardware: {gpu} | Shape: std"
        meter = f"Current balance: 1.00 compute units\nUsage rate: {rate}/hr\nActive assignments: {count}"
        result = dict(smi=name, cuda_name=name, capability=cc, smi_mib=8192, cuda_mib=memory)
        replies = [rows("ep"), meter, "STUDIO_GPU "+json.dumps(result), meter, rows(end)]
        with patch.object(probe.compute, "cli", side_effect=replies) as cli:
            try:
                return probe.sample(args, Path("."))
            finally:
                calls = [item.args[1][0] for item in cli.call_args_list]
                self.assertNotIn("new", calls)
                self.assertLessEqual(calls.count("exec"), 1)
                if rate in ("0.00", "3.00") or count != "1":
                    self.assertNotIn("exec", calls)

    def test_model_and_thresholds(self):
        for gpu, name in (("G4", "NVIDIA RTX PRO 6000 Blackwell Server Edition"),
                          ("A100", "NVIDIA A100-SXM4-40GB"), ("H100", "NVIDIA H100 PCIe"),
                          ("L4", "NVIDIA L4"), ("T4", "Tesla T4")):
            self.assertTrue(self.simulate(gpu, name)["passed"])
        self.assertFalse(self.simulate(memory=4095)["passed"])
        self.assertFalse(self.simulate(cc="7.5")["passed"])

    def test_closed(self):
        for kwargs in (dict(rate="0.00"), dict(rate="3.00"), dict(count="2"),
                       dict(end="another"), dict(name="G4"), dict(name="Tesla T4")):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.simulate(**kwargs)
