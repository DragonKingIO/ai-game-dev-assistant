"""Motion-source invariants. Real captures are kept out of the distribution."""
import sys
from pathlib import Path
import unittest
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_auto_rig import clip
import rig_capture as rc


def take():
    seq=np.ones((40,33,4))
    for i,s in enumerate([1,-1]):
        for k,xyz in [(11,(.2*s,1.4,0)),(13,(.28*s,1.12,0)),(15,(.34*s,.89,.07)),
                      (23,(.1*s,1,0)),(25,(.1*s,.55,.03)),(27,(.1*s,.1,0)),
                      (29,(.1*s,.03,0)),(31,(.1*s,.02,.1))]:
            seq[:,k+i,:3]=xyz
    seq[:,15,2]+=.14*np.sin(np.arange(40)*.11)
    return seq


class MotionCapture(unittest.TestCase):
    def test_fixed_bones_and_no_invented_root_path(self):
        (doc,_),_=clip()
        seq=take()
        seq[4,15,3]=.1
        t,v,q,info=rc.solve(doc,rc.from_video(seq),60,30,'mediapipe')
        self.assertEqual(len(t),20)
        self.assertEqual(info['missing_samples']['LWRI'],1)
        self.assertFalse(info['root_translation'])
        np.testing.assert_allclose(np.linalg.norm(q,axis=2),1)
        self.assertLess(np.max(np.ptp(v,axis=0)),1e-7)
        self.assertGreater(np.ptp(q,axis=0).max(),.01)

    def test_occlusion(self):
        seq=take()
        seq[2:30,15,3]=0
        with self.assertRaisesRegex(ValueError,'LWRI'):
            rc._sample(rc.from_video(seq),60,30)

    def test_mirror(self):
        (doc,_),_=clip()
        seq=take()
        seq[:,:,0]*=-1
        with self.assertRaisesRegex(ValueError,'unmirrored'):
            rc.solve(doc,rc.from_video(seq),60,30,'mediapipe')

    def test_optical_heading_and_root(self):
        (doc,_),_=clip()
        points=rc.from_video(take())
        for side in 'LR':
            points[side+'FWT']=points[side+'BWT']=points[side+'HIP']
            points[side+'WRA']=points[side+'WRB']=points[side+'WRI']
        points={k:v+np.linspace(0,1,40)[:,None]*[0.,0.,1.] for k,v in points.items()}
        t,v,q,info=rc.solve(doc,points,60,30,'c3d')
        self.assertTrue(info['root_translation'])
        self.assertGreater(v[-1,1,2]-v[0,1,2],.7)

    def test_requires_explicit_weights(self):
        with self.assertRaisesRegex(ValueError,'pose-model'):
            rc.video_points('not-opened.mp4',None)

    def test_packet_clock_overrides_container(self):
        times=np.r_[0.,np.arange(2,112)*(1001./30)]
        self.assertAlmostEqual(rc.clock_rate(times,25),30000/1001)
        self.assertAlmostEqual(rc.clock_rate(np.r_[times,0],25),30000/1001)
        self.assertEqual(rc.clock_rate(np.zeros(12),24),24)
        with self.assertRaisesRegex(ValueError,'Non-monotonic'):
            rc.clock_rate([0,34,68,0,136,170],30)
        with self.assertRaisesRegex(ValueError,'Irregular'):
            rc.clock_rate([0,30,60,120,150,180],30)
