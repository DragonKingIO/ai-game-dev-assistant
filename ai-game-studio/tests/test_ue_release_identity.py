"""Offline release-identity regressions; fixtures are not runtime receipts."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import ue_evidence as v

# This fixture represents a future, externally approved release. It is not the
# hash of this test, the currently running program, or either worker result.
PIN = v.sha(b"independent distribution lock fixture")
OTHER = v.sha(b"unapproved different distribution")


def _stdlib_frame(w=1920,h=1080,mark=(7,1),rgb=(250,0,0)):
    """8-bit RGB 1920x1080 test PNG built with the standard library only."""
    import struct as _s, zlib as _z
    raw=bytearray()
    for y in range(h):
        row=bytearray(w*3)
        if y==mark[1]:row[mark[0]*3:mark[0]*3+3]=bytes(rgb)
        raw.append(0);raw+=row
    def chunk(k,d):return _s.pack(">I",len(d))+k+d+_s.pack(">I",_z.crc32(k+d)&0xffffffff)
    return b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",_s.pack(">IIBBBBB",w,h,8,2,0,0,0))+chunk(b"IDAT",_z.compress(bytes(raw)))+chunk(b"IEND",b"")

class Identity(unittest.TestCase):
    def test_python_api_rejects_malformed_explicit_pin_before_evidence_io(self):
        for bad in (None, "", False, 17, "f"*63, "z"*64, PIN.upper(), PIN+"\n"):
            with self.subTest(pin=bad),self.assertRaisesRegex(ValueError,"trusted external"):
                v.recovery("no receipt","none","none",6,bad)

    def test_legacy_api_remains_strictly_rc2(self):
        self.assertEqual(v.BUILD,v.LEGACY_RC2_BUILD)
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"ledger.json"
            p.write_text(json.dumps({"runs":[{"candidate_sha256":PIN},{"candidate_sha256":PIN}]}))
            with self.assertRaisesRegex(ValueError,"wrong source hashes"):
                v.recovery(p,"none","none",6)

    def test_cli_must_not_derive_identity_from_ledger_or_default(self):
        args=["ue_evidence.py","recovery","ledger","cold","fresh","10"]
        with mock.patch.object(sys,"argv",args),contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit) as ex:
            v.main()
        self.assertEqual(ex.exception.code,2)

    def test_matching_untrusted_receipts_cannot_override_external_pin(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"ledger.json"
            p.write_text(json.dumps({"candidate_sha256":OTHER,"runs":[{"candidate_sha256":OTHER},{"candidate_sha256":OTHER}]}))
            with self.assertRaisesRegex(ValueError,"wrong source hashes"):
                v.recovery(p,"none","none",6,PIN)

    def test_external_pin_cli_and_both_independent_allocations(self):
        with tempfile.TemporaryDirectory() as tmp:
            td=Path(tmp); p=td/"ledger.json"; zs=[]; runs=[]
            frame=io.BytesIO(_stdlib_frame())
            for n in (1,2):
                zp=td/f"render-{n}.zip";zs.append(zp)
                l=f"LogVulkanRHI: Creating Vulkan Device {n}\nLogVulkanRHI: Display: - DeviceName: NVIDIA L4\nLogInit: Display: Engine is initialized"
                data={"logs/render.log":l.encode(),"frame.png":frame.getvalue()}; snap="a"*64
                report={"action":"render","ok":True,"engine_version":"5.8.4","snapshot":snap,
                        "artifacts":{k:{"sha256":v.sha(b),"bytes":len(b)} for k,b in data.items()}}
                with zipfile.ZipFile(zp,"w") as z:
                    z.writestr("report.json",json.dumps(report))
                    for k,b in data.items():z.writestr(k,b)
                runs.append(dict(candidate_sha256=PIN,project_archive_sha256=v.PROJECT,engine_archive_sha256=v.ENGINE,
                                 result_zip_sha256=v.sha(zp.read_bytes()),project_snapshot=snap,new_allocation=True,
                                 lease_released=True,active_after=0,rate_after=0,attempt_id=f"fixture-attempt-{n}",allocation_id=f"fixture-vm-{n}",
                                 allocated_at=f"2026-01-01T0{n}:00:00Z",first_frame_at=f"2026-01-01T0{n}:00:05Z",released_at=f"2026-01-01T0{n}:00:08Z"))
            p.write_text(json.dumps({"runs":runs}))
            argv=["ue_evidence.py","recovery",str(p),*map(str,zs),"6","--candidate-sha256",PIN]
            output=io.StringIO()
            with mock.patch.object(sys,"argv",argv),contextlib.redirect_stdout(output):
                self.assertIsNone(v.main())
            result=json.loads(output.getvalue())
            self.assertEqual(result["details"]["candidate_sha256"],PIN)
            self.assertEqual(result["details"]["new_allocation_to_first_frame_s"],5)
            self.assertFalse(result["deployment_certified"])
            runs[1]["candidate_sha256"]=OTHER;p.write_text(json.dumps({"runs":runs}))
            with self.assertRaisesRegex(ValueError,"wrong source hashes"):v.recovery(p,*zs,6,PIN)

if __name__=="__main__": unittest.main()
