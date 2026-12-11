import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from blender_cache_preflight import Pin, ROOT_INTERNAL, inspect_source


def pin(data):
    return Pin(len(data), hashlib.sha256(data).hexdigest())


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.buffers = [b"ab", b"cd", b"ef", b"gh"]
        self.raw = b"".join(self.buffers)
        self.pin = pin(self.raw)
        self.pins = tuple((f"part{i}", pin(v)) for i, v in enumerate(self.buffers))
        self.blob = self.root.joinpath(*ROOT_INTERNAL, self.pin.sha256[:2], self.pin.sha256)
        self.blob.parent.mkdir(parents=True)

    def check(self, parts=None, mode="fixture"):
        return inspect_source(self.root, parts, mode, self.pin, self.pins)

    def make_parts(self):
        for (n, p), b in zip(self.pins, self.buffers):
            (self.root / n).write_bytes(b)

    def test_canonical_missing(self):
        code, o = self.check()
        self.assertEqual((code, o["canonical"]["status"]), (1, "missing"))

    def test_wrong_digest_same_size(self):
        self.blob.write_bytes(b"X" * len(self.raw))
        code, o = self.check()
        self.assertEqual((code, o["canonical"]["status"]), (1, "wrong_digest"))

    def test_wrong_size(self):
        self.blob.write_bytes(b"short")
        code, o = self.check()
        self.assertEqual((code, o["canonical"]["status"]), (1, "wrong_size"))

    def test_correct_canonical(self):
        self.blob.write_bytes(self.raw)
        code, o = self.check()
        self.assertEqual((code, o["result"], o["source_mode"]), (0, "canonical_source_verified", "fixture"))
        self.assertFalse(o["runtime_render_verified"])

    def test_parts_only(self):
        self.make_parts()
        code, o = self.check(self.root)
        self.assertEqual((code, o["result"], o["parts"]["combined_sha256"]),
                         (2, "parts_verified_canonical_unverified", self.pin.sha256))
        self.assertFalse(o["canonical_source_verified"])
        self.assertFalse(self.blob.exists())

    def test_bad_part_never_counts_as_ready(self):
        self.make_parts()
        (self.root / self.pins[-1][0]).write_bytes(b"xx")
        code, o = self.check(self.root)
        self.assertEqual((code, o["parts"]["files"][-1]["status"]), (1, "wrong_digest"))

    def test_report_mixed_sources(self):
        self.blob.write_bytes(self.raw)
        self.make_parts()
        (self.root / self.pins[-1][0]).unlink()
        code, o = self.check(self.root)
        self.assertEqual((code, o["canonical_source_verified"], o["parts"]["status"]), (1, True, "invalid"))

    def test_symlink_rejected(self):
        ordinary = self.root / "elsewhere"
        ordinary.write_bytes(self.raw)
        os.symlink(ordinary, self.blob)
        code, o = self.check()
        self.assertNotEqual(code, 0)
        self.assertFalse(o["canonical_source_verified"])

    def test_mount_gate(self):
        self.blob.write_bytes(self.raw)
        code, o = self.check(mode="mounted")
        self.assertEqual((code, o["canonical"]["status"]), (1, "not_a_mountpoint"))


if __name__ == "__main__":
    unittest.main()
