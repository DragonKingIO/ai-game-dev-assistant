"""Headless owner CLI: blender -b -noaudio --python-exit-code 1 -P fixture.py -- OUTPUT."""
import hashlib
import json
import math
from pathlib import Path
import platform
import struct
import sys
import time

import bpy

sys.path.insert(0, str(Path(__file__).resolve().parent))
from blender_exchange import empty_scene, geometry, require_finished


def digest(data):
    return hashlib.sha256(data).hexdigest()


def select(obj):
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def triangles(obj):
    obj.data.calc_loop_triangles()
    return len(obj.data.loop_triangles)


def texture_evidence(image):
    if tuple(image.size) != (64, 64):
        raise ValueError("unexpected bake dimensions")
    pixels = list(image.pixels)
    red = sum(r > .4 and r > b * 3 for r, b in zip(pixels[::4], pixels[2::4]))
    blue = sum(b > .4 and b > r * 3 for r, b in zip(pixels[::4], pixels[2::4]))
    if min(red, blue) < 64:
        raise ValueError("bake lacks both source colors")
    return dict(size=list(image.size), red_pixels=red, blue_pixels=blue)


def bake(obj, out):
    # Smart UV + Cycles EMIT + packed Principled base color, as in multi-pilot/blender/asset.py.
    atlas = obj.data.uv_layers.new(name="AtlasUV", do_init=False)
    obj.data.uv_layers.active = atlas
    atlas.active_render = True
    require_finished(bpy.ops.object.mode_set(mode='EDIT'))
    bpy.ops.mesh.select_all(action='SELECT')
    require_finished(bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=.025))
    require_finished(bpy.ops.object.mode_set(mode='OBJECT'))
    mat = bpy.data.materials.new("QA pigment")
    mat.use_nodes = True
    obj.data.materials.append(mat)
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    shader = nodes.get("Principled BSDF")
    output = nodes.get("Material Output")
    checker = nodes.new("ShaderNodeTexChecker")
    checker.inputs["Color1"].default_value = (.85, .025, .015, 1)
    checker.inputs["Color2"].default_value = (.015, .06, .85, 1)
    checker.inputs["Scale"].default_value = 3
    emission = nodes.new("ShaderNodeEmission")
    links.new(checker.outputs["Color"], emission.inputs["Color"])
    links.new(emission.outputs[0], output.inputs["Surface"])
    image = bpy.data.images.new("QA albedo", width=64, height=64, alpha=False)
    tex = nodes.new("ShaderNodeTexImage")
    tex.image = image
    nodes.active = tex
    start = time.monotonic()
    require_finished(bpy.ops.object.bake(type='EMIT', margin=1, uv_layer=atlas.name))
    seconds = time.monotonic() - start
    evidence = texture_evidence(image)
    image.filepath_raw = str(out / "albedo.png")
    image.file_format = 'PNG'
    image.save()
    image.pack()
    image.filepath = "//albedo.png"
    nodes.remove(emission)
    nodes.remove(checker)
    links.new(tex.outputs["Color"], shader.inputs["Base Color"])
    links.new(shader.outputs[0], output.inputs["Surface"])
    return dict(engine="CYCLES", device="CPU", pass_type="EMIT", seconds=seconds, **evidence)


