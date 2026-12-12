"""Offline tests. Run with TMPDIR pointing to the approved scratch directory."""
import base64
from concurrent.futures import ThreadPoolExecutor
import copy
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "modules"))
import rig_glb as glb


P = [[-.25, 0, 0], [.5, 0, 0], [0, 1.125, .25]]
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
                       "+A8AAQUBAScY42YAAAAASUVORK5CYII=")


def fixture():
    # Offsets are nonzero at both levels. Index bytes end two bytes before GLB padding.
    vertices = b"".join(struct.pack("<2H3f4B", i*1200, i*64, *p, i, 128, 255, 255) for i, p in enumerate(P))
    binary = PNG + vertices + struct.pack("<3H", 0, 2, 1)
    doc = {
        "asset": {"version": "2.0"}, "buffers": [{"byteLength": len(binary)}],
        "bufferViews": [
            {"buffer": 0, "byteOffset": len(PNG), "byteLength": 60, "byteStride": 20, "target": 34962},
            {"buffer": 0, "byteOffset": len(PNG)+60, "byteLength": 6, "target": 34963},
            {"buffer": 0, "byteLength": len(PNG)}],
        "accessors": [
            {"bufferView": 0, "byteOffset": 4, "type": "VEC3", "componentType": 5126, "count": 3,
             "min": [-.25, 0, 0], "max": [.5, 1.125, .25]},
            {"bufferView": 0, "byteOffset": 16, "type": "VEC4", "componentType": 5121,
             "normalized": True, "count": 3},
            {"bufferView": 1, "type": "SCALAR", "componentType": 5123, "count": 3},
            {"bufferView": 0, "type": "VEC2", "componentType": 5123, "normalized": True, "count": 3}],
        "images": [{"bufferView": 2, "mimeType": "image/png"}], "textures": [{"source": 0}],
        "materials": [{"name": "藍", "emissiveTexture": {"index": 0}}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "COLOR_0": 1, "TEXCOORD_0": 3},
                                    "indices": 2, "material": 0}]}],
        "nodes": [{"children": [1]}, {"mesh": 0}], "scenes": [{"nodes": [0]}], "scene": 0,
    }
    return doc, binary


def pack(doc, binary):
    meta = json.dumps(doc).encode() if isinstance(doc, dict) else doc
    meta += b" " * (-len(meta) % 4)
    binary += bytes(-len(binary) % 4)
    return (struct.pack("<4sIII4s", b"glTF", 2, 28+len(meta)+len(binary), len(meta), b"JSON")
            + meta + struct.pack("<I4s", len(binary), b"BIN\0") + binary)


def rig():
    # The first child references a later parent and Root has a nonzero offset.
    bones = [["Root", -1, [1, 2, 3], [1, 2.5, 3]],
             ["Tip", 2, [1.25, 4, 3], [1.25, 4.5, 3]],
             ["Hips", 0, [1, 3, 3], [1.25, 4, 3]]]
    ids = np.array([[1, 2, 0, 1], [0, 1, 2, 0], [2, 1, 2, 0]])
    w = np.array([[.2, .3, .1, .4], [1, 0, 0, 0], [.6, .39999, 0, 0]])
    return bones, ids, w


def motion():
    t = np.array([0., .1, .25, .75])
    tr = np.arange(36, dtype=float).reshape(4, 3, 3) / 100
    q = np.tile([0., 0., 0., 2.], (4, 3, 1))
    q[:, 1, 2] = [0., .2, .4, .5]
    q[1, 0] *= -1
    q[1:3, 1] *= -1
    q[::2, 2] *= -1
    return t, tr, q


class ContainerTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(self.work.cleanup)
        self.path = Path(self.work.name) / "test.glb"

    def test_independent_glb_and_exclusive_write(self):
        d, b = fixture()
        self.path.write_bytes(pack(d, b))
        self.assertEqual(glb.read(self.path), (d, b))
        with self.assertRaises(FileExistsError):
            glb.write(self.path, d, b)
        self.assertEqual(self.path.read_bytes(), pack(d, b))
        self.path.unlink()
        self.assertIsNone(glb.write(self.path, d, b))
        raw = self.path.read_bytes()
        self.assertEqual(struct.unpack_from("<4sII", raw), (b"glTF", 2, len(raw)))
        self.assertTrue(raw.endswith(b + b"\0\0"))
        self.assertEqual(glb.read(self.path), (d, b))

    def test_no_clobber_on_racing_writers(self):
        def attempt(i):
            d, b = fixture()
            d["asset"]["generator"] = str(i)
            try:
                glb.write(self.path, d, b)
                return str(i)
            except FileExistsError:
                return None

        with ThreadPoolExecutor(max_workers=4) as pool:
            winners = list(filter(None, pool.map(attempt, range(10))))
        self.assertEqual(winners, [glb.read(self.path)[0]["asset"]["generator"]])
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_failed_write_cleans_up_and_does_not_follow_symlink(self):
        for method in ("fsync", "link"):
            with patch.object(os, method, side_effect=OSError("fault")), self.assertRaises(OSError):
                glb.write(self.path, *fixture())
            self.assertEqual(list(self.path.parent.iterdir()), [])
        if hasattr(os, "symlink"):
            target = self.path.with_name("absent")
            try:
                self.path.symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest("filesystem does not allow symlinks")
            with self.assertRaises(FileExistsError):
                glb.write(self.path, *fixture())
            self.assertTrue(self.path.is_symlink())
            self.assertFalse(target.exists())

    def test_invalid_chunks_and_json(self):
        d, b = fixture()
        raw = pack(d, b)
        for bad in (raw[:9], b"xxxx"+raw[4:], raw[:4]+b"\1"+raw[5:], raw[:-1],
                    raw[:12]+b"\xff"*4+raw[16:], raw[:16]+b"BIN\0"+raw[20:],
                    raw.replace(b"BIN\0", b"JSON", 1), raw[:-1]+b"X",
                    pack(b'{"asset":1,"asset":2}', b), pack(b'\xff', b)):
            self.path.write_bytes(bad)
            with self.assertRaises(ValueError):
                glb.read(self.path)

    def test_invalid_metadata_fails_before_bin_payload(self):
        for change in ({"extensionsRequired": ["FAKE_unknown_layout"]},
                       {"images": [{"uri": "file:///no-external.png"}]},
                       {"bufferViews": [{"buffer": 0, "byteLength": 10000}]}):
            d, b = fixture()
            d.update(change)
            raw = pack(d, b)
            self.path.write_bytes(raw)
            with self.path.open("rb") as file:
                with patch("builtins.open") as op:
                    op.return_value.__enter__.return_value = Mock(wraps=file)
                    with self.assertRaises(ValueError):
                        glb.read(self.path)
                self.assertLessEqual(file.tell(), len(raw)-len(b)-2)

    def test_bounds_and_unsupported_inputs(self):
        cases = [
            ("buffers", 0, {"uri": "../off-disk.bin"}), ("images", 0, {"uri": "https://invalid/"}),
            ("materials", 0, {"emissiveTexture": {"index": 8}}),
            ("images", 0, {"bufferView": 3}), ("textures", 0, {"source": -1}),
            ("buffers", 0, {"byteLength": 1}), ("bufferViews", 0, {"byteLength": 59}),
            ("bufferViews", 1, {"byteLength": 7}), ("bufferViews", 1, {"buffer": 1}),
            ("bufferViews", 0, {"byteStride": 8}), ("bufferViews", 0, {"byteStride": 17}),
            ("accessors", 0, {"sparse": {}}), ("accessors", 0, {"count": 2**32-1}),
            ("accessors", 0, {"normalized": True}), ("accessors", 0, {"bufferView": -1}),
            ("accessors", 0, {"byteOffset": 2}), ("accessors", 0, {"componentType": 5124}),
            ("accessors", 0, {"count": True}), ("scenes", 0, {"nodes": [1]}),
            ("nodes", 1, {"children": [0]}), ("nodes", 0, {"children": [1, 1]}),
            ("nodes", 0, {"extensions": {"EXT_mesh_gpu_instancing": {}}}),
            ("meshes", 0, {"extensions": {"KHR_draco_mesh_compression": {}}}),
        ]
        for section, i, change in cases:
            d, b = fixture()
            d[section][i].update(change)
            self.path.write_bytes(pack(d, b))
            with self.subTest(section=section, change=change), self.assertRaises(ValueError):
                glb.read(self.path)
        self.path.unlink()
        with self.assertRaises(ValueError):
            glb.write(self.path, d, b)
        self.assertFalse(self.path.exists())

    def test_animated_roundtrip(self):
        d, b = glb.bind(*fixture(), *rig())
        animated = glb.add_motion(d, b, "行走", *motion())
        glb.write(self.path, *animated)
        self.assertEqual(glb.read(self.path), animated)


