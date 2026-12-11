"""Standalone, stdlib-only worker for embedded, indexed triangle GLBs."""
import hashlib
import json
import struct
import zipfile

LIMIT = 8 * 1024 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def inspect_glb(data, *, limit=LIMIT):
    require(20 <= len(data) <= limit, "GLB size out of range")
    require(struct.unpack_from("<4sII", data) == (b"glTF", 2, len(data)), "invalid GLB header")
    offset = 12
    chunks = []
    while offset < len(data):
        length, tag = struct.unpack_from("<I4s", data, offset)
        offset += 8
        require(length % 4 == 0 and offset + length <= len(data), "invalid chunk bounds")
        chunks.append((tag, data[offset:offset+length]))
        offset += length
    require([chunk[0] for chunk in chunks] == [b"JSON", b"BIN\0"], "expected JSON and embedded BIN")
    doc = json.loads(chunks[0][1])
    buffers = doc["buffers"]
    binary = chunks[1][1]
    require(doc["asset"]["version"] == "2.0" and len(buffers) == 1 and "uri" not in buffers[0], "embedded glTF 2.0 required")
    size = buffers[0]["byteLength"]
    require(0 <= len(binary) - size <= 3, "BIN size mismatch")
    views = doc["bufferViews"]
    for view in views:
        start = view.get("byteOffset", 0)
        require(view["buffer"] == 0 and start >= 0 and 0 < view["byteLength"] <= size-start, "bufferView outside BIN")
    for image in doc.get("images", []):
        require("uri" not in image and 0 <= image["bufferView"] < len(views), "external or missing image")
    triangles = 0
    primitives = 0
    accessors = doc["accessors"]
    widths = {5120:1,5121:1,5122:2,5123:2,5125:4,5126:4}
    components = {"SCALAR":1,"VEC2":2,"VEC3":3,"VEC4":4}
    def check_attribute(index):
        require(type(index) is int and 0 <= index < len(accessors), "invalid attribute accessor")
        a = accessors[index]
        require("sparse" not in a and a.get("type") in components,"unsupported vertex attribute")
        vi = a["bufferView"]
        require(type(vi) is int and 0 <= vi < len(views),"invalid attribute bufferView")
        view = views[vi]
        width = widths[a["componentType"]] * components[a["type"]]
        count, offset, stride = a["count"], a.get("byteOffset",0), view.get("byteStride",width)
        require(type(count) is int and count > 0 and offset >= 0 and stride >= width and
                offset + (count-1)*stride + width <= view["byteLength"], "attribute outside bufferView")
        return count
    for mesh in doc["meshes"]:
        for part in mesh["primitives"]:
            require(part.get("mode", 4) == 4, "only triangle lists supported")
            pos, idx = part["attributes"]["POSITION"], part["indices"]
            require(all(0 <= i < len(accessors) for i in (pos, idx)), "bad accessor index")
            position, indices = accessors[pos], accessors[idx]
            require(position["type"] == "VEC3" and position["count"] > 0, "invalid positions")
            for index in part["attributes"].values():
                require(check_attribute(index) == position["count"], "inconsistent attribute count")
            fmt = {5121: "B", 5123: "H", 5125: "I"}[indices["componentType"]]
            require(indices["type"] == "SCALAR" and "sparse" not in indices, "invalid index format")
            count = indices["count"]
            require(count > 0 and count % 3 == 0, "invalid triangle list")
            vi = indices["bufferView"]
            require(0 <= vi < len(views), "invalid index bufferView")
            view = views[vi]
            start = indices.get("byteOffset", 0)
            length = count * struct.calcsize("<" + fmt)
            require(start >= 0 and start + length <= view["byteLength"] and "byteStride" not in view, "invalid index bounds")
            start += view.get("byteOffset", 0)
            require(all(i[0] < position["count"] for i in struct.iter_unpack("<" + fmt, binary[start:start+length])), "vertex index outside POSITION")
            triangles += count // 3
            primitives += 1
    require(triangles > 0, "empty triangle mesh")
    return dict(meshes=len(doc["meshes"]), primitives=primitives, triangles=triangles,
                materials=len(doc.get("materials", [])), images=len(doc.get("images", [])))


def restore(archive):
    with zipfile.ZipFile(archive) as z:
        require(z.namelist() == ["asset.glb", "manifest.json"], "invalid backup members")
        require(z.getinfo("asset.glb").file_size <= LIMIT and z.getinfo("manifest.json").file_size < 4096, "backup exceeds bounds")
        data = z.read("asset.glb")
        manifest = json.loads(z.read("manifest.json"))
    require(manifest == {"bytes": len(data), "sha256": digest(data), "asset": inspect_glb(data)}, "backup manifest mismatch")
    return data, manifest