def inspect(obj, expected, bake_record):
    count = triangles(obj)
    uv = obj.data.uv_layers.active
    if count != expected or not uv or len(uv.data) != len(obj.data.loops):
        raise ValueError("geometry or UV count mismatch")
    areas = []
    for tri in obj.data.loop_triangles:
        a, b, c = (uv.data[i].uv for i in tri.loops)
        areas.append(abs((b.x-a.x)*(c.y-a.y) - (b.y-a.y)*(c.x-a.x)) / 2)
    if not all(math.isfinite(v) and v > 1e-12 for v in areas):
        raise ValueError("degenerate UV triangle")
    mat, = obj.data.materials
    shader, = (n for n in mat.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
    link, = shader.inputs["Base Color"].links
    image = link.from_node.image
    evidence = texture_evidence(image)
    if not image.packed_file or any(evidence[k] != bake_record[k] for k in evidence):
        raise ValueError("embedded base color differs from bake")
    return dict(triangles=count, uv_triangles=len(areas), uv_min_area=min(areas),
                packed_texture_sha256=digest(image.packed_file.data), **evidence)


def embedded_image(glb):
    data = glb.read_bytes()
    magic, version, total, json_size, kind = struct.unpack_from("<4sIII4s", data)
    if (magic, version, total, kind) != (b"glTF", 2, len(data), b"JSON"):
        raise ValueError("unexpected GLB header")
    doc = json.loads(data[20:20+json_size])
    start = 20 + json_size
    size, kind = struct.unpack_from("<I4s", data, start)
    if kind != b"BIN\0" or start + 8 + size != len(data):
        raise ValueError("missing GLB binary chunk")
    image, = doc["images"]
    buffer, = doc["buffers"]
    if "uri" in buffer or "uri" in image or image["mimeType"] != "image/png":
        raise ValueError("expected an embedded PNG")
    view = doc["bufferViews"][image["bufferView"]]
    first = start + 8 + view.get("byteOffset", 0)
    return digest(data[first:first + view["byteLength"]])


def main(out):
    out.mkdir(parents=True, exist_ok=False)
    empty_scene()
    scene = bpy.context.scene
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = 1
    scene.render.resolution_x = scene.render.resolution_y = 128
    scene.render.resolution_percentage = 100
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=3, radius=1, calc_uvs=False)
    hi = bpy.context.object
    hi.name = "QA_LOD0"
    record = dict(blender=bpy.app.version_string, build=bpy.app.build_hash.decode(),
                  os=platform.platform(), machine=platform.machine(), background=bpy.app.background)
    record["bake"] = bake(hi, out)
    lo = hi.copy()
    lo.data = hi.data.copy()
    scene.collection.objects.link(lo)
    lo.name = "QA_LOD1"
    select(lo)
    modifier = lo.modifiers.new("QA collapse", 'DECIMATE')
    modifier.ratio = .35
    require_finished(bpy.ops.object.modifier_apply(modifier=modifier.name))
    counts = {o.name: triangles(o) for o in (hi, lo)}
    if not 0 < counts[lo.name] < counts[hi.name]:
        raise ValueError("LOD1 did not reduce triangles")
    bpy.ops.object.camera_add(location=(3, -4, 2))
    camera = bpy.context.object
    camera.rotation_euler = (-camera.location).to_track_quat('-Z','Y').to_euler()
    camera.data.type = 'ORTHO'
    camera.data.ortho_scale = 2.8
    scene.camera = camera
    bpy.ops.object.light_add(type='AREA', location=(2,-3,4))
    light = bpy.context.object
    light.rotation_euler = (-light.location).to_track_quat('-Z','Y').to_euler()
    light.data.energy = 360
    light.data.shape = 'DISK'
    light.data.size = 4
    for obj in (hi, lo):
        select(obj)
        require_finished(bpy.ops.export_scene.gltf(filepath=str(out / (obj.name + ".glb")),
                         use_selection=True, export_format='GLB'))
    lo.hide_render = True
    lo.hide_set(True)
    select(hi)
    require_finished(bpy.ops.wm.save_as_mainfile(filepath=str(out / "QA.blend"), compress=True))
    record["glb_reimport"] = {}
    for name, count in counts.items():
        glb = out / (name + ".glb")
        if embedded_image(glb) != digest((out / "albedo.png").read_bytes()):
            raise ValueError("GLB does not embed the baked image")
        empty_scene()
        require_finished(bpy.ops.import_scene.gltf(filepath=str(glb)))
        if geometry()["mesh_objects"] != 1:
            raise ValueError("expected one mesh per GLB")
        record["glb_reimport"][name] = inspect(bpy.data.objects[name], count, record["bake"])
    require_finished(bpy.ops.wm.open_mainfile(filepath=str(out / "QA.blend")))
    scene = bpy.context.scene
    if not scene.camera or not scene.objects["QA_LOD1"].hide_render or scene.objects["QA_LOD0"].hide_render:
        raise ValueError("packed scene render setup mismatch")
    record["blend_reopen"] = {n: inspect(scene.objects[n], count, record["bake"]) for n,count in counts.items()}
    for row in (*record["blend_reopen"].values(), *record["glb_reimport"].values()):
        if row["packed_texture_sha256"] != digest((out / "albedo.png").read_bytes()):
            raise ValueError("packed PNG byte hash differs from baked PNG")
    record["files"] = {p.name: dict(bytes=p.stat().st_size, sha256=digest(p.read_bytes()))
                       for p in sorted(out.iterdir()) if p.is_file()}
    (out / "receipt.json").write_text(json.dumps(record, indent=2) + "\n")


if __name__ == "__main__":
    destination, = sys.argv[sys.argv.index("--")+1:]
    main(Path(destination).resolve())