class GeometryTests(unittest.TestCase):
    def test_interleaved_and_editable_mesh(self):
        d, b = fixture()
        p, faces = glb.mesh(d, b)
        np.testing.assert_array_equal(p, P)
        np.testing.assert_array_equal(faces, [[0, 2, 1]])
        self.assertEqual(p.dtype, np.float32)
        self.assertEqual(faces.dtype.kind, "i")
        self.assertEqual(glb.access(d, b, 2).shape, (3, 1))
        colors = glb.access(d, b, 1)
        self.assertEqual(colors.dtype, np.float32)
        np.testing.assert_allclose(colors[1], np.array([1, 128, 255, 255])/255)
        p[:] = 42
        faces[:] = 5
        np.testing.assert_array_equal(glb.access(d, b, 0), P)
        np.testing.assert_array_equal(glb.access(d, b, 2).ravel(), [0, 2, 1])
        del d["meshes"][0]["primitives"][0]["indices"]
        d["nodes"][0]["matrix"] = np.eye(4).ravel().tolist()
        d["nodes"][1]["rotation"] = [0, 0, 0, -1]
        np.testing.assert_array_equal(glb.mesh(d, b)[1], [[0, 1, 2]])

    def test_signed_normalization_and_padded_matrix(self):
        for code, fmt, mx in ((5120, "b", 127), (5122, "h", 32767), (5123, "H", 65535)):
            vals = [-mx-1, -mx, 0, mx] if fmt != "H" else [0, 1, 128, mx]
            b = struct.pack("<4"+fmt, *vals)
            d = {"buffers": [{"byteLength": len(b)}], "bufferViews": [{"buffer": 0, "byteLength": len(b)}],
                 "accessors": [{"type": "SCALAR", "componentType": code, "normalized": True,
                                "count": 4, "bufferView": 0}]}
            np.testing.assert_allclose(glb.access(d, b, 0).ravel(), np.maximum(-1, np.array(vals)/mx))
        b = bytes([1, 2, 3, 0, 4, 5, 6, 0, 7, 8, 9, 0])*2
        b = b[:-1]
        d["buffers"][0]["byteLength"] = d["bufferViews"][0]["byteLength"] = len(b)
        d["accessors"][0] = {"type": "MAT3", "componentType": 5121, "count": 2, "bufferView": 0}
        np.testing.assert_array_equal(glb.access(d, b, 0), [range(1, 10)]*2)

    def test_direct_access_fails_closed(self):
        d, b = fixture()
        for i in (-1, 4, None, True, 1.0):
            with self.assertRaises(ValueError):
                glb.access(d, b, i)
        with self.assertRaises(ValueError):
            glb.access(d, b[:-1], 0)
        d["accessors"][0]["sparse"] = {}
        with self.assertRaisesRegex(ValueError, "sparse"):
            glb.access(d, b, 0)
        del d["accessors"][0]["sparse"], d["accessors"][0]["bufferView"]
        with self.assertRaisesRegex(ValueError, "bufferView"):
            glb.access(d, b, 0)

    def test_refuse_transformed_or_ambiguous_geometry(self):
        for mutate in (
            lambda d: d["meshes"].append(d["meshes"][0]),
            lambda d: d["meshes"][0]["primitives"].append(d["meshes"][0]["primitives"][0]),
            lambda d: d["meshes"][0]["primitives"][0].update(mode=5),
            lambda d: d["meshes"][0]["primitives"][0].update(targets=[{"POSITION": 0}]),
            lambda d: d["meshes"][0]["primitives"][0]["attributes"].update(JOINTS_0=1),
            lambda d: d["nodes"].append({"mesh": 0}),
            lambda d: d["nodes"][0].update(translation=[0, .001, 0]),
            lambda d: d["nodes"][1].update(rotation=[.1, 0, 0, 1]),
            lambda d: d["nodes"][1].update(scale=[100, 100, 100]),
            lambda d: d["nodes"][1].update(matrix=[0]*16),
            lambda d: d["accessors"][1].update(count=2),
            lambda d: d["accessors"][2].update(count=2),
            lambda d: d["accessors"][2].update(normalized=True),
        ):
            d, b = fixture()
            mutate(d)
            with self.subTest(line=mutate.__code__.co_firstlineno), self.assertRaises(ValueError):
                glb.mesh(d, b)
        d, b = fixture()
        with self.assertRaisesRegex(ValueError, "index"):
            glb.mesh(d, b[:-2] + struct.pack("<H", 3))
        bad = bytearray(b)
        struct.pack_into("<f", bad, len(PNG)+4, np.nan)
        with self.assertRaisesRegex(ValueError, "non-finite"):
            glb.mesh(d, bad)


