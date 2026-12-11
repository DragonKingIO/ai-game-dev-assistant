"""Exercise PNG geometry, the existing inspect tool workflow, and byte receipts."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
import zlib
from unittest.mock import patch

from make_fixture import triangle
from test_mcp import READY, call

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import asset_preview
import job_service


def pixels(png):
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    offset = 8
    raw = bytearray()
    while offset < len(png):
        size, tag = struct.unpack_from(">I4s", png, offset)
        payload = png[offset+8:offset+8+size]
        assert struct.unpack_from(">I", png, offset+8+size)[0] == zlib.crc32(tag+payload)
        if tag == b"IHDR":
            assert struct.unpack(">IIBBBBB", payload) == (256, 256, 8, 0, 0, 0, 0)
        if tag == b"IDAT":
            raw.extend(payload)
        offset += size + 12
    image = zlib.decompress(raw)
    assert len(image) == 256 * 257 and not any(image[::257])
    return [image[i+1:i+257] for i in range(0, len(image), 257)]


def square(index):
    glb = triangle()
    length = struct.unpack_from("<I", glb, 12)[0]
    doc = json.loads(glb[20:20+length])
    doc["accessors"][0]["count"] = 4
    doc["bufferViews"][0]["byteLength"] = doc["bufferViews"][1]["byteOffset"] = 48
    doc["buffers"][0]["byteLength"] = 54
    meta = json.dumps(doc).encode()
    meta += b" " * (-len(meta) % 4)
    binary = struct.pack("<12f3H2x", 0,0,0, 1,0,0, 0,1,0, 1,1,0, *index)
    return (struct.pack("<4sIII4s", b"glTF", 2, 28+len(meta)+len(binary), len(meta), b"JSON")
            + meta + struct.pack("<I4s", len(binary), b"BIN\0") + binary)


class PreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        env = patch.dict(os.environ, STUDIO_JOB_STATE=str(self.folder/"jobs"), PYTHONDONTWRITEBYTECODE="1")
        env.start()
        self.addCleanup(env.stop)

    def completed(self, operation, **args):
        job = job_service.call("job_submit", dict(operation=operation, **args))
        self.assertTrue(job["ok"], job)
        key = {"job_id": job["job_id"]}
        for _ in range(200):
            state = job_service.call("job_status", key)
            if state["status"] not in job_service.LIVE:
                self.assertEqual(state["status"], "succeeded")
                return key
            time.sleep(.02)
        self.fail("Job remained active")

    def mcp(self, *args):
        requests = READY + [call(i+10, "job_result", value) for i, value in enumerate(args)]
        wire = "".join(json.dumps(r) + "\n" for r in requests)
        raw = subprocess.check_output([sys.executable, "-B", str(SCRIPTS/"mcp_server.py"), "--zero-cu"],
                                      input=wire, text=True, timeout=10)
        return [json.loads(line)["result"] for line in raw.splitlines()[1:]]

    def test_existing_catalog_and_explicit_preview(self):
        job = self.completed("fixture")
        inspect = self.completed("inspect", source_job_id=job["job_id"])
        original, auto, direct = self.mcp(job, inspect, dict(job, preview="png"))
        self.assertEqual(len(original["content"]), 1)
        glb = json.loads(original["content"][0]["text"])
        self.assertEqual(base64.b64decode(glb["data_base64"]), triangle())
        raw, receipt, image = auto["content"]
        self.assertEqual(json.loads(raw["text"])["filename"], "inspection.json")
        self.assertEqual(json.loads(base64.b64decode(json.loads(raw["text"])["data_base64"]))["asset"]["triangles"], 1)
        self.assertEqual(image["type"], "image")
        self.assertEqual(image["mimeType"], "image/png")
        self.assertEqual(image, direct["content"][1])
        data = base64.b64decode(image["data"], validate=True)
        for entry in [json.loads(receipt["text"]), json.loads(direct["content"][0]["text"])]:
            self.assertEqual(entry["data_base64"], image["data"])
            self.assertEqual(entry["bytes"], len(data))
            self.assertEqual(entry["sha256"], hashlib.sha256(data).hexdigest())
            self.assertEqual(entry["report"]["source_sha256"], glb["sha256"])
        rows = pixels(data)
        self.assertEqual(rows[200][40], 139)
        self.assertEqual(rows[40][200], 24)

    def test_owner_archived_png_returns_native_image_without_duplicate_base64(self):
        png, _ = asset_preview.render(triangle())
        digest = hashlib.sha256(png).hexdigest()
        key = {"job_id": "a" * 32}
        folder = job_service.root() / key["job_id"]
        folder.mkdir(mode=0o700)
        stored = folder / "acceptance.zip"

        def archive_bytes(data):
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w") as archive:
                archive.writestr("front.png", data)
                archive.writestr("unlisted.png", png)
            return buffer.getvalue()

        raw = archive_bytes(png)
        job_service.studio.publish(stored, raw)
        job_service.compute.save(folder / "state.json", dict(
            **key, operation="cloud", status="succeeded", logs=[], archive_source={},
            report={"artifacts": {"front.png": {"bytes": len(png), "sha256": digest}}},
            metadata={"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}))
        result, traversal, unlisted, mixed = self.mcp(
            dict(key, artifact="front.png"), dict(key, artifact="../front.png"),
            dict(key, artifact="unlisted.png"), dict(key, artifact="front.png", preview="png"))
        self.assertFalse(result["isError"])
        self.assertTrue(all(reply["isError"] for reply in (traversal, unlisted, mixed)))
        receipt, image = result["content"]
        payload = json.loads(receipt["text"])
        self.assertNotIn("data_base64", payload)
        self.assertEqual((payload["sha256"], payload["width"], payload["height"]), (digest, 256, 256))
        self.assertEqual((image["type"], image["mimeType"]), ("image", "image/png"))
        self.assertEqual(base64.b64decode(image["data"], validate=True), png)

        tampered = archive_bytes(png[:-1] + bytes([png[-1] ^ 1]))
        self.assertEqual(len(tampered), len(raw))
        stored.write_bytes(tampered)
        rejected, = self.mcp(dict(key, artifact="front.png"))
        self.assertTrue(rejected["isError"])
        self.assertEqual(len(rejected["content"]), 1)
        self.assertIn("checksum changed", rejected["content"][0]["text"])

    def test_indices_select_geometry(self):
        for indices, inside, outside in [((0,1,2),(40,200),(200,40)), ((1,2,3),(200,40),(40,200))]:
            path = self.folder/"square.glb"
            path.write_bytes(square(indices))
            job = job_service.import_asset(path)
            self.assertTrue(job["ok"], job)
            result = job_service.call("job_result", {"job_id": job["job_id"], "preview": "png"})
            rows = pixels(base64.b64decode(result["data_base64"]))
            self.assertEqual(rows[inside[1]][inside[0]], 139)
            self.assertEqual(rows[outside[1]][outside[0]], 24)

    def test_rejects_invalid_and_changed_source(self):
        job = self.completed("fixture")
        for args in [dict(job, preview="jpeg"), dict(job, preview="png", offset=job_service.PAGE),
                     dict(job, preview="png", path="/file"), {"job_id":"../outside", "preview":"png"}]:
            self.assertFalse(job_service.call("job_result", args)["ok"])
        archive = self.completed("backup", source_job_id=job["job_id"])
        self.assertFalse(job_service.call("job_result", dict(archive, preview="png"))["ok"])
        (self.folder/"jobs"/job["job_id"]/"asset.glb").write_bytes(square((1,2,3)))
        self.assertFalse(job_service.call("job_result", dict(job, preview="png"))["ok"])

    def test_mesh_limits_and_unrenderable_inspection(self):
        with self.assertRaises(ValueError):
            asset_preview.render(bytes(asset_preview.MAX_BYTES+1))
        with patch.object(asset_preview, "MAX_VERTICES", 2), self.assertRaises(ValueError):
            asset_preview.render(triangle())
        mesh = bytearray(triangle())
        struct.pack_into("<f", mesh, len(mesh)-44, float("nan"))
        path = self.folder/"nonfinite.glb"
        path.write_bytes(mesh)
        job = job_service.import_asset(path)
        inspect = self.completed("inspect", source_job_id=job["job_id"])
        original, denied = self.mcp(inspect, dict(inspect, preview="png"))
        self.assertFalse(original["isError"])
        self.assertEqual(len(original["content"]), 1)
        self.assertTrue(denied["isError"])


if __name__ == "__main__":
    unittest.main()
