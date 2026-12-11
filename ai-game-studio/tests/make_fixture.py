"""Create an original one-triangle GLB for offline cross-client acceptance."""
import json
from pathlib import Path
import struct
import sys


def triangle():
    positions = struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0)
    indices = struct.pack("<3H", 0, 1, 2)
    doc = {
        "asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes":[0]}],
        "nodes": [{"mesh":0}],
        "meshes":[{"primitives":[{"attributes":{"POSITION":0},"indices":1}]}],
        "buffers":[{"byteLength":42}],
        "bufferViews":[{"buffer":0,"byteOffset":0,"byteLength":36},
                       {"buffer":0,"byteOffset":36,"byteLength":6}],
        "accessors":[{"bufferView":0,"type":"VEC3","componentType":5126,"count":3,
                      "min":[0,0,0],"max":[1,1,0]},
                     {"bufferView":1,"type":"SCALAR","componentType":5123,"count":3}]
    }
    raw = json.dumps(doc,separators=(",",":")).encode()
    meta = raw + b" " * (-len(raw) % 4)
    binary = positions + indices + bytes(2)
    return (struct.pack("<4sII",b"glTF",2,28+len(meta)+len(binary))
            + struct.pack("<I4s",len(meta),b"JSON")+meta
            + struct.pack("<I4s",len(binary),b"BIN\0")+binary)


if __name__ == "__main__":
    with Path(sys.argv[1]).open("xb") as file:
        file.write(triangle())
