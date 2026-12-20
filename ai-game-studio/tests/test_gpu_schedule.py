"""No allocations. Exercise selection, damaged samples and refusal paths."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import gpu_schedule as sched
import workspace_cli


class Selection(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)

    def sample(self, hw, times, *, size=None, age=0, gpu=None, corrupt=False):
        model={"T4":"Tesla T4","G4":"NVIDIA RTX PRO 6000 Blackwell Server Edition",
               "H100":"NVIDIA H100 80GB HBM3","L4":"NVIDIA L4"}[hw]
        spec=dict(size=size or [960,540],samples=8,frames=[11,12,13],scene="car.blend",
                  files={"car.blend":"f"*64},driver=None,backend="OPTIX",blender="5.3.1")
        rows=[]
        path=self.root/(hw+str(time.time_ns())+".zip")
        with zipfile.ZipFile(path,"w") as z:
            for i,t in enumerate(times):
                data=b"\xff\xd8"+bytes([i])+b"\xff\xd9"
                rows.append(dict(index=11+i,seconds=t,render_s=t,sha256=hashlib.sha256(data).hexdigest()))
                z.writestr(f"{i}.jpg",data if not corrupt else b"x")
            z.writestr("report.json",json.dumps(dict(schema="studio/cycles-v1",spec=spec,
                workspace="e"*32,hardware=hw,gpu=gpu or model,device=model,memory_mib=15000 if hw=="T4" else 80000,
                setup_s=5,epoch=time.time()-age,frames=rows)))
        return path

    def choose(self,paths,**opts):
        a=dict(hardware="auto",minutes=5,batch_cap_cu="5",benchmarks=paths,
               exclude_gpu=[],min_memory_mib=0)
        args=argparse.Namespace(**{**a,**opts})
        sched.choose(args,workspace_cli.estimate)
        return args.hardware

    def test_measured_warm_speed_beats_model_name(self):
        data=[self.sample("H100",[3,10,12]),self.sample("G4",[60,5,6]),self.sample("T4",[4,14,16])]
        self.assertEqual(self.choose(data),"G4")
        self.assertEqual(self.choose(data,exclude_gpu=["G4"]),"H100")
        self.assertEqual(self.choose(data,minutes=14),"T4")
        with self.assertRaises(ValueError):
            self.choose(data,minutes=14,min_memory_mib=16000)

    def test_reject_invalid_reports(self):
        for sample in (self.sample("G4",[1,2,3],gpu="Tesla T4"),self.sample("T4",[1,0,1]),
                       self.sample("L4",[1,float('nan'),2]),self.sample("T4",[1,2,3],age=8*86400),
                       self.sample("T4",[1,2,3],corrupt=True)):
            with self.assertRaises(ValueError):
                self.choose([sample])

    def test_no_cross_scene_or_unmeasured_selection(self):
        with self.assertRaises(ValueError):
            self.choose([])
        with self.assertRaises(ValueError):
            self.choose([self.sample("T4",[2,3,4]),self.sample("L4",[2,3,4],size=[3840,2160])])
        with self.assertRaises(ValueError):
            self.choose([self.sample("G4",[1,2,3])],batch_cap_cu="6")

    def test_latest_sample_per_gpu(self):
        self.assertEqual(self.choose([self.sample("T4",[3,4,6]),self.sample("L4",[1,9,10]),
            self.sample("L4",[1,1,1],age=120)]),"T4")

    def test_owner_cli_passes_callable_dispatch(self):
        from unittest.mock import patch
        args = argparse.Namespace(action="workspace-benchmark")
        with patch.object(sched, "benchmark", return_value={}) as probe:
            workspace_cli.route(args)
            probe.assert_called_once_with(args, workspace_cli.route)
