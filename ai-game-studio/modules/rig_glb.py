"""Embedded glTF 2.0 for the offline rig pipeline. Standard library and NumPy.

read() returns a JSON dict and the logical BIN bytes (without GLB padding).
access() returns (count, components), with matrices flattened in glTF column
order. Treat its views as read-only. mesh() returns independent, editable arrays.
bind() and add_motion() preserve the input objects and original BIN prefix.
Invalid or unsupported data raises ValueError. File errors propagate as OSError.
"""
from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path
import struct
import tempfile

import numpy as np


__all__ = ["read", "access", "mesh", "bind", "add_motion", "write"]

_DTYPES = {5120: "i1", 5121: "u1", 5122: "<i2", 5123: "<u2", 5125: "<u4", 5126: "<f4"}
_SHAPES = {"SCALAR": (1, 1), "VEC2": (1, 2), "VEC3": (1, 3), "VEC4": (1, 4),
           "MAT2": (2, 2), "MAT3": (3, 3), "MAT4": (4, 4)}
_UNSUPPORTED = {"KHR_draco_mesh_compression", "EXT_meshopt_compression",
                "KHR_meshopt_compression", "EXT_mesh_gpu_instancing"}
_JSON_LIMIT = 64 * 1024 * 1024
_MAX = (1 << 32) - 1


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _uint(value, label, low=0):
    _require(isinstance(value, (int, np.integer)) and not isinstance(value, bool)
             and low <= int(value) <= _MAX, f"invalid {label}: expected integer >= {low}")
    return int(value)


def _obj(x, label):
    _require(isinstance(x, dict), f"{label} must be an object")
    return x


def _list(doc, key):
    items = doc.get(key, [])
    _require(isinstance(items, list), f"{key} must be an array")
    return items


def _at(doc, key, index):
    entries = _list(doc, key)
    i = _uint(index, f"{key} index")
    _require(i < len(entries), f"{key} index {i} out of bounds")
    return _obj(entries[i], f"{key}[{i}]")


