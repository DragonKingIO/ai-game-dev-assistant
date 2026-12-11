"""Validate the fixed beacon GLB and the corresponding preview frames."""
import hashlib
import json
import struct


def require(test, detail):
    if not test:
        raise ValueError(detail)

def sha(data):
    return hashlib.sha256(data).hexdigest()

def verify_beacon(folder, receipt, albedo_hash):
    data = (folder/'beacon.glb').read_bytes()
    require(sha(data)==receipt['glb_sha256'], 'GLB digest')
    magic,ver,size = struct.unpack_from('<4sII',data)
    require((magic,ver,size)==(b'glTF',2,len(data)), 'GLB header')
    n,kind = struct.unpack_from('<I4s',data,12)
    require(kind==b'JSON','GLB JSON')
    doc = json.loads(data[20:20+n])
    size,kind = struct.unpack_from('<I4s',data,20+n)
    blob = data[28+n:]
    require(kind==b'BIN\0' and size==len(blob),'GLB binary size')
    def view(index):
        v=doc['bufferViews'][index]
        start=v.get('byteOffset',0)
        chunk=blob[start:start+v['byteLength']]
        require(len(chunk)==v['byteLength'],'buffer view length')
        return chunk
    def image_hash(ref):
        img=doc['images'][doc['textures'][ref['index']]['source']]
        return sha(view(img['bufferView']))
    mr_hash = sha((folder/'beacon_mr.png').read_bytes())
    for material in doc['materials']:
        pbr = material['pbrMetallicRoughness']
        require(image_hash(pbr['baseColorTexture'])==albedo_hash, 'albedo embedded in '+material['name'])
        require(image_hash(pbr['metallicRoughnessTexture'])==mr_hash, 'MR atlas attached')
    nodes=doc['nodes']
    skin=doc['skins'][0]
    require({nodes[i]['name'] for i in skin['joints']}=={'Pedestal','ScanHead'},'skin joints')
    obj=next(item for item in nodes if 'mesh' in item and item.get('skin')==0)
    primitives=doc['meshes'][obj['mesh']]['primitives']
    for prim in primitives:
        require({'POSITION','TEXCOORD_0','JOINTS_0','WEIGHTS_0'}<=set(prim['attributes']), 'skin attributes')
    tris=sum(doc['accessors'][p['indices']]['count']//3 for p in primitives)
    require(tris==2792 and len(primitives)==5,'mesh triangles or materials')
    clip=next(a for a in doc['animations'] if a['name']=='Beacon Scan')
    channel=next(c for c in clip['channels'] if nodes[c['target']['node']]['name']=='ScanHead' and c['target']['path']=='rotation')
    sampler=clip['samplers'][channel['sampler']]
    knots=doc['accessors'][sampler['input']]
    rots=doc['accessors'][sampler['output']]
    require(knots['count']==rots['count'] and abs(knots['max'][0]-knots['min'][0]-2)<1e-4,'2 second scan')
    require(rots['componentType']==5126 and rots['type']=='VEC4','rotation format')
    raw=view(rots['bufferView'])
    offset=rots.get('byteOffset',0)
    stride=doc['bufferViews'][rots['bufferView']].get('byteStride',16)
    quats=[struct.unpack_from('<4f',raw,offset+i*stride) for i in range(rots['count'])]
    require(max(max(q[j] for q in quats)-min(q[j] for q in quats) for j in range(4))>.25,'static animation')
    require(max(abs(a-b) for a,b in zip(quats[0],quats[-1]))<1e-4, 'loop closure')
    require(len({sha((folder/f'beacon_f{frame:02d}.png').read_bytes()) for frame in [1,13,37]})==3,'rendered poses')
    return dict(sha256=sha(data),triangles=tris,materials=len(primitives),duration_s=2)
