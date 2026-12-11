"""Host-only checks. No Godot binary or provider call."""
import hashlib
from pathlib import Path
import struct
import tempfile
import unittest
import zipfile

import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import godot_receipt as validate
import godot_fixture as worker
import cpu_godot


class Offline(unittest.TestCase):
    def test_native_bundle_keeps_fixed_entry_point(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "worker.pyz"
            cpu_godot.bundle(path, native=True)
            with zipfile.ZipFile(path) as bundle:
                self.assertEqual(bundle.read("__main__.py"), b"from cpu_godot import main\nmain(native=True)\n")
            self.assertLess(validate.NATIVE_ARCHIVE_LIMIT, 128 << 20)

    def test_template_rejects_wrong_architecture(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "templates.tpz"
            from unittest.mock import patch

            with zipfile.ZipFile(path, "x") as bundle:
                bundle.writestr("templates/linux_release.x86_64", bytes(64))
            with patch.object(worker, "LINUX_TEMPLATE_BYTES", 64), self.assertRaisesRegex(ValueError, "x86_64"):
                worker.install_template(path, Path(tmp))

    def test_range_response_must_match_before_reading_a_body(self):
        from unittest.mock import MagicMock, patch

        for status, message in ((200, "ignored template range"), (206, "Unexpected Godot template range")):
            with self.subTest(status=status):
                reply = MagicMock(status=status)
                reply.__enter__.return_value = reply
                reply.geturl.return_value = "https://example.org/official-release"
                reply.headers = {"Content-Range": f"bytes 1-7/{validate.TEMPLATE_BYTES}"}
                with patch.object(cpu_godot.urllib.request, "urlopen", return_value=reply):
                    with self.assertRaisesRegex(ValueError, message):
                        cpu_godot.template_chunk((0, 7))
                reply.read.assert_not_called()

    def test_fixed_input_rejects_substitute(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "input.zip"
            p.write_bytes(b"not the editor")
            with self.assertRaisesRegex(ValueError, "ZIP size"):
                worker.install_editor(p, Path(tmp))

    def test_validator_rejects_extra_or_missing_members(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "result.zip"
            with zipfile.ZipFile(path, "x") as z:
                z.writestr("fixture.pck", b"GDPC")
            with self.assertRaisesRegex(ValueError, "result members"):
                validate.validate(path)

    def test_pck_directory_and_corruption(self):
        name, payload = b"demo", b"demo payload"
        base = 112
        offset = base + len(payload)
        header = struct.pack("<4s5I2Q", b"GDPC", 4, 4, 7, 2, 2, base, offset)
        table = struct.pack("<II", 1, len(name)) + name + struct.pack(
            "<QQ16sI", 0, len(payload), hashlib.md5(payload).digest(), 0)
        pack = header.ljust(base, b"\0") + payload + table
        self.assertEqual(validate.pck_members(pack), {"demo"})
        with self.assertRaisesRegex(ValueError, "checksum"):
            validate.pck_members(pack[:base] + b"!" + pack[base+1:])
        with self.assertRaises(ValueError):
            validate.pck_members(pack[:-1])
