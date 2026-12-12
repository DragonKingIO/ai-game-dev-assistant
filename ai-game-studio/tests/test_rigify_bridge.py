"""Set RIGIFY_BLENDER to a Blender executable to exercise the CLI and saved file."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest


MODULE = Path(__file__).resolve().parents[1] / "modules" / "rigify_bridge.py"
SPEC = importlib.util.spec_from_file_location("rigify_bridge", MODULE)
bridge = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bridge)


def skeleton():
    # In glTF space +Y is up and +Z is forward. Deliberately straight
    # limbs test the fallback bend planes without relying on private assets.
    result = {"Root": (None, (0., 0., 0.))}
    last = "Root"
    for name, y in zip(("Hips", "Spine", "Spine1", "Chest", "Neck", "Head"),
                       (1., 1.1, 1.25, 1.4, 1.5, 1.6)):
        result[name] = last, (0., y, 0.)
        last = name
    for sign, s in ((1, ".L"), (-1, ".R")):
        for base, chain in (
            ("Hips", [("Thigh", .10, 1., 0.), ("Shin", .10, .55, 0.),
                      ("Foot", .10, .1, 0.), ("Toe", .10, .035, .135)]),
            ("Chest", [("Clavicle", .04, 1.46, 0.), ("UpperArm", .19, 1.46, 0.),
                       ("LowerArm", .46, 1.46, 0.), ("Hand", .73, 1.46, 0.)]),
        ):
            for part, x, y, z in chain:
                result[part+s] = base, (x*sign, y, z)
                base = part+s
    return result


def write_fixture(path):
    """A GLB with one weighted triangle per joint, inverse binds and a clip."""
    joints = skeleton()
    names = list(joints)
    nodes = [{"name": n} for n in names]
    positions, influences, weights, matrices = [], [], [], []
    for i, (parent, point) in enumerate(joints.values()):
        x, y, z = point
        if parent:
            nodes[names.index(parent)].setdefault("children", []).append(i)
            nodes[i]["translation"] = [a-b for a, b in zip(point, joints[parent][1])]
        matrices.append((1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, -x, -y, -z, 1))
        positions.extend([(x, y, z), (x+.013, y+.01, z), (x, y+.011, z+.018)])
        influences.extend([(i, 0, 0, 0)]*3)
        weights.extend([(1., 0., 0., 0.)]*3)
    views, accessors, data = [], [], bytearray()

    def accessor(rows, kind, fmt="f", bounds=False):
        idx = len(views)
        blob = b"".join(struct.pack("<"+fmt*len(row), *row) for row in rows)
        views.append({"buffer": 0, "byteOffset": len(data), "byteLength": len(blob)})
        data.extend(blob)
        a = {"bufferView": idx, "count": len(rows), "type": kind,
             "componentType": 5126 if fmt == "f" else 5121}
        if bounds:
            a.update(min=list(map(min, zip(*rows))), max=list(map(max, zip(*rows))))
        accessors.append(a)
        return idx

    attrs = {"POSITION": accessor(positions, "VEC3", bounds=True),
             "JOINTS_0": accessor(influences, "VEC4", "B"),
             "WEIGHTS_0": accessor(weights, "VEC4")}
    skin = {"joints": list(range(len(nodes))), "skeleton": 0,
            "inverseBindMatrices": accessor(matrices, "MAT4")}
    nodes.append({"name": "Sample", "mesh": 0, "skin": 0})
    clip = {"name": "Move",
            "samplers": [{"input": accessor([(0.,), (1.,)], "SCALAR", bounds=True),
                          "output": accessor([(0., 0., 0.), (1., 0., 0.)], "VEC3")}],
            "channels": [{"sampler": 0, "target": {"node": 0, "path": "translation"}}]}
    doc = {"asset": {"version": "2.0"}, "scene": 0,
           "scenes": [{"nodes": [0, len(nodes)-1]}], "nodes": nodes, "skins": [skin],
           "meshes": [{"primitives": [{"attributes": attrs}]}], "animations": [clip],
           "accessors": accessors, "bufferViews": views, "buffers": [{"byteLength": len(data)}]}
    raw = json.dumps(doc).encode()
    raw += b" "*(-len(raw) % 4)
    path.write_bytes(struct.pack("<4sIII4s", b"glTF", 2, 28+len(raw)+len(data), len(raw), b"JSON")
                     + raw + struct.pack("<I4s", len(data), b"BIN\x00") + data)


class RigifyBridgeTests(unittest.TestCase):
    def test_hierarchy_and_optional_chains(self):
        parents = {n: p for n, (p, _) in skeleton().items()}
        self.assertEqual(bridge.validate_skeleton(parents), {})
        extra = {"Index1.L": "Hand.L", "Index2.L": "Index1.L",
                 "Nape": "Head", "Hair": "Nape"}
        self.assertEqual(bridge.validate_skeleton({**parents, **extra}), extra)
        with self.assertRaisesRegex(ValueError, "Shin.L"):
            bridge.validate_skeleton({**parents, "Shin.L": "Thigh.R"})
        with self.assertRaisesRegex(ValueError, "Missing.*Head"):
            bridge.validate_skeleton({k: v for k, v in parents.items() if k != "Head"})
        with self.assertRaisesRegex(ValueError, "auxiliary"):
            bridge.validate_skeleton({**parents, "Loose": "Hips"})

    def test_new_paths_only(self):
        with tempfile.TemporaryDirectory() as work:
            src, out, report = (Path(work)/n for n in ("a.glb", "b.blend", "check.json"))
            src.touch()
            self.assertEqual(bridge.paths([src, out, report]), (src, out, report))
            for path in (out, report):
                path.write_bytes(b"keep")
                with self.assertRaises(FileExistsError):
                    bridge.paths([src, out, report])
                self.assertEqual(path.read_bytes(), b"keep")
                path.unlink()
            with self.assertRaises(ValueError):
                bridge.paths([src, src, report])

    @unittest.skipUnless(os.environ.get("RIGIFY_BLENDER"), "Set RIGIFY_BLENDER for integration")
    def test_headless_generate_and_reopen(self):
        with tempfile.TemporaryDirectory() as work:
            src, out, report = (Path(work)/n for n in ("body only.glb", "new.blend", "check.json"))
            write_fixture(src)
            before = hashlib.sha256(src.read_bytes()).hexdigest()
            base = [os.environ["RIGIFY_BLENDER"], "-b", "--factory-startup",
                    "--disable-autoexec", "--python-exit-code", "1"]

            def blender(*args):
                proc = subprocess.run([*base, *args], capture_output=True, text=True, timeout=150)
                self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

            blender("-P", MODULE, "--", src, out, report)
            r = json.loads(report.read_text())
            self.assertEqual(r["status"], "PASS")
            self.assertEqual(r["source_sha256"], before)
            self.assertEqual(hashlib.sha256(src.read_bytes()).hexdigest(), before)
            self.assertEqual(r["output_sha256"], hashlib.sha256(out.read_bytes()).hexdigest())
            self.assertTrue(r["input_actions"])
            self.assertEqual(r["output_actions"], 0)
            self.assertEqual(r["auxiliary_fk_parents"], {})
            self.assertEqual(set(r["joint_to_deform"]), set(skeleton()))
            self.assertEqual(len(r["checks"]["limbs"]), 4)
            for limb in r["checks"]["limbs"].values():
                self.assertTrue(limb["prebend"])
                self.assertGreater(limb["pole_cosine"], .99)
                self.assertGreater(limb["facing_cosine"], .99)
                self.assertGreater(limb["pole_follow_cosine"], .99)
                self.assertAlmostEqual(limb["joint_orbit_degrees"], 18., delta=.5)
                for mode in ("fk_test", "ik_test"):
                    self.assertGreater(limb[mode]["moved_vertices"], 0)
            blender(out, "--python-expr", """
import bpy
rig = bpy.context.object
assert rig.type == "ARMATURE" and rig.mode == "POSE"
assert not bpy.data.actions and rig.animation_data.drivers
assert bpy.data.objects["metarig"].hide_get()
mesh = next(o for o in bpy.context.scene.objects if o.type == "MESH" and o.vertex_groups)
assert mesh.modifiers[0].object == rig
assert all(rig.data.bones[g.name].use_deform for g in mesh.vertex_groups)
assert all(len(v.groups) == 1 and v.groups[0].weight == 1 for v in mesh.data.vertices)
ctrl = rig.pose.bones["forearm_fk.L"]
ctrl.rotation_mode = "XYZ"
ctrl.rotation_euler.x = .4
bpy.context.view_layer.update()
posed = mesh.evaluated_get(bpy.context.evaluated_depsgraph_get()).data
assert max((a.co-b.co).length for a,b in zip(mesh.data.vertices, posed.vertices)) > .01
""")


if __name__ == "__main__":
    unittest.main()
