"""Exercise the standalone adapter using a real owner-supplied offline TapTap extension."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = os.environ.get("STUDIO_TAPTAP_EXTENSION")


@unittest.skipUnless(EXTENSION, "set STUDIO_TAPTAP_EXTENSION to the preinstalled TapTap extension")
class TapTapAdapter(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.input = self.root / "wx source.zip"
        self.output = self.root / "game.zip"

    def project(self, extra=None):
        with zipfile.ZipFile(self.input, "w") as z:
            z.writestr("game.js", "const state = wx.getSystemInfoSync();")
            z.writestr("game.json", json.dumps({"deviceOrientation": "landscape"}))
            z.writestr("assets/nested/data.bin", bytes(range(256)))
            for name, data in (extra or {}).items():
                z.writestr(name, data)

    def invoke(self):
        return subprocess.run([sys.executable, "-B", str(ROOT / "modules/taptap_convert.py"),
                               "--extension", EXTENSION, "--input", str(self.input),
                               "--output", str(self.output), "--version", "2.4.1"], capture_output=True, text=True)

    def test_converted_payload_and_no_overwrite(self):
        self.project()
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt["output_sha256"], hashlib.sha256(self.output.read_bytes()).hexdigest())
        with zipfile.ZipFile(self.output) as z:
            cfg = json.loads(z.read("game.json"))
            self.assertEqual((cfg["deviceOrientation"], cfg["productVersion"]), ("landscape", "2.4.1"))
            self.assertEqual(z.read("assets/nested/data.bin"), bytes(range(256)))
            self.assertIn(b"wx.getSystemInfoSync", z.read("game.js"))
        self.assertNotEqual(self.invoke().returncode, 0)
        self.assertEqual(receipt["output_sha256"], hashlib.sha256(self.output.read_bytes()).hexdigest())

    def test_sdk_root_entries(self):
        with zipfile.ZipFile(self.input, "w") as z:
            z.writestr("./", b"")
            z.writestr("./game.js", "const state = wx.getSystemInfoSync();")
            z.writestr("./game.json", "{}")
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_sdk_root_alias_collision(self):
        self.project({"./game.js": "duplicate"})
        self.assertNotEqual(self.invoke().returncode, 0)
        self.assertFalse(self.output.exists())

    def test_partial_babel_conversion_is_not_published(self):
        self.project({"broken.js": "const a = ;"})
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Incomplete Babel conversion", result.stderr)
        self.assertFalse(self.output.exists())

    def test_unsupported_plugin_is_not_silently_dropped(self):
        with zipfile.ZipFile(self.input, "w") as z:
            z.writestr("game.js", "console.log(1)")
            z.writestr("game.json", '{"plugins":{"example":{"version":"1.0","provider":"example"}}}')
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("skipped a required project plugin", result.stderr)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
