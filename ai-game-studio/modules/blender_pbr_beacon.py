"""Blender batch script. Skin existing rigid components, bake material channels, export and reload."""
import bpy
from mathutils import Vector
import hashlib
import json
import math
import sys
from pathlib import Path
import time

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def set_active(obj):
    bpy.ops.object.select_all(action='DESELECT')
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj

def shader_mesh(obj, albedo_path, output):
    # Bake the original five materials' roughness and metallic values into one UV atlas.
    color = bpy.data.images.load(str(albedo_path))
    color.pack()
    mr = bpy.data.images.new('Beacon MR', width=512, height=512, alpha=False)
    mr.colorspace_settings.name = 'Non-Color'
    restore = []
    for mat in obj.data.materials:
        tree = mat.node_tree
        bs = next(n for n in tree.nodes if n.type == 'BSDF_PRINCIPLED')
        surf = next(n for n in tree.nodes if n.type == 'OUTPUT_MATERIAL').inputs['Surface']
        bs.inputs['Base Color'].links[0].from_node.image = color
        rough = bs.inputs['Roughness'].default_value
        metal = bs.inputs['Metallic'].default_value
        encode = tree.nodes.new('ShaderNodeEmission')
        encode.inputs['Color'].default_value = (1, rough, metal, 1)
        tree.links.new(encode.outputs[0], surf)
        tex = tree.nodes.new('ShaderNodeTexImage')
        tex.image = mr
        tree.nodes.active = tex
        restore.append((tree,bs,surf,encode,tex))
    bpy.ops.object.bake(type='EMIT', margin=3, uv_layer=obj.data.uv_layers.active.name)
    mr.filepath_raw = str(output/'beacon_mr.png')
    mr.file_format = 'PNG'
    mr.save()
    mr.pack()
    for tree,bs,surf,encode,tex in restore:
        tree.nodes.remove(encode)
        tree.links.new(bs.outputs[0], surf)
        separate = tree.nodes.new('ShaderNodeSeparateColor')
        tree.links.new(tex.outputs['Color'], separate.inputs['Color'])
        for channel, prop in [('Green','Roughness'),('Blue','Metallic')]:
            tree.links.new(separate.outputs[channel], bs.inputs[prop])

def add_rig(obj, scene):
    # Assign entire connected components by their elevation; keeps the hard surface rigid.
    vertices = obj.data.vertices
    neighbors = [[] for _ in vertices]
    for edge in obj.data.edges:
        a,b = edge.vertices
        neighbors[a].append(b)
        neighbors[b].append(a)
    remain = set(range(len(vertices)))
    groups = {name: obj.vertex_groups.new(name=name) for name in ['Pedestal','ScanHead']}
    counts = dict.fromkeys(groups,0)
    while remain:
        component = [remain.pop()]
        for i in component:
            for j in neighbors[i]:
                if j in remain:
                    remain.remove(j)
                    component.append(j)
        center_z = sum((obj.matrix_world @ vertices[i].co).z for i in component)/len(component)
        name = 'ScanHead' if center_z > .82 else 'Pedestal'
        groups[name].add(component, 1.0, 'REPLACE')
        counts[name] += len(component)
    if min(counts.values()) == 0:
        raise ValueError(counts)
    rig = bpy.data.objects.new('Beacon Rig', bpy.data.armatures.new('Beacon Rig'))
    scene.collection.objects.link(rig)
    set_active(rig)
    bpy.ops.object.mode_set(mode='EDIT')
    base = rig.data.edit_bones.new('Pedestal')
    base.head, base.tail = (0,0,0),(0,0,.818)
    head = rig.data.edit_bones.new('ScanHead')
    head.head, head.tail, head.parent = (0,0,.818),(0,0,1.405),base
    bpy.ops.object.mode_set(mode='OBJECT')
    obj.parent = rig
    mod = obj.modifiers.new('Beacon skin','ARMATURE')
    mod.object = rig
    moving = rig.pose.bones['ScanHead']
    moving.rotation_mode = 'XYZ'
    scene.frame_start,scene.frame_end,scene.render.fps = 1,49,24
    for frame,angle in [(1,0),(13,-18),(25,0),(37,18),(49,0)]:
        moving.rotation_euler.z = math.radians(angle)
        moving.keyframe_insert(data_path='rotation_euler',frame=frame)
    rig.animation_data.action.name = 'Beacon Scan'
    scene.frame_set(1)
    return rig,counts

