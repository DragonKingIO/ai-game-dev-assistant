"""Bind an already skinned humanoid GLB to Blender's bundled Rigify.

blender -b --factory-startup --disable-autoexec --python-exit-code 1 \
    -P modules/rigify_bridge.py -- input.glb output.blend acceptance.json

No heat weighting, source animation baking or external add-ons. The input
joint names are retained in the receipt and on the corresponding DEF bones.
"""
import hashlib
import json
import math
from pathlib import Path
import sys


TORSO = {"Hips": "spine", "Spine": "spine.001", "Spine1": "spine.002",
         "Chest": "spine.003", "Neck": "spine.004", "Head": "spine.006"}
SIDES = (".L", ".R")
LIMBS = {"Clavicle": "shoulder", "UpperArm": "upper_arm", "LowerArm": "forearm",
         "Hand": "hand", "Thigh": "thigh", "Shin": "shin", "Foot": "foot", "Toe": "toe"}
BODY = {**TORSO, **{k+s: v+s for s in SIDES for k, v in LIMBS.items()}}
CHAINS = (("Hips", "Spine", "Spine1", "Chest", "Neck", "Head"),) + tuple(
    tuple(name+s if i else name for i, name in enumerate(chain))
    for s in SIDES for chain in (("Chest", "Clavicle", "UpperArm", "LowerArm", "Hand"),
                                 ("Hips", "Thigh", "Shin", "Foot", "Toe")))


def validate_skeleton(parents):
    missing = set(BODY).difference(parents)
    if missing:
        raise ValueError("Missing humanoid joints: " + ", ".join(sorted(missing)))
    for chain in CHAINS:
        for a, b in zip(chain, chain[1:]):
            if parents[b] != a:
                raise ValueError(f"Expected {a} -> {b}, found {parents[b]} -> {b}")
    if "Root" in parents and parents["Hips"] != "Root":
        raise ValueError("Expected Root -> Hips")
    extras = {}
    for name in parents.keys() - BODY.keys() - {"Root"}:
        p = name
        visited = set()
        while p not in BODY:
            if p in visited or p not in parents:
                raise ValueError(f"Unsupported extra joint: {name}")
            visited.add(p)
            p = parents[p]
        if p not in ("Hand.L", "Hand.R", "Head", "Neck"):
            raise ValueError(f"Unsupported auxiliary chain at {p}: {name}")
        extras[name] = parents[name]
    return dict(sorted(extras.items()))


def _hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def paths(args):
    if len(args) != 3:
        raise ValueError("Expected input.glb output.blend acceptance.json after --")
    src, out, receipt = (Path(p).expanduser().absolute() for p in args)
    if [p.suffix.lower() for p in (src, out, receipt)] != [".glb", ".blend", ".json"]:
        raise ValueError("Expected .glb, .blend and .json extensions")
    if not src.is_file():
        raise FileNotFoundError(src)
    for path in (out, receipt):
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"Refusing to replace {path}")
    return src, out, receipt


def _finished(status):
    if status != {"FINISHED"}:
        raise RuntimeError(f"Blender operator failed: {status}")


def _import(src):
    _finished(bpy.ops.wm.read_factory_settings(use_empty=True))
    options = bpy.ops.import_scene.gltf.get_rna_type().properties
    params = {"bone_heuristic": "BLENDER", "disable_bone_shape": True, "merge_vertices": False,
              "import_pack_images": True, "guess_original_bind_pose": True}
    _finished(bpy.ops.import_scene.gltf(filepath=str(src), **{
        k: v for k, v in params.items() if k in options}))
    scene = bpy.context.scene
    rigs = [ob for ob in scene.objects if ob.type == 'ARMATURE']
    if len(rigs) != 1:
        raise ValueError(f"Expected one imported armature, found {len(rigs)}")
    source = rigs[0]
    meshes = []
    for ob in scene.objects:
        if ob.type == 'MESH':
            mods = [mod for mod in ob.modifiers if mod.type == 'ARMATURE']
            if len(mods) != 1 or mods[0].object != source or not len(ob.vertex_groups):
                raise ValueError(f"Expected one existing skin on {ob.name}")
            meshes.append((ob, mods[0]))
    if not meshes:
        raise ValueError("No skinned meshes")
    actions = [a.name for a in bpy.data.actions]
    # Only clear imported animation, before generating Rigify and its drivers.
    for seq in (bpy.data.objects, bpy.data.armatures, bpy.data.shape_keys,
                bpy.data.meshes, bpy.data.materials):
        for block in seq:
            block.animation_data_clear()
    for action in list(bpy.data.actions):
        bpy.data.actions.remove(action, do_unlink=True)
    for bone in source.pose.bones:
        bone.matrix_basis = Matrix.Identity(4)
    scene.frame_set(1)
    bpy.context.view_layer.update()
    return source, meshes, actions


