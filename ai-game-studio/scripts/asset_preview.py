"""Bounded orthographic PNG rendering for one static indexed GLB mesh."""
import json
import math
import struct
import zlib

import asset_format

SIZE = 256
MAX_BYTES = 512 * 1024
MAX_VERTICES = 4096
MAX_TRIANGLES = 512
PLANES = ((0, 1, 2, "XY"), (0, 2, 1, "XZ"), (2, 1, 0, "ZY"))


def geometry(data):
    require = asset_format.require
    require(28 <= len(data) <= MAX_BYTES, "Preview GLB size out of range")
    length, tag = struct.unpack_from("<I4s", data, 12)
    require(tag == b"JSON" and length <= 32768 and length + 28 <= len(data), "Invalid preview JSON chunk")
    doc = json.loads(data[20:20 + length])
    require(len(doc["meshes"]) == len(doc["nodes"]) == len(doc["scenes"]) == 1
            and doc.get("scene", 0) == 0 and doc["scenes"][0]["nodes"] == [0]
            and doc["nodes"][0].get("mesh") == 0
            and not (doc["nodes"][0].keys() & {"matrix", "translation", "rotation", "scale", "children", "skin"})
            and not any(doc.get(k) for k in ("extensionsUsed", "extensionsRequired", "animations", "skins")),
            "Preview requires one static untransformed mesh")
    parts = doc["meshes"][0]["primitives"]
    require(len(parts) == 1 and "targets" not in parts[0], "Preview requires one static primitive")
    part = parts[0]
    positions = doc["accessors"][part["attributes"]["POSITION"]]
    indices = doc["accessors"][part["indices"]]
    require(positions["componentType"] == 5126 and not positions.get("normalized")
            and 0 < positions["count"] <= MAX_VERTICES
            and 0 < indices["count"] <= MAX_TRIANGLES * 3, "Unsupported preview accessor or mesh size")
    asset_format.inspect_glb(data)
    binary = memoryview(data)[28 + length:]

    def read(accessor, fmt):
        view = doc["bufferViews"][accessor["bufferView"]]
        offset = view.get("byteOffset", 0) + accessor.get("byteOffset", 0)
        stride = view.get("byteStride", struct.calcsize(fmt))
        return [struct.unpack_from(fmt, binary, offset + i * stride) for i in range(accessor["count"])]

    vertices = read(positions, "<3f")
    require(all(math.isfinite(v) for p in vertices for v in p), "Non-finite preview coordinates")
    order = read(indices, {5121: "<B", 5123: "<H", 5125: "<I"}[indices["componentType"]])
    return [tuple(vertices[j] for (j,) in order[k:k+3]) for k in range(0, len(order), 3)]


def render(data):
    triangles = geometry(data)

    def projected_area(plane):
        x, y = plane[:2]
        return sum(abs((b[x]-a[x])*(c[y]-a[y]) - (b[y]-a[y])*(c[x]-a[x])) for a,b,c in triangles)

    plane = max(PLANES, key=projected_area)
    asset_format.require(projected_area(plane) > 0, "Degenerate preview mesh")
    x, y, depth, label = plane
    points = [p for triangle in triangles for p in triangle]
    xmin, xmax = min(p[x] for p in points), max(p[x] for p in points)
    ymin, ymax = min(p[y] for p in points), max(p[y] for p in points)
    scale = (SIZE - 24) / max(xmax-xmin, ymax-ymin)
    cx, cy = (xmax+xmin)/2, (ymax+ymin)/2
    pixels = bytearray([24]) * (SIZE * SIZE)
    # Painter ordering and scanlines show the mesh surface; bright edges show its actual topology.
    for triangle in sorted(triangles, key=lambda t: sum(p[depth] for p in t)):
        coords = [(round((p[x]-cx)*scale + SIZE/2), round((cy-p[y])*scale + SIZE/2)) for p in triangle]
        edges = list(zip(coords, coords[1:] + coords[:1]))
        for row in range(min(v for _,v in coords), max(v for _,v in coords)):
            sy = row + 0.5
            hits = [ax + (sy-ay)*(bx-ax)/(by-ay) for (ax,ay),(bx,by) in edges if min(ay,by) <= sy < max(ay,by)]
            if len(hits) == 2:
                left, right = math.ceil(min(hits)), math.ceil(max(hits))
                pixels[row*SIZE+left:row*SIZE+right] = bytes([139]) * (right-left)
        for (ax,ay),(bx,by) in edges:
            steps = max(abs(bx-ax), abs(by-ay), 1)
            for i in range(steps+1):
                px = ax + round((bx-ax)*i/steps)
                py = ay + round((by-ay)*i/steps)
                pixels[py*SIZE+px] = 238

    def chunk(tag, payload):
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload))

    rows = b"".join(b"\0" + pixels[r*SIZE:(r+1)*SIZE] for r in range(SIZE))
    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", SIZE, SIZE, 8, 0, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    return png, {"projection": "orthographic", "plane": label, "width": SIZE, "height": SIZE,
                 "triangles": len(triangles), "source_sha256": asset_format.digest(data)}