def studio(scene):
    world = bpy.data.worlds.new('Studio')
    scene.world = world
    world.use_nodes = True
    world.node_tree.nodes['Background'].inputs['Color'].default_value = (.14,.19,.24,1)
    world.node_tree.nodes['Background'].inputs['Strength'].default_value = .52
    for loc,energy,size in [((2,-3,4),240,3),((-2,1,3),190,2),((1,3,2),160,2)]:
        bpy.ops.object.light_add(type='AREA',location=loc)
        light = bpy.context.object
        light.data.energy,light.data.shape,light.data.size = energy,'DISK',size
        light.rotation_euler = (Vector((0,0,.72))-light.location).to_track_quat('-Z','Y').to_euler()
    bpy.ops.object.camera_add(location=(1.0,-3.7,1.78))
    cam = bpy.context.object
    cam.rotation_euler = (Vector((0,0,.72))-cam.location).to_track_quat('-Z','Y').to_euler()
    cam.data.type,cam.data.ortho_scale = 'ORTHO',1.78
    scene.camera = cam
    scene.render.resolution_x,scene.render.resolution_y,scene.render.resolution_percentage = 480,480,100

def main(source, albedo_path, output):
    start = time.monotonic()
    output.mkdir(mode=0o700)
    bpy.ops.wm.open_mainfile(filepath=str(source))
    scene = bpy.context.scene
    scene.render.engine,scene.cycles.device,scene.cycles.samples = 'CYCLES','CPU',1
    bpy.context.preferences.filepaths.save_version = 0
    obj, = [o for o in scene.objects if o.type == 'MESH']
    set_active(obj)
    shader_mesh(obj, albedo_path, output)
    rig,counts = add_rig(obj, scene)
    set_active(rig)
    obj.select_set(True)
    glb = output/'beacon.glb'
    bpy.ops.export_scene.gltf(filepath=str(glb),use_selection=True,export_format='GLB',export_image_format='AUTO')
    build_time = time.monotonic()-start
    # Preview the actual exported GLB, including the imported animation and packed maps.
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.render.engine,scene.cycles.device,scene.cycles.samples = 'CYCLES','CPU',12
    bpy.ops.import_scene.gltf(filepath=str(glb))
    rig, = [o for o in scene.objects if o.type == 'ARMATURE']
    meshes = [o for o in scene.objects if o.type == 'MESH']
    scene.render.fps = 24
    scene.frame_end = 49
    studio(scene)
    evidence = {}
    for frame in [1,13,37]:
        scene.frame_set(frame)
        deps = bpy.context.evaluated_depsgraph_get()
        points = [list(o.matrix_world @ v.co) for ob in meshes for o in [ob.evaluated_get(deps)] for v in o.data.vertices]
        tip = max(points,key=lambda v:v[2])
        evidence[frame] = dict(tip=tip,scan_rotation=list(rig.pose.bones['ScanHead'].matrix.to_quaternion()))
        scene.render.filepath = str(output/f'beacon_f{frame:02d}.png')
        bpy.ops.render.render(write_still=True)
    record = dict(blender=bpy.app.version_string, source_sha256=sha(source), texture=albedo_path.name, texture_sha256=sha(albedo_path),
                  glb_sha256=sha(glb), weighted_vertices=counts, frames=evidence, device='CPU', fps=24,
                  build_s=build_time,total_s=time.monotonic()-start)
    (output / 'receipt.json').write_text(json.dumps(record, indent=2) + '\n')


if __name__ == '__main__':
    main(*map(Path, sys.argv[sys.argv.index('--') + 1:]))