def _project(v, axis):
    return v - axis * (v.dot(axis) / axis.length_squared)


def _measure(source):
    # glTF Y-up, +Z forward is already converted by Blender to Z-up, -Y
    # forward. Use bind heads, never auto-guessed glTF leaf tails or pose data.
    bones = source.data.bones
    parents = {bone.name: bone.parent.name if bone.parent else None for bone in bones}
    extras = validate_skeleton(parents)
    points = {b.name: source.matrix_world @ b.head_local for b in bones}
    up = Vector((0, 0, 1))
    across = _project(points["Thigh.L"] - points["Thigh.R"], up)
    if across.length < 1e-7:
        raise ValueError("Coincident hip pivots")
    across.normalize()
    back = up.cross(across)
    ankle = (points["Foot.L"] + points["Foot.R"]) * .5
    height = points["Head"].z - ankle.z
    if height <= 1e-5 or sum((points["Foot"+s]-points["Toe"+s]).dot(back)
                             for s in SIDES) <= 0:
        raise ValueError("Expected a standing +Z humanoid with anatomical .L/.R")
    origin = points.get("Root", Vector((points["Hips"].x, points["Hips"].y,
                                        ankle.z - height*.055)))
    world = Matrix((across, back, up)).transposed().to_4x4()
    world.translation = origin
    inv = world.inverted()
    pts = {k: inv @ v for k, v in points.items()}
    for chain in CHAINS:
        for a, b in zip(chain, chain[1:]):
            if (pts[b]-pts[a]).length < height*1e-5:
                raise ValueError(f"Coincident pivots {a}, {b}")
    return pts, extras, world, height


def _bend(start, mid, end, towards):
    axis = end - start
    if axis.length < 1e-7:
        raise ValueError("Zero limb span")
    expected = _project(towards, axis)
    if expected.length < .05:
        raise ValueError("Cannot infer pole for a limb parallel to the facing axis")
    expected.normalize()
    offset = _project(mid-start, axis)
    # Very straight chains have no reliable plane. Set a small pre-bend in
    # metarig rest space only. Never move a mesh vertex or resample weights.
    repair = offset.length < .007*axis.length or offset.normalized().dot(expected) < .30
    if repair:
        mid = mid - offset + expected*(.016*axis.length)
    return mid, expected, repair


