from pathlib import Path
import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
import json
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from runtime_profile import validate


class RuntimeProfile(unittest.TestCase):
    def test_restore_and_run_module(self):
        with tempfile.TemporaryDirectory() as name:
            root=Path(name);drive=root/'private';drive.mkdir()
            archive=drive/'runtime.zip'
            with zipfile.ZipFile(archive,'w') as z:
                z.writestr('python/helper.py','def result(): return 42')
            profile={'archive':archive.name,'sha256':hashlib.sha256(archive.read_bytes()).hexdigest(),
                     'env':{'PYTHONPATH':'python'}}
            task='from pathlib import Path\nfrom helper import result\nPath("answer").write_text(str(result()))'
            source=(ROOT/'scripts/runtime_profile.py').read_text()
            subprocess.run([sys.executable,'-c',source+'\nexecute('+repr(profile)+','+repr(task)+','+repr(str(drive))+')'],cwd=root,check=True)
            self.assertEqual((root/'answer').read_text(),'42')

    def test_invalid_settings(self):
        with self.assertRaises(ValueError):
            validate({'archive':'../private.zip','sha256':'a'*64})