class RigTests(unittest.TestCase):
    def test_bind_inverse_and_preservation(self):
        d, b = fixture()
        bones, ids, w = rig()
        original = copy.deepcopy(d)
        w.flags.writeable = ids.flags.writeable = False
        out, blob = glb.bind(d, b, bones, ids, w)
        self.assertEqual(d, original)
        self.assertTrue(blob.startswith(b))
        self.assertEqual(out["bufferViews"][:3], d["bufferViews"])
        self.assertEqual(out["accessors"][:4], d["accessors"])
        for key in ("materials", "images", "textures"):
            self.assertEqual(out[key], d[key])
        attrs = out["meshes"][0]["primitives"][0]["attributes"]
        self.assertEqual((attrs["POSITION"], attrs["COLOR_0"]), (0, 1))
        self.assertTrue(all(v["byteOffset"] % 4 == 0 for v in out["bufferViews"][3:]))
        self.assertEqual(out["nodes"][1]["skin"], 0)
        self.assertEqual(out["scenes"][0]["nodes"], [0, 2])
        sk = out["skins"][0]
        self.assertEqual(sk["skeleton"], 2)
        self.assertEqual(sk["joints"], [2, 3, 4])
        self.assertEqual(out["nodes"][2]["children"], [4])
        self.assertEqual(out["nodes"][4]["children"], [3])
        ibm = glb.access(out, blob, sk["inverseBindMatrices"])
        for i, (_, parent, head, tail) in enumerate(bones):
            joint = out["nodes"][sk["joints"][i]]
            self.assertEqual(joint["extras"]["tail"], tail)
            self.assertEqual(joint["rotation"], [0, 0, 0, 1])
            local = np.array(head) - (bones[parent][2] if parent != -1 else 0)
            np.testing.assert_array_equal(joint["translation"], local)
            world = np.eye(4)
            world[:3, 3] = head
            np.testing.assert_allclose(world @ ibm[i].reshape(4, 4, order="F"), np.eye(4))
        j = glb.access(out, blob, attrs["JOINTS_0"])
        weights = glb.access(out, blob, attrs["WEIGHTS_0"])
        self.assertEqual(j.dtype, np.uint8)
        self.assertEqual(weights.dtype, np.float32)
        np.testing.assert_allclose(weights.sum(1), 1, atol=2e-7)
        np.testing.assert_allclose(weights[0], [.6, .3, .1, 0])
        np.testing.assert_array_equal(j[0], [1, 2, 0, 0])
        with self.assertRaisesRegex(ValueError, "unskinned"):
            glb.mesh(out, blob)
        with self.assertRaises(ValueError):
            glb.bind(out, blob, bones, ids, w)

    def test_large_skin_and_four_distinct_influences(self):
        bones = [["Root", -1, [0]*3, [0, 1, 0]]]
        bones.extend([[str(i), i-1, [0, i, 0], [0, i+1, 0]] for i in range(1, 257)])
        ids = np.tile([0, 1, 255, 256], (3, 1))
        w = np.tile([.1, .2, .3, .4], (3, 1))
        d, b = fixture()
        del d["scene"], d["scenes"]
        out, blob = glb.bind(d, b, bones, ids, w)
        attrs = out["meshes"][0]["primitives"][0]["attributes"]
        actual = glb.access(out, blob, attrs["JOINTS_0"])
        self.assertEqual(actual.dtype, np.uint16)
        np.testing.assert_array_equal(actual, ids)
        np.testing.assert_allclose(glb.access(out, blob, attrs["WEIGHTS_0"]), w)
        self.assertEqual(out["scenes"], [{"nodes": [0, 2]}])

    def test_reject_bad_bones_ids_weights(self):
        d, b = fixture()
        bones, ids, w = rig()
        for i, k, bad in ((0, 0, "Hips"), (0, 1, 0), (2, 1, 1), (1, 1, 3), (2, 1, -1),
                          (1, 0, "Root"), (1, 1, False), (1, 2, [0]*2), (2, 3, [0, np.nan, 0])):
            changed = copy.deepcopy(bones)
            changed[i][k] = bad
            with self.subTest(i=i, k=k, bad=bad), self.assertRaises(ValueError):
                glb.bind(d, b, changed, ids, w)
        for invalid in (ids[:, :3], ids.astype(float), ids-1, ids+1, ids.astype("u8")+2**32):
            with self.assertRaises(ValueError):
                glb.bind(d, b, bones, invalid, w)
        for invalid in (w[:, :3], w.astype(int), w*.9, -w, w*1.1, w*np.nan, np.full_like(w, np.inf)):
            with self.assertRaises(ValueError):
                glb.bind(d, b, bones, ids, invalid)
        self.assertEqual(d, fixture()[0])

    def test_motion_order_normalization_and_replacement(self):
        d, b = glb.bind(*fixture(), *rig())
        d["skins"][0]["joints"] = [4, 2, 3]
        t, tr, q = motion()
        q.flags.writeable = tr.flags.writeable = False
        first, blob = glb.add_motion(d, b, "old", t, tr, q)
        self.assertNotIn("animations", d)
        out, raw = glb.add_motion(first, blob, "new", t, tr+1, q)
        self.assertTrue(raw.startswith(blob))
        self.assertEqual(first["animations"][0]["name"], "old")
        self.assertEqual(len(out["animations"]), 1)
        clip = out["animations"][0]
        self.assertEqual(clip["name"], "new")
        self.assertEqual(len(clip["channels"]), 6)
        inputs = {s["input"] for s in clip["samplers"]}
        self.assertEqual(len(inputs), 1)
        ti = inputs.pop()
        self.assertEqual(out["accessors"][ti]["min"], [0.])
        self.assertEqual(out["accessors"][ti]["max"], [.75])
        np.testing.assert_array_equal(glb.access(out, raw, ti).ravel(), t.astype("f4"))
        for i, c in enumerate(clip["channels"]):
            joint = i//2
            self.assertEqual(c["target"]["node"], [4, 2, 3][joint])
            s = clip["samplers"][c["sampler"]]
            self.assertEqual(s["interpolation"], "LINEAR")
            values = glb.access(out, raw, s["output"])
            if i % 2:
                self.assertEqual(c["target"]["path"], "rotation")
                self.assertTrue(((values[1:]*values[:-1]).sum(1) >= 0).all())
                np.testing.assert_allclose(np.linalg.norm(values, axis=1), 1, atol=1e-7)
                unit = q[:, joint]/np.linalg.norm(q[:, joint], axis=1, keepdims=True)
                np.testing.assert_allclose(np.abs((unit*values).sum(1)), 1, atol=1e-7)
            else:
                self.assertEqual(c["target"]["path"], "translation")
                np.testing.assert_array_equal(values, (tr[:, joint]+1).astype("f4"))

    def test_reject_bad_motion(self):
        d, b = glb.bind(*fixture(), *rig())
        t, tr, q = motion()
        for times in ([], [t], [-1, 0, 1, 2], [1, 2, 2, 3], [0, 1, 1+1e-9, 2],
                      [0, 1, .9, 2], [0, 1, 2, np.nan], [0, 1, 2, 1e100]):
            with self.assertRaises(ValueError):
                glb.add_motion(d, b, "a", times, tr, q)
        for bad_tr, bad_q in ((tr[:, :-1], q), (tr*np.nan, q), (tr*1e100, q),
                              (tr, q[:, :, :3]), (tr, q*0), (tr, np.full_like(q, np.inf))):
            with self.assertRaises(ValueError):
                glb.add_motion(d, b, "a", t, bad_tr, bad_q)
        with self.assertRaises(ValueError):
            glb.add_motion(*fixture(), "a", t, tr, q)
        d["nodes"][2]["matrix"] = np.eye(4).ravel().tolist()
        with self.assertRaises(ValueError):
            glb.add_motion(d, b, "a", t, tr, q)


if __name__ == "__main__":
    unittest.main()