def _metarig(points, extras, world, height):
    import addon_utils
    if not addon_utils.enable("rigify", default_set=True):
        raise RuntimeError("Blender's bundled Rigify could not be enabled")
    _finished(bpy.ops.object.armature_basic_human_metarig_add())
    meta = bpy.context.object
    meta.matrix_world = world
    _finished(bpy.ops.object.mode_set(mode='EDIT'))
    eb = meta.data.edit_bones
    # A single neck segment and no unweighted breast/pelvis controls.
    for s in SIDES:
        for stub in ("breast", "pelvis"):
            eb.remove(eb[stub+s])
    eb["spine.006"].use_connect = False
    eb["spine.006"].parent = eb["spine.004"]
    eb.remove(eb["spine.005"])
    eb["spine.006"].use_connect = True
    p = {k: v.copy() for k, v in points.items()}
    poles = {}
    for s in SIDES:
        for first, mid, last, sign in (("UpperArm", "LowerArm", "Hand", 1),
                                       ("Thigh", "Shin", "Foot", -1)):
            a, b, d = first+s, mid+s, last+s
            p[b], expected, changed = _bend(p[a], p[b], p[d], Vector((0, sign, 0)))
            poles[BODY[a]] = {"expected": list(expected), "prebend": changed,
                              "joint_offset": (p[b]-points[b]).length}
    # Set connected ends explicitly, including the neck's unconnected base.
    for chain in CHAINS:
        for name, child in zip(chain, chain[1:]):
            if child.startswith(("Thigh", "Clavicle")):
                continue
            bone = eb[BODY[name]]
            bone.head, bone.tail = p[name], p[child]
    eb["spine.006"].head = p["Head"]
    eb["spine.006"].tail = p["Head"] + Vector((0, 0, height*.126))
    for s in SIDES:
        wrist, ankle, toe = p["Hand"+s], p["Foot"+s], p["Toe"+s]
        palm = p.get("Middle1"+s, wrist + (wrist-p["LowerArm"+s])*.41)
        hand = eb["hand"+s]
        hand.head, hand.tail = wrist, palm
        direction = toe-ankle
        direction.z = 0
        if direction.length < height*.01:
            raise ValueError(f"Degenerate foot {s}")
        toe_bone = eb["toe"+s]
        toe_bone.head, toe_bone.tail = toe, toe+direction*.48
        heel = ankle - direction*.32
        heel.z = min(0., toe.z)
        width = Vector((-direction.y, direction.x, 0)) * (.33 if s == ".L" else -.33)
        eb["heel.02"+s].head, eb["heel.02"+s].tail = heel-width, heel+width

    # Unconnected super_copy chains give each present digit joint and hair
    # link a real FK controller. Basic Human itself supplies neither.
    for name in extras:
        eb.new(name)
    for name, parent in extras.items():
        e = eb[name]
        e.parent = eb[BODY.get(parent, parent)]
        e.use_connect = False
        e.head = p[name]
        children = [k for k, v in extras.items() if v == name]
        e.tail = p[children[0]] if len(children) == 1 else p[name]+(p[name]-p[parent])*.82
        if e.length < height*.0001:
            e.tail = e.head+Vector((0, 0, height*.015))
        e.align_roll(Vector((0, -1, 0)))
    if "Root" in p:
        root = eb.new("DEF-Root")
        root.head, root.tail = p["Root"], p["Root"]+Vector((0, 0, height*.055))
    _finished(bpy.ops.object.mode_set(mode='OBJECT'))
    for name in poles:
        params = meta.pose.bones[name].rigify_parameters
        params.segments = 1
        params.bbones = 1
        params.rotation_axis = "automatic"
    if "Root" in p:
        root = meta.pose.bones["DEF-Root"]
        root.rigify_type = "basic.raw_copy"
        root.rigify_parameters.relink_constraints = True
        root.rigify_parameters.parent_bone = "root"
    controls = {}
    for name in extras:
        parent = extras[name]
        while parent in extras:
            parent = extras[parent]
        label = "Digits" + parent[-2:] if parent.startswith("Hand.") else "Hair"
        if label not in controls:
            col = meta.data.collections.new(label)
            col.rigify_ui_row = 7 if label.startswith("Digits") else 3
            col.rigify_color_set_id = 5
            controls[label] = col
        pb = meta.pose.bones[name]
        controls[label].assign(pb.bone)
        pb.rigify_type = "basic.super_copy"
        pb.rigify_parameters.make_control = True
        pb.rigify_parameters.make_deform = True
        pb.rigify_parameters.make_widget = False
        pb.lock_location = (True, True, True)
        pb.lock_scale = (True, True, True)
    return meta, poles


def _update(rig):
    rig.update_tag()
    bpy.context.view_layer.update()


def _generate(meta, poles, extras):
    _finished(bpy.ops.pose.rigify_generate())
    rig = bpy.context.object
    if rig == meta or rig.type != 'ARMATURE' or not rig.data.get("rig_id"):
        raise RuntimeError("Rigify did not generate an animator rig")
    for name in poles:
        prop = rig.pose.bones[name[:-2]+"_parent"+name[-2:]]
        prop["IK_FK"] = 1.0
        prop["IK_Stretch"] = 0.0
        prop["pole_vector"] = True
    for name in extras:
        ctrl = rig.pose.bones[name]
        if not ctrl.custom_shape or not ctrl.bone.collections:
            raise RuntimeError(f"Missing auxiliary control for {name}")
    for col in rig.data.collections_all:
        if "(Tweak)" in col.name:
            col.is_visible = False
    rig.show_in_front = True
    meta.hide_render = True
    meta.hide_set(True)
    _update(rig)
    return rig


