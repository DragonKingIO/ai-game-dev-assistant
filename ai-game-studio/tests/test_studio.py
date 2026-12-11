import io
import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile

from make_fixture import triangle
ROOT=Path(__file__).resolve().parents[1]


class LocalAssets(unittest.TestCase):
    def cli(self,*args,success=True):
        p=subprocess.run([sys.executable,ROOT/"scripts/studio.py",*args],
                         capture_output=True,text=True,timeout=10)
        self.assertEqual(p.returncode==0,success,p.stderr)
        if success:
            return json.loads(p.stdout)

    def test_restore_and_refuse_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            src=p/"input.glb"
            src.write_bytes(triangle())
            archive=p/"backup.zip"
            rec=self.cli("backup-file",src,archive)
            self.assertEqual(rec["asset"]["triangles"],1)
            restored=p/"restored.glb"
            self.cli("restore-file",archive,restored)
            self.assertEqual(restored.read_bytes(),src.read_bytes())
            self.cli("restore-file",archive,restored,success=False)
            with zipfile.ZipFile(archive,"w") as z:
                z.writestr("asset.glb",src.read_bytes())
                z.writestr("manifest.json",'{}')
            self.cli("restore-file",archive,p/"invalid",success=False)
            self.assertFalse((p/"invalid").exists())

    def test_malformed_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            src=Path(tmp)/"bad.glb"
            src.write_bytes(triangle()[:-1])
            self.cli("analyze-file",src,success=False)

    def test_offline_catalog_routes(self):
        items=self.cli("capabilities")
        self.assertEqual(len({e["id"] for e in items}),len(items))
        for item in items:
            if item.get("script"):
                self.assertTrue((ROOT/item["script"]).is_file())
        self.assertEqual(self.cli("plan","asset-check")["selection"]["id"],"asset-check")
        self.assertFalse(self.cli("plan","untagged")["allocated"])


if __name__=="__main__":
    unittest.main()
