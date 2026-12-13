"""Exercise the native CLI when installed, including refusal and edit cases."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts/studio.py"
BINARY = os.environ.get("STUDIO_SCULTA") or shutil.which("sculta") or Path.home()/".local/bin/sculta"


class ScultaTests(unittest.TestCase):
    def run_cli(self, *args, success=True, **env):
        result = subprocess.run([sys.executable, "-B", CLI, *args], env={**os.environ, **env},
                                capture_output=True, text=True, timeout=75)
        self.assertEqual(result.returncode, 0 if success else 2, result.stderr)
        return json.loads(result.stdout if success else result.stderr)

    def test_optional(self):
        info = self.run_cli("plan", "用参数化建模制作收音机")
        self.assertEqual(info["candidates"][0]["id"], "sculta")
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)/"missing.glb"
            err = self.run_cli("sculta", ROOT/"examples/sculta/radio.sculta", "--output", output,
                               success=False, STUDIO_SCULTA=str(Path(tmp).resolve()/"missing"))
            self.assertIn("STUDIO_SCULTA", err["error"])
            self.assertFalse(output.exists())

    @unittest.skipUnless(Path(BINARY).is_file(), "optional native Sculta CLI")
    def test_scene_edit_isolated_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            src = p/"radio.sculta"
            original = (ROOT/"examples/sculta/radio.sculta").read_text()
            values = []
            for count in (13, 9):
                src.write_text(original.replace("ribs = 13", f"ribs = {count}"))
                out = p/f"radio {count}.glb"
                args = ("sculta",src,"--output",out)
                report = self.run_cli(*args)
                self.assertFalse(report["allocated"])
                self.assertEqual(report["parts_checked"],44)
                self.assertEqual(report["sha256"],hashlib.sha256(out.read_bytes()).hexdigest())
                values.append(report["asset"]["triangles"])
                self.run_cli(*args,success=False)
                self.assertEqual(report["sha256"],hashlib.sha256(out.read_bytes()).hexdigest())
            self.assertGreater(values[0],values[1])
            src.write_text('copy = load("'+out.as_posix()+'")')
            failure = self.run_cli("sculta",src,"--output",p/"copy.glb",success=False)
            self.assertIn("Sculta export failed",failure["error"])
            self.assertFalse((p/"copy.glb").exists())