def _bind(source, rig, meshes):
    mapping = {}
    for bone in source.data.bones:
        target = "DEF-" + BODY.get(bone.name, bone.name)
        deform = rig.data.bones.get(target)
        if deform is None or not deform.use_deform:
            raise ValueError(f"Missing deform bone {target}")
        mapping[bone.name] = target
        deform["glb_joint"] = bone.name
    if len(set(mapping.values())) != len(mapping):
        raise ValueError("Deform targets must be one-to-one")
    summary = []
    for obj, mod in meshes:
        # Rename in place: group indices, sparse weights and mesh topology
        # are unchanged. Never ask Blender to run automatic weights again.
        groups = list(obj.vertex_groups)
        for group in groups:
            before = group.name
            if before not in mapping:
                raise ValueError(f"Unexpected vertex group {before}")
            group.name = mapping[before]
            if group.name != mapping[before]:
                raise ValueError(f"Vertex group collision for {before}")
        transform = obj.matrix_world.copy()
        mod.object = rig
        obj.parent = rig
        obj.parent_type = 'OBJECT'
        obj.matrix_parent_inverse = rig.matrix_world.inverted()
        obj.matrix_world = transform
        summary.append({"name": obj.name, "vertices": len(obj.data.vertices),
                        "polygons": len(obj.data.polygons),
                        "groups": len(groups), "modifier": mod.name})
    bpy.data.objects.remove(source, do_unlink=True)
    _update(rig)
    return mapping, summary


def _positions(obj, graph=None):
    mesh = (obj.evaluated_get(graph) if graph else obj).data
    positions = np.empty((len(mesh.vertices), 3), dtype=np.float32)
    mesh.vertices.foreach_get("co", positions.reshape(-1))
    return positions


def _displacement(meshes, rest, height):
    graph = bpy.context.evaluated_depsgraph_get()
    peak, count = 0., 0
    for (obj, _), before in zip(meshes, rest):
        delta = _positions(obj, graph) - before
        if not np.isfinite(delta).all():
            raise RuntimeError(f"Nonfinite mesh deformation on {obj.name}")
        basis = np.array(obj.matrix_world.to_3x3(), dtype=np.float32)
        world = np.einsum("ij,kj->ki", basis, delta)
        dist2 = np.einsum("ij,ij->i", world, world)
        peak = max(peak, math.sqrt(float(dist2.max(initial=0))))
        count += int(np.count_nonzero(dist2 > (height*1e-4)**2))
    return {"max_world_delta": peak, "moved_vertices": count}


