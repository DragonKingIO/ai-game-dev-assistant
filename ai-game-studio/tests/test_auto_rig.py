"""Math and owner-CLI checks. No downloads, provider or user model."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
import tempfile
import numpy as np

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"modules"))
sys.path.insert(0,str(ROOT/"tests"))
from test_rig_glb import fixture
from test_rigify_bridge import skeleton
import rig_fit
import rig_glb as g
import rig_motion as m


def clip(off_axis=False):
    data=skeleton()
    ids=list(data)
    heads=np.array([v for _,v in data.values()])
    parents=[ids.index(v) if v else -1 for v,_ in data.values()]
    bones=[[n,j,p,p+[0,.05,0]] for n,j,p in zip(ids,parents,heads)]
    d,b=g.bind(*fixture(),bones,np.zeros((3,4),int),np.tile([1.,0,0,0],(3,1)))
    t=np.arange(31)/30
    tr=np.tile(np.array([p-heads[j] if j!=-1 else p for p,j in zip(heads,parents)]),(len(t),1,1))
    tr[:,0,2]=t
    # A source with animated bone length must never silently scale target arms.
    tr[:,ids.index("Hand.L"),0]+=np.sin(t*np.pi)*.12
    if off_axis:
        tr[:,ids.index("Hand.L"),2]+=np.sin(t*np.pi)*.19
    q=np.tile([0.,0.,0.,1.],(len(t),len(heads),1))
    return (d,b),g.add_motion(d,b,"walk",t,tr,q)


class AutoRig(unittest.TestCase):
    def test_transfer_and_root(self):
        target,(src,b)=clip()
        t,v,q,info=m.retarget(target[0],src,b)
        self.assertEqual(len(t),31)
        self.assertEqual(info['target_joints'],23)
        np.testing.assert_allclose(v[:,0,2],t,atol=1e-6)
        np.testing.assert_allclose(np.linalg.norm(q,axis=2),1.,atol=1e-6)
        self.assertTrue(((q[1:]*q[:-1]).sum(-1)>0).all())
        np.testing.assert_allclose(v[:,list(skeleton()).index("Hand.L"),0],.27,atol=1e-5)

    def test_compensate_extended_wrist(self):
        target,(src,b)=clip(off_axis=True)
        times,v,q,info=m.retarget(target[0],src,b)
        names=list(skeleton())
        clav=q[:,names.index("Clavicle.L")]
        swing=np.degrees(2*np.arccos(np.clip(abs(clav[:,3]),0,1)))
        self.assertGreater(swing[15],5.)
        self.assertLessEqual(swing.max(),22.001)
        np.testing.assert_allclose(swing[[0,-1]],0.,atol=.001)
        np.testing.assert_allclose(abs(q[:,names.index("Clavicle.R"),3]),1.)
        for k in ("UpperArm.L","LowerArm.L","Hand.L"):
            self.assertLess(np.ptp(np.linalg.norm(v[:,names.index(k)],axis=-1)),1.e-6)
        self.assertTrue(np.isfinite(q).all())

    def test_anigen_copy_and_limits(self):
        import copy
        d,b=fixture()
        d['nodes']=[{'mesh':0}]
        attrs=d['meshes'][0]['primitives'][0]['attributes']
        attrs.pop('COLOR_0')
        a=g._Builder(d,b)
        a.doc['meshes'][0]['primitives'][0]['attributes']['NORMAL']=a.add(
            np.tile([0.,0.,1.],(3,1)),'VEC3',vertex=True)
        bones=[['Root',-1,[0,0,0],[0,.5,0]],['joint_1',0,[0,.5,0],[0,.7,0]]]
        doc,buf=g.bind(*a.finish(),bones,np.zeros((3,4),int),np.tile([1.,0,0,0],(3,1)))
        doc["nodes"][1]["name"]="joint_0"
        for node in doc['nodes'][1:]:
            node.pop("rotation",None)
            node.pop("extras",None)
        original=copy.deepcopy(doc)
        new,binary=g.prepare_anigen(doc,buf,1.8)
        p,tri=g.mesh(new,binary)
        self.assertAlmostEqual(float(p[:,1].max()),1.8,places=5)
        self.assertGreater(p[0,0],0.)
        self.assertEqual(doc,original)
        self.assertNotIn('skins',new)
        self.assertEqual(new['images'],doc['images'])
        self.assertEqual(binary[:len(buf)],buf)
        for h in (0.,float('nan'),float('inf')):
            with self.assertRaises(ValueError):
                g.prepare_anigen(doc,buf,h)
        doc['nodes'][1]['translation'][0]=1.
        with self.assertRaises(ValueError):
            g.prepare_anigen(doc,buf,1.8)
        with self.assertRaises(ValueError):
            g.prepare_anigen(*clip()[1],1.8)

    def test_wrist_twist_and_contact(self):
        target,(src,b)=clip(off_axis=True)
        ids=list(skeleton())
        wrist=ids.index('Hand.L')
        node=target[0]['nodes'][target[0]['skins'][0]['joints'][wrist]]
        node['extras']['tail']=[.8,1.46,0.]
        _,v,q,_=m.retarget(target[0],src,b)
        node.pop('extras')
        _,v0,q0,_=m.retarget(target[0],src,b)
        np.testing.assert_allclose(v,v0)
        np.testing.assert_allclose(q[[0,-1]],q0[[0,-1]])
        np.testing.assert_allclose(np.delete(q,wrist,1),np.delete(q0,wrist,1))
        self.assertGreater(float(np.max(np.abs(q[:,wrist]-q0[:,wrist]))),.001)

    def test_bad_inputs(self):
        target,(src,b)=clip()
        for cli,fps in ((1,30),(0,0),(-1,30),(0,121)):
            with self.assertRaises(ValueError):
                m.retarget(target[0],src,b,cli,fps)
        with self.assertRaises(ValueError):
            rig_fit.skin(np.zeros((400,3)),np.arange(600).reshape(-1,3)%400)
        src["nodes"][src["skins"][0]["joints"][-1]]["name"]="other"
        with self.assertRaisesRegex(ValueError,"Missing"):
            m.retarget(target[0],src,b)

    def test_cli_bytes_and_no_overwrite(self):
        target,src=clip()
        with tempfile.TemporaryDirectory() as folder:
            base=Path(folder)
            g.write(base/"target.glb",*target)
            g.write(base/"source.glb",*src)
            cmd=[sys.executable,"-B",str(ROOT/"scripts/studio.py"),"auto-rig","retarget",
                 "target.glb","--motion","source.glb","--output","result.glb"]
            first=subprocess.run(cmd,cwd=base,capture_output=True)
            self.assertEqual(first.returncode,0,first.stderr)
            self.assertFalse(json.loads(first.stdout)["allocated"])
            p=base/"result.glb"
            d,b=g.read(p)
            self.assertEqual(len(d["animations"][0]["channels"]),46)
            self.assertTrue(b.startswith(target[1]))
            old=p.read_bytes()
            self.assertNotEqual(subprocess.run(cmd,cwd=base,capture_output=True).returncode,0)
            self.assertEqual(p.read_bytes(),old)

if __name__=="__main__":
    unittest.main()
