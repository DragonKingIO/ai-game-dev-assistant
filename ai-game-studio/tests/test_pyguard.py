import os, stat, subprocess, sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import _pyguard

def fake(d, name, major, minor):
    p = Path(d) / name
    p.write_text("#!/bin/sh\necho %d %d\n" % (major, minor))
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return str(p)

class Guard(unittest.TestCase):
    def test_old_interpreters_parse_guard(self):
        compile((ROOT / "scripts/_pyguard.py").read_text(), "_pyguard.py", "exec", flags=0, dont_inherit=True)
    def test_select_skips_too_old_and_picks_first_compatible(self):
        with tempfile.TemporaryDirectory() as d:
            old, new = fake(d, "old", 3, 9), fake(d, "new", 3, 13)
            orig = _pyguard.candidates
            _pyguard.candidates = lambda: [old, new]
            try:
                self.assertEqual(_pyguard.select(), (new, (3, 13)))
                _pyguard.candidates = lambda: [old]
                self.assertEqual(_pyguard.select(), (None, None))
            finally:
                _pyguard.candidates = orig
    def test_override_listed_first(self):
        with tempfile.TemporaryDirectory() as d:
            new = fake(d, "py", 3, 12)
            os.environ["STUDIO_PYTHON"] = new
            try:
                self.assertEqual(_pyguard.candidates()[0], new)
            finally:
                del os.environ["STUDIO_PYTHON"]
    def test_every_documented_entry_has_guard(self):
        for rel in ("scripts/studio.py", "install.py", "scripts/mcp_server.py", "scripts/campaign.py", "scripts/ue_evidence.py"):
            self.assertIn("ai-game-studio interpreter selection", (ROOT / rel).read_text(), rel)
    @unittest.skipUnless(Path("/usr/bin/python3").is_file(), "no system python3")
    def test_system_python_reexecs_to_compatible(self):
        old = subprocess.run(["/usr/bin/python3", "-c", "import sys;print(sys.version_info[:2]<(3,12))"], capture_output=True, text=True).stdout.strip()
        if old != "True":
            self.skipTest("system python3 is already compatible")
        env = dict(os.environ, STUDIO_PYTHON=sys.executable)
        r = subprocess.run(["/usr/bin/python3", "-B", str(ROOT / "scripts/studio.py"), "doctor"], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("\"python\": \"3.1", r.stdout)

if __name__ == "__main__":
    unittest.main()