def _pairs(items):
    result = {}
    for key, value in items:
        _require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def _resources(value):
    # No URI resolver, external buffers, or fallback to undecoded compressed data.
    if isinstance(value, dict):
        _require("uri" not in value, "external/URI resources unsupported; use embedded bufferViews")
        if "extensions" in value:
            ext = _obj(value["extensions"], "extensions")
            _require(not _UNSUPPORTED.intersection(ext), "compressed or instanced geometry unsupported")
        for key, child in value.items():
            _require(isinstance(key, str), "JSON object keys must be strings")
            _resources(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _resources(child)
    elif isinstance(value, float):
        _require(math.isfinite(value), "non-finite JSON number")


def _buffer_length(doc):
    _obj(doc, "document")
    _require(len(_list(doc, "buffers")) == 1, "expected one embedded buffer")
    buf = _at(doc, "buffers", 0)
    _require("uri" not in buf, "external buffer URI unsupported")
    return _uint(buf.get("byteLength"), "buffers[0].byteLength", 1)


def _data(doc, binary):
    n = _buffer_length(doc)
    try:
        raw = memoryview(binary).cast("B")
    except (TypeError, ValueError) as exc:
        raise ValueError("expected contiguous binary data") from exc
    _require(len(raw) in (n, n + (-n % 4)) and not any(raw[n:]), "BIN length/padding mismatch")
    return raw[:n]


def _view(view, size):
    _obj(view, "bufferView")
    _require(_uint(view.get("buffer"), "bufferView.buffer") == 0, "invalid buffer reference")
    start = _uint(view.get("byteOffset", 0), "bufferView.byteOffset")
    length = _uint(view.get("byteLength"), "bufferView.byteLength", 1)
    _require(start + length <= size, "bufferView outside BIN bounds")
    if "byteStride" in view:
        stride = _uint(view["byteStride"], "byteStride", 4)
        _require(stride <= 252 and stride % 4 == 0, "invalid byteStride alignment or size")
    if "target" in view:
        _require(_uint(view["target"], "target") in (34962, 34963), "invalid bufferView target")
    return start, length


def _layout(doc, size, index):
    a = _at(doc, "accessors", index)
    _require("sparse" not in a, "sparse accessors unsupported")
    _require("bufferView" in a, "accessor without bufferView unsupported")
    view = _at(doc, "bufferViews", a["bufferView"])
    start, length = _view(view, size)
    kind = a.get("type")
    code = _uint(a.get("componentType"), "componentType")
    _require(isinstance(kind, str) and kind in _SHAPES and code in _DTYPES,
             "unsupported accessor type or componentType")
    normalized = a.get("normalized", False)
    _require(type(normalized) is bool and (not normalized or code in (5120, 5121, 5122, 5123)),
             "invalid normalized accessor")
    count = _uint(a.get("count"), "accessor.count", 1)
    offset = _uint(a.get("byteOffset", 0), "accessor.byteOffset")
    dtype = np.dtype(_DTYPES[code])
    width = dtype.itemsize
    cols, rows = _SHAPES[kind]
    # MAT2/MAT3 columns of small components may contain internal padding.
    column = rows * width
    pitch = (column + 3) & ~3 if cols > 1 else column
    stride = int(view.get("byteStride", cols * pitch))
    _require(offset % width == 0 and (start + offset) % (4 if cols > 1 else width) == 0,
             "misaligned accessor offset")
    _require(stride >= cols * pitch and stride % width == 0, "byteStride smaller than element")
    # The last matrix column need not have trailing alignment bytes.
    end = offset + (count - 1) * stride + (cols - 1) * pitch + column
    _require(end <= length, "accessor outside bufferView bounds")
    return (count, cols, rows), dtype, start + offset, (stride, pitch, width), normalized


def access(doc, binary, index):
    """Decode a dense accessor as (N,C). Normalized integers become float32."""
    raw = _data(doc, binary)
    shape, dtype, offset, strides, norm = _layout(doc, len(raw), index)
    a = _at(doc, "accessors", index)
    _resources(a)
    _resources(_at(doc, "bufferViews", a["bufferView"]))
    data = np.ndarray(shape, dtype=dtype, buffer=raw, offset=offset, strides=strides)
    data = data.reshape(shape[0], -1)
    if norm:
        data = data.astype(np.float32)
        data /= np.iinfo(dtype).max
        if dtype.kind == "i":
            np.maximum(data, -1., out=data)
    elif dtype.kind == "f":
        _require(np.isfinite(data).all(), "non-finite float accessor")
    return data


def _parents(doc):
    nodes = _list(doc, "nodes")
    parents = [-1] * len(nodes)
    for i, node in enumerate(nodes):
        for child in _list(_obj(node, "node"), "children"):
            _at(doc, "nodes", child)
            _require(parents[child] == -1, "node with multiple parents")
            parents[child] = i
    # Iterative traversal also handles chains deeper than Python's recursion limit.
    seen = bytearray(len(nodes))
    for start in range(len(nodes)):
        i = start
        while i != -1 and not seen[i]:
            seen[i] = 1
            i = parents[i]
        _require(i == -1 or seen[i] == 2, "cycle in node hierarchy")
        i = start
        while i != -1 and seen[i] == 1:
            seen[i] = 2
            i = parents[i]
    return parents


def _validate(doc, size):
    asset = _obj(doc.get("asset"), "asset")
    _require(asset.get("version") == "2.0" and asset.get("minVersion", "2.0") == "2.0",
             "expected glTF 2.0")
    try:
        _resources(doc)
    except RecursionError as exc:
        raise ValueError("cyclic or excessively nested JSON") from exc
    # Opaque shading and texture information can be retained verbatim. Never
    # assume a newly introduced required geometry extension is safe to ignore.
    for ext in _list(doc, "extensionsRequired"):
        _require(isinstance(ext, str) and
                 (ext.startswith(("KHR_materials_", "KHR_texture_")) or ext in
                  {"EXT_texture_webp", "EXT_texture_avif", "KHR_lights_punctual", "KHR_mesh_quantization"}),
                 f"unsupported required extension: {ext}")
    for view in _list(doc, "bufferViews"):
        _view(view, size)
    for i in range(len(_list(doc, "accessors"))):
        _layout(doc, size, i)
    for image in _list(doc, "images"):
        _at(doc, "bufferViews", _obj(image, "image").get("bufferView"))
        _require(isinstance(image.get("mimeType"), str), "missing embedded image mimeType")
    for texture in _list(doc, "textures"):
        for field, key in (("source", "images"), ("sampler", "samplers")):
            if field in _obj(texture, "texture"):
                _at(doc, key, texture[field])
    for material in _list(doc, "materials"):
        pbr = _obj(_obj(material, "material").get("pbrMetallicRoughness", {}), "PBR material")
        for owner, keys in ((material, ("normalTexture", "occlusionTexture", "emissiveTexture")),
                            (pbr, ("baseColorTexture", "metallicRoughnessTexture"))):
            for key in keys:
                if key in owner:
                    _at(doc, "textures", _obj(owner[key], key).get("index"))
    for item in _list(doc, "meshes"):
        for part in _list(_obj(item, "mesh"), "primitives"):
            attrs = _obj(_obj(part, "primitive").get("attributes"), "attributes")
            for i in attrs.values():
                _at(doc, "accessors", i)
            for target in _list(part, "targets"):
                for i in _obj(target, "morph target").values():
                    _at(doc, "accessors", i)
            if "indices" in part:
                _at(doc, "accessors", part["indices"])
            if "material" in part:
                _at(doc, "materials", part["material"])
    parents = _parents(doc)
    for node in _list(doc, "nodes"):
        for key, table in (("mesh", "meshes"), ("skin", "skins"), ("camera", "cameras")):
            if key in node:
                _at(doc, table, node[key])
    if "scene" in doc:
        _at(doc, "scenes", doc["scene"])
    for group in _list(doc, "scenes"):
        for root in _list(_obj(group, "scene"), "nodes"):
            _at(doc, "nodes", root)
            _require(parents[root] == -1, "scene references a non-root node")
    for skin in _list(doc, "skins"):
        joints = _list(_obj(skin, "skin"), "joints")
        for j in joints:
            _at(doc, "nodes", j)
        _require(joints and len(set(joints)) == len(joints), "expected unique skin joints")
        if "skeleton" in skin:
            _at(doc, "nodes", skin["skeleton"])
        if "inverseBindMatrices" in skin:
            a = _at(doc, "accessors", skin["inverseBindMatrices"])
            _require(a["type"] == "MAT4" and a["componentType"] == 5126 and a["count"] >= len(joints),
                     "invalid inverseBindMatrices accessor")
    for anim in _list(doc, "animations"):
        for sampler in _list(_obj(anim, "animation"), "samplers"):
            for k in ("input", "output"):
                _at(doc, "accessors", _obj(sampler, "sampler").get(k))
        for channel in _list(anim, "channels"):
            _at(anim, "samplers", _obj(channel, "channel").get("sampler"))
            target = _obj(channel.get("target"), "animation target")
            if "node" in target:
                _at(doc, "nodes", target["node"])


def read(path):
    """Read a GLB 2 JSON + BIN file. Never dereference a URI or decode an image."""
    with open(path, "rb") as file:
        size = os.fstat(file.fileno()).st_size
        _require(28 <= size <= _MAX and file.read(12) == struct.pack("<4sII", b"glTF", 2, size),
                 "invalid GLB header, version or length")

        def chunk_length(tag, limit):
            header = file.read(8)
            _require(len(header) == 8, "truncated GLB chunk header")
            length, actual = struct.unpack("<I4s", header)
            _require(actual == tag and 0 < length <= min(limit, size - file.tell()) and length % 4 == 0,
                     f"invalid {tag!r} chunk, order, alignment or bounds")
            return length

        def take(length):
            value = file.read(length)
            _require(len(value) == length, "truncated GLB chunk")
            return value

        try:
            meta = take(chunk_length(b"JSON", _JSON_LIMIT))
            doc = json.loads(meta.decode("utf-8"), object_pairs_hook=_pairs)
            del meta
        except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
            raise ValueError("invalid GLB JSON") from exc
        length = chunk_length(b"BIN\0", _MAX)
        n = _buffer_length(doc)
        _require(length == n + (-n % 4) and file.tell() + length == size, "BIN length mismatch")
        # Validate references and ranges before allocating the potentially large BIN.
        _validate(doc, n)
        binary = take(n)
        _require(not any(take(length-n)) and not file.read(1), "invalid BIN padding or trailing data")
    return doc, binary


def write(path, doc, binary):
    """Exclusively publish a complete GLB. Existing files and symlinks are never replaced."""
    raw = _data(doc, binary)
    _validate(doc, len(raw))
    meta = json.dumps(doc, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    meta += b" " * (-len(meta) % 4)
    padding = bytes(-len(raw) % 4)
    total = 28 + len(meta) + len(raw) + len(padding)
    _require(len(meta) <= _JSON_LIMIT and total <= _MAX, "GLB or JSON too large")
    dest = Path(path)
    # A same-directory hard link publishes with no TOCTOU window. Unsupported
    # filesystems fail closed instead of falling back to a clobbering rename.
    fd, temporary = tempfile.mkstemp(dir=dest.parent, prefix=".rig-glb-")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(struct.pack("<4sIII4s", b"glTF", 2, total, len(meta), b"JSON"))
            file.write(meta)
            file.write(struct.pack("<I4s", len(raw) + len(padding), b"BIN\0"))
            file.write(raw)
            file.write(padding)
            file.flush()
            os.fsync(file.fileno())
        os.link(temporary, dest)
    finally:
        os.unlink(temporary)


def _numbers(value, shape, label, dtype=np.float32):
    a = np.asarray(value)
    _require(a.shape == shape and a.dtype.kind in "iuf", f"expected numeric {label} of shape {shape}")
    with np.errstate(over="ignore", invalid="ignore"):
        a = a.astype(dtype, copy=False)
    _require(np.isfinite(a).all(), f"non-finite or out-of-range {label}")
    return a


def _identity(node):
    if "matrix" in node:
        _require(not {"translation", "rotation", "scale"}.intersection(node),
                 "node mixes matrix and TRS")
        matrix = _numbers(node["matrix"], (16,), "matrix", np.float64)
        return np.array_equal(matrix, np.eye(4).ravel())
    t = _numbers(node.get("translation", [0]*3), (3,), "translation", np.float64)
    s = _numbers(node.get("scale", [1]*3), (3,), "scale", np.float64)
    q = _numbers(node.get("rotation", [0, 0, 0, 1]), (4,), "rotation", np.float64)
    return not t.any() and (s == 1).all() and not q[:3].any() and abs(q[3]) == 1


def _geometry(doc, binary):
    _validate(doc, len(_data(doc, binary)))
    _require(len(_list(doc, "meshes")) == 1, "expected a single mesh")
    model = doc["meshes"][0]
    _require(len(_list(model, "primitives")) == 1, "expected a single primitive")
    part = model["primitives"][0]
    attrs = part["attributes"]
    _require(_uint(part.get("mode", 4), "primitive mode") == 4, "expected TRIANGLES")
    _require(not _list(doc, "skins") and not _list(doc, "animations")
             and not any(k.startswith(("JOINTS_", "WEIGHTS_")) for k in attrs),
             "expected an unskinned, unanimated mesh")
    _require(not part.get("targets") and "weights" not in model, "morph targets unsupported")
    instances = [i for i, n in enumerate(_list(doc, "nodes")) if "mesh" in n]
    _require(len(instances) == 1, "expected exactly one mesh node")
    node = root = instances[0]
    _require("weights" not in doc["nodes"][node], "morph weights unsupported")
    parents = _parents(doc)
    while True:
        _require(_identity(doc["nodes"][root]), "mesh node or ancestor has a non-identity transform")
        if parents[root] == -1:
            break
        root = parents[root]
    scenes = _list(doc, "scenes")
    _require(not scenes or any(root in s.get("nodes", []) for s in scenes), "mesh absent from scenes")

    pos = _at(doc, "accessors", attrs.get("POSITION"))
    _require(pos["componentType"] == 5126 and pos["type"] == "VEC3", "expected FLOAT VEC3 POSITION")
    p = access(doc, binary, attrs["POSITION"])
    _require(all(doc["accessors"][i]["count"] == len(p) for i in attrs.values()),
             "inconsistent vertex attribute counts")
    if "indices" in part:
        idx = _at(doc, "accessors", part["indices"])
        _require(idx["type"] == "SCALAR" and idx["componentType"] in (5121, 5123, 5125)
                 and not idx.get("normalized"), "indices must be unsigned integer SCALAR")
        _require("byteStride" not in doc["bufferViews"][idx["bufferView"]], "strided indices unsupported")
        indices = access(doc, binary, part["indices"])
        _require(int(indices.max()) < min(len(p), np.iinfo(indices.dtype).max),
                 "triangle index outside vertex bounds or reserved for primitive restart")
    else:
        indices = np.arange(len(p), dtype=np.int32)
    _require(indices.size % 3 == 0, "incomplete triangle")
    return p, indices.reshape(-1, 3), node, root


def mesh(doc, binary):
    """Return editable float32 positions in metres and int32 triangle indices."""
    p, triangles, _, _ = _geometry(doc, binary)
    return p.copy(order="C"), triangles.astype(np.int32, order="C", copy=True)


class _Builder:
    """Append aligned dense accessors without rebuilding existing bufferViews."""

    def __init__(self, doc, binary):
        self.doc = copy.deepcopy(doc)
        self.parts = [_data(doc, binary)]
        self.size = len(self.parts[0])

    def add(self, values, kind, code=5126, *, vertex=False, bounds=False):
        values = np.ascontiguousarray(values, dtype=_DTYPES[code])
        pad = -self.size % 4
        start = self.size + pad
        self.size = start + values.nbytes
        _require(self.size <= _MAX, "BIN too large for GLB")
        self.parts.extend((bytes(pad), memoryview(values).cast("B")))
        views = self.doc.setdefault("bufferViews", [])
        view = {"buffer": 0, "byteOffset": start, "byteLength": values.nbytes}
        if vertex:
            view["target"] = 34962
        views.append(view)
        a = {"bufferView": len(views)-1, "componentType": code, "count": len(values), "type": kind}
        if bounds:
            a.update(min=[float(values.min())], max=[float(values.max())])
        accessors = self.doc.setdefault("accessors", [])
        accessors.append(a)
        return len(accessors)-1

    def finish(self):
        self.doc["buffers"][0]["byteLength"] = self.size
        return self.doc, b"".join(self.parts)


def prepare_anigen(doc, binary, height):
    """Opt-in rebind of static AniGen joint_N exports. Never mutate input."""
    _validate(doc, len(_data(doc, binary)))
    _require(np.isfinite(height) and .1 <= height <= 10, "Expected character height in metres")
    _require(len(_list(doc, "skins")) == len(_list(doc, "meshes")) == 1
             and len(_list(doc, "scenes")) == 1 and not _list(doc, "animations")
             and not doc.get("extensions") and not doc.get("cameras"),
             "Expected a static, single-skinned AniGen GLB")
    skin=doc["skins"][0]
    ids=skin["joints"]
    nodes=doc["nodes"]
    _require(ids == list(range(1,len(nodes))) and len(ids)>1 and
             nodes[0].get("mesh")==0 and nodes[0].get("skin")==0 and
             set(nodes[0]) <= {"name","mesh","skin"} and
             all(nodes[k].get("name")==f"joint_{k-1}" and
                 set(nodes[k]) <= {"name","translation","children"} for k in ids),
             "Unexpected AniGen node hierarchy")
    parents=_parents(doc)
    roots=[i for i in ids if parents[i]==-1]
    _require(roots == [skin.get("skeleton")] and
             sorted(doc["scenes"][0].get("nodes",[])) == [0,roots[0]],
             "Expected one AniGen armature and one mesh")
    ibm=access(doc,binary,skin.get("inverseBindMatrices"))
    _require(ibm.shape==(len(ids),16), "Expected a bind matrix for every joint")
    world=-ibm[:,12:15].astype(float)
    local=np.array([nodes[k].get("translation",[0,0,0]) for k in ids],float)
    for i,k in enumerate(ids):
        if parents[k]!=-1:
            local[i]+=world[parents[k]-1]
    _require(np.allclose(ibm[:,:12],np.eye(4).reshape(16)[:12],atol=1.e-5) and
             np.allclose(ibm[:,15],1) and np.allclose(world,local,atol=1.e-5),
             "Expected the original neutral AniGen bind pose")
    builder=_Builder(doc,binary)
    out=builder.doc
    out.pop("skins")
    out["nodes"]=[{"mesh":0}]
    out["scenes"]=[{"nodes":[0]}]
    parts=out["meshes"][0]["primitives"]
    _require(len(parts)==1 and set(parts[0]["attributes"]) ==
             {"POSITION","NORMAL","TEXCOORD_0","JOINTS_0","WEIGHTS_0"},
             "Expected one textured AniGen primitive")
    attrs=parts[0]["attributes"]
    del attrs["JOINTS_0"],attrs["WEIGHTS_0"]
    points,_,_,_=_geometry(out,binary)
    # AniGen's tested image pipeline exports a normalized -Z facing body.
    flip=np.array([-1.,1.,-1.])
    points=points*flip
    size=np.ptp(points[:,1])
    _require(size>1.e-6, "Degenerate mesh height")
    points[:,1]-=points[:,1].min()
    normal=access(doc,binary,attrs["NORMAL"])
    _require(normal.shape==points.shape, "Expected one normal per vertex")
    attrs["POSITION"]=builder.add(points*(height/size),"VEC3",vertex=True,bounds=True)
    attrs["NORMAL"]=builder.add(normal*flip,"VEC3",vertex=True)
    return builder.finish()


def _influences(ids, weights, n, joints):
    ids, weights = np.asarray(ids), np.asarray(weights)
    _require(ids.shape == (n, 4) and ids.dtype.kind in "iu"
             and int(ids.min()) >= 0 and int(ids.max()) < joints,
             "expected (N,4) integer joint ids within skin.joints")
    _require(weights.shape == (n, 4) and weights.dtype.kind == "f"
             and np.isfinite(weights).all() and weights.min() >= 0 and weights.max() <= 1,
             "expected (N,4) finite float weights in [0,1]")
    sums = weights.sum(axis=1, dtype=np.float64)
    _require((np.abs(sums-1) <= 1e-3).all(), "weights must sum to one per vertex")
    code = 5121 if joints <= 256 else 5123
    ids = ids.astype(_DTYPES[code], copy=True)
    w = weights.astype(np.float32, copy=True)
    w /= sums[:, None]
    # glTF forbids repeated nonzero influences. Combine them without sorting.
    for j in range(3, 0, -1):
        for i in range(j):
            duplicate = (ids[:, i] == ids[:, j]) & (w[:, j] > 0)
            if duplicate.any():
                w[duplicate, i] += w[duplicate, j]
                w[duplicate, j] = 0
    np.minimum(w, 1., out=w)  # Roundoff after combining coincident joints.
    ids[w == 0] = 0
    return ids, w, code


def bind(doc, binary, bones, ids, weights):
    """Bind absolute [name, parent, head, tail] bones, starting with Root (-1).

    ids index the input bone sequence. Zero weights may pad up to four slots.
    Bone tails are retained as absolute metre coordinates in node.extras.tail.
    """
    p, _, node, root = _geometry(doc, binary)
    _require(isinstance(bones, (list, tuple)) and 1 <= len(bones) <= 65536,
             "expected 1..65536 bones")
    result = _Builder(doc, binary)
    out = result.doc
    nodes = out["nodes"]
    base = len(nodes)
    names, parents = set(), []
    heads = np.empty((len(bones), 3), dtype=np.float64)
    for i, bone in enumerate(bones):
        _require(isinstance(bone, (list, tuple)) and len(bone) == 4, "invalid bone record")
        name, parent, head, tail = bone
        _require(isinstance(name, str) and name.strip() and name not in names,
                 "bone names must be nonempty and unique")
        names.add(name)
        parent = _uint(parent, "bone parent", -1)
        if i == 0:
            _require(name == "Root" and parent == -1, "first bone must be Root with parent -1")
        else:
            _require(0 <= parent < len(bones) and parent != i, "invalid bone parent")
        parents.append(parent)
        heads[i] = _numbers(head, (3,), "head", np.float64)
        tip = _numbers(tail, (3,), "tail", np.float64)
        nodes.append({"name": name, "rotation": [0, 0, 0, 1], "extras": {"tail": tip.tolist()}})
    _numbers(heads, heads.shape, "heads")
    for i, parent in enumerate(parents):
        local = heads[i]
        if parent != -1:
            nodes[base+parent].setdefault("children", []).append(base+i)
            local = local - heads[parent]
        _numbers(local, (3,), "local bone translation")
        nodes[base+i]["translation"] = local.tolist()
    _parents(out)  # Reject cycles, including disconnected subtrees.
    ids, weights, code = _influences(ids, weights, len(p), len(bones))
    attrs = out["meshes"][0]["primitives"][0]["attributes"]
    attrs["JOINTS_0"] = result.add(ids, "VEC4", code, vertex=True)
    attrs["WEIGHTS_0"] = result.add(weights, "VEC4", vertex=True)
    # Each row below contains one column-major MAT4. T(head)^-1 = T(-head).
    ibm = np.tile(np.eye(4, dtype=np.float32).reshape(1, 16), (len(bones), 1))
    ibm[:, 12:15] = -heads
    out["skins"] = [{"joints": list(range(base, len(nodes))), "skeleton": base,
                     "inverseBindMatrices": result.add(ibm, "MAT4")}]
    nodes[node]["skin"] = 0
    if not out.get("scenes"):
        out.update(scene=0, scenes=[{"nodes": [root]}])
    for scene in out["scenes"]:
        if root in scene.get("nodes", []):
            scene["nodes"].append(base)
    return result.finish()


def add_motion(doc, binary, name, seconds, translations, rotations):
    """Replace all clips with one LINEAR clip of local TR + xyzw in skin[0] order."""
    _validate(doc, len(_data(doc, binary)))
    _require(isinstance(name, str) and name.strip(), "expected a nonempty animation name")
    joints = _at(doc, "skins", 0)["joints"]
    _require(all("matrix" not in doc["nodes"][i] for i in joints),
             "animation requires TRS joints, not matrix nodes")
    seconds = np.asarray(seconds)
    _require(seconds.ndim == 1 and seconds.size > 0, "expected nonempty 1D seconds")
    _require(seconds.dtype.kind in "iuf" and (seconds >= 0).all(), "invalid negative time")
    t = _numbers(seconds, seconds.shape, "seconds")
    _require((t[1:] > t[:-1]).all(), "seconds must increase strictly in float32")
    shape = (len(t), len(joints))
    tr = _numbers(translations, shape+(3,), "translations")
    q = _numbers(rotations, shape+(4,), "rotations", np.float64)
    # Scale first so normalization also works for very large/small finite inputs.
    scale = np.max(np.abs(q), axis=2, keepdims=True)
    _require((scale > 0).all(), "zero quaternion")
    q = q / scale
    q /= np.linalg.norm(q, axis=2, keepdims=True)
    q = q.astype(np.float32)  # Choose hemispheres at the stored precision.
    dot = (q[1:] * q[:-1]).sum(axis=2)
    q[1:] *= np.cumprod(np.where(dot < 0, -1, 1), axis=0)[..., None]
    result = _Builder(doc, binary)
    time_index = result.add(t, "SCALAR", bounds=True)
    samplers, channels = [], []
    for j, joint in enumerate(joints):
        for path, values, kind in (("translation", tr, "VEC3"), ("rotation", q, "VEC4")):
            output = result.add(values[:, j], kind)
            channels.append({"sampler": len(samplers), "target": {"node": joint, "path": path}})
            samplers.append({"input": time_index, "output": output, "interpolation": "LINEAR"})
    result.doc["animations"] = [{"name": name, "samplers": samplers, "channels": channels}]
    return result.finish()
