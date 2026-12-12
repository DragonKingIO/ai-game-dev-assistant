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


def clip():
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
