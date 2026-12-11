"""Run inside Blender's bundled Python with source GLB and destination GLB or FBX."""
import json
import os
from pathlib import Path

import bpy


def require_finished(result):
    if result != {"FINISHED"}:
        raise RuntimeError("Blender operator did not finish")


def empty_scene():
    require_finished(bpy.ops.wm.read_factory_settings(use_empty=True))
    if len(bpy.data.objects) or len(bpy.data.meshes):
        raise RuntimeError("Scene reset left geometry in memory")


def geometry():
    meshes = [obj.data for obj in bpy.context.scene.objects if obj.type == "MESH"]
    for mesh in meshes:
        mesh.calc_loop_triangles()
    counts = {"mesh_objects": len(meshes), "vertices": sum(len(m.vertices) for m in meshes),
              "triangles": sum(len(m.loop_triangles) for m in meshes)}
    if not all(counts.values()):
        raise ValueError("Missing mesh geometry")
    return counts


def main():
    src = os.environ["MODEL"]
    dest = Path(os.environ["EXCHANGE_OUTPUT"])
    empty_scene()
    require_finished(bpy.ops.import_scene.gltf(filepath=src))
    before = geometry()
    if dest.suffix == ".glb":
        require_finished(bpy.ops.export_scene.gltf(filepath=str(dest), export_format="GLB"))
    elif dest.suffix == ".gltf":
        require_finished(bpy.ops.export_scene.gltf(filepath=str(dest), export_format="GLTF_SEPARATE"))
    elif dest.suffix == ".fbx":
        require_finished(bpy.ops.export_scene.fbx(filepath=str(dest), object_types={"MESH"},
                                                path_mode="COPY", embed_textures=True))
    else:
        raise ValueError("Unsupported exchange format")
    empty_scene()
    if dest.suffix in (".glb", ".gltf"):
        require_finished(bpy.ops.import_scene.gltf(filepath=str(dest)))
    else:
        require_finished(bpy.ops.import_scene.fbx(filepath=str(dest)))
    after = geometry()
    if before["triangles"] != after["triangles"]:
        raise ValueError("Triangle count changed during exchange")
    record = {"format": dest.suffix[1:], "blender_version": bpy.app.version_string,
              "empty_scene_before_reimport": True, "source_geometry": before, "reimport_geometry": after}
    Path(os.environ["EXCHANGE_RECEIPT"]).write_text(json.dumps(record))


if __name__ == "__main__":
    main()
