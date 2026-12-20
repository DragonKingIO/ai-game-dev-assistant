import json
from pathlib import Path
import subprocess
import sys
import unittest


class ReviewPlan(unittest.TestCase):
    def run_plan(self, *args, bad=False):
        result = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve().parents[1] /
            "scripts/review_plan.py"), *args], capture_output=True, text=True)
        if bad:
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, "")
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_rainline(self):
        plan = self.run_plan("--frames", "1440", "--fps", "24", "--cuts",
                             "6", "7.7", "11.75", "20.25", "25.75", "32.25", "39.5", "46", "55",
                             "--motion", "20.25", "22.25", "--motion", "56", "59")
        frames = sum(plan["stills_by_shot"], [])
        self.assertEqual(len(set(frames)), 30)
        self.assertEqual(plan["cut_pairs"][1], [184, 185])
        self.assertEqual(len(plan["cut_pairs"]), 9)
        self.assertTrue(all(a in frames and b in frames and b == a+1 for a,b in plan["cut_pairs"]))
        self.assertEqual(plan["clips_start_end_exclusive"], [[486,534],[1344,1416]])
        self.assertFalse(plan["reviewed"])

    def test_fractional_fps_short_shots_and_no_cut(self):
        p = self.run_plan("--frames","26","--fps","24000/1001","--cuts","1","1.03")
        self.assertEqual(p["stills_by_shot"], [[0,11,23],[24],[25]])
        self.assertEqual(self.run_plan("--frames","2","--fps","30")["stills_by_shot"],[[0,1]])

    def test_out_of_bounds_or_duplicate(self):
        for args in (["--fps","1/0"],["--cuts","0"],["--cuts","0.2","0.201","0.21"],
                     ["--cuts","0.5","0.2"],["--cuts","1"],["--motion","0.1","1.2"],
                     ["--motion","0.2","0.22"]):
            self.run_plan("--frames","24","--fps","24",*args,bad=True)