def _probe(rig, meshes, height, poles, extras):
    """Exercise one control at a time, returning to unkeyed FK after each."""
    p = rig.pose.bones
    rest = [_positions(obj) for obj, _ in meshes]
    initial = _displacement(meshes, rest, height)
    if initial["max_world_delta"] > height*1e-4:
        raise RuntimeError(f"Binding changed the neutral mesh: {initial}")

    def changed(control):
        _update(rig)
        result = _displacement(meshes, rest, height)
        if not result["moved_vertices"]:
            raise RuntimeError(f"{control} did not deform a skinned vertex")
        return result

    def rotate(control, angle):
        ctrl = p[control]
        saved = ctrl.matrix_basis.copy()
        ctrl.matrix_basis = saved @ Matrix.Rotation(angle, 4, 'X')
        result = changed(control)
        ctrl.matrix_basis = saved
        _update(rig)
        return result

    for key, record in poles.items():
        stem, s = key[:-2], key[-2:]
        mid, end = ("forearm", "hand") if stem == "upper_arm" else ("shin", "foot")
        prop = p[stem+"_parent"+s]
        handle = p[end+"_ik"+s]
        pole = p[stem+"_ik_target"+s]
        fk = mid+"_fk"+s
        record.update(fk=fk, ik=handle.name, pole=pole.name, switch=prop.name)
        record["fk_test"] = rotate(fk, .32)
        prop["IK_FK"] = 0.
        _update(rig)
        start = p["DEF-"+key].head.copy()
        tip = p["DEF-"+end+s].head.copy()
        original = handle.matrix_basis.copy()
        shift = (start-tip)*.12
        handle.matrix = Matrix.Translation(shift) @ handle.matrix
        record["ik_test"] = changed(handle.name)
        joint = p["DEF-"+mid+s].head.copy()
        reached = p["DEF-"+end+s].head.copy()
        bend = _project(joint-start, reached-start)
        direction = _project(pole.head-start, reached-start).normalized()
        alignment = min(1., bend.normalized().dot(direction))
        facing = min(1., bend.normalized().dot(Vector(record["expected"])))
        error = (reached-tip-shift).length
        record.update(pole_position=list(pole.head), pole_cosine=alignment,
                      facing_cosine=facing, bend_depth=bend.length, ik_error=error)
        if (not prop["pole_vector"] or alignment < .98 or facing < .25
                or error > height*.002 or bend.length < .035*(tip-start).length):
            raise RuntimeError(f"Invalid IK bend or target on {key}: {record}")
        # A passive pole in the correct rest location can look convincing.
        # Orbit it while holding the effector fixed and check the solver.
        saved_pole = pole.matrix_basis.copy()
        axis = (reached-start).normalized()
        offset = pole.head-start
        turn = Matrix.Rotation(math.radians(18), 3, axis) @ offset - offset
        pole.matrix = Matrix.Translation(turn) @ pole.matrix
        _update(rig)
        turned = p["DEF-"+mid+s].head.copy()
        new_tip = p["DEF-"+end+s].head.copy()
        plane = _project(turned-start, new_tip-start).normalized()
        new_pole = _project(pole.head-start, new_tip-start).normalized()
        follow = min(1., plane.dot(new_pole))
        orbit = math.degrees(bend.angle(plane))
        slip = (new_tip-reached).length
        record.update(pole_follow_cosine=follow, joint_orbit_degrees=orbit,
                      pole_test_tip_drift=slip)
        if follow < .98 or not 15. < orbit < 21. or slip > height*.002:
            raise RuntimeError(f"Pole does not control the loaded IK chain: {key}, {record}")
        pole.matrix_basis = saved_pole
        handle.matrix_basis = original
        prop["IK_FK"] = 1.
        _update(rig)
    extra_tests = {}
    for name in ("Index1.L", "Index1.R", "Hair"):
        if name in extras:
            extra_tests[name] = rotate(name, .35)
    final = _displacement(meshes, rest, height)
    if final["max_world_delta"] > height*1e-4:
        raise RuntimeError(f"Neutral pose not restored: {final}")
    if bpy.data.actions or not rig.animation_data or not rig.animation_data.drivers:
        raise RuntimeError("Expected a clean Rigify scene without actions")
    bad = [f.data_path for f in rig.animation_data.drivers if not f.is_valid]
    if bad:
        raise RuntimeError(f"Invalid Rigify drivers: {bad}")
    return {"neutral_before": initial, "neutral_after": final,
            "limbs": poles, "auxiliary_tests": extra_tests}


def main(args):
    src, output, receipt = paths(args)
    source_hash = _hash(src)
    source, meshes, actions = _import(src)
    points, extras, world, height = _measure(source)
    meta, poles = _metarig(points, extras, world, height)
    rig = _generate(meta, poles, extras)
    mapping, summary = _bind(source, rig, meshes)
    checks = _probe(rig, meshes, height, poles, extras)
    if _hash(src) != source_hash:
        raise RuntimeError("Source changed during conversion")
    if bpy.context.mode != 'OBJECT':
        _finished(bpy.ops.object.mode_set(mode='OBJECT'))
    bpy.ops.object.select_all(action='DESELECT')
    bpy.context.view_layer.objects.active = rig
    rig.select_set(True)
    _finished(bpy.ops.object.mode_set(mode='POSE'))
    _finished(bpy.ops.pose.select_all(action='DESELECT'))
    output.parent.mkdir(parents=True, exist_ok=True)
    receipt.parent.mkdir(parents=True, exist_ok=True)
    _finished(bpy.ops.wm.save_as_mainfile(filepath=str(output), check_existing=True))
    report = {"status": "PASS", "blender": bpy.app.version_string,
              "source": str(src), "source_sha256": source_hash,
              "output": str(output), "output_sha256": _hash(output),
              "metarig": meta.name, "template": "rigify/basic/basic_human",
              "rig": rig.name, "bones": len(rig.data.bones),
              "drivers": len(rig.animation_data.drivers), "meshes": summary,
              "input_actions": actions, "output_actions": len(bpy.data.actions),
              "joint_to_deform": mapping, "auxiliary_fk_parents": extras,
              "checks": checks}
    with receipt.open("x", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, allow_nan=False)
        f.write("\n")
    print(f"Rigify PASS: {output} ({len(mapping)} mapped joints)")


if __name__ == "__main__":
    import bpy
    import numpy as np
    from mathutils import Matrix, Vector

    main(sys.argv[sys.argv.index("--")+1:])
