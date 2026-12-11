import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import hashlib, io, os, tarfile, tempfile, unittest
from pathlib import Path
from unittest.mock import patch
import restore_blender_parts as b

class RestoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.base=Path(self.tmp.name)
        self.parts=self.base/'parts';self.parts.mkdir();self.values=[b'a',b'bb',b'ccc',b'dddd'];self.archive=self.base/'result.tar.xz'
        self.real=[]
        for i,v in enumerate(self.values):
            s='part%02d'%i;p=self.parts/('blender-4.3.2-Linux.'+s);p.write_bytes(v);self.real.append(p)
        pins=tuple(('part%02d'%i,len(v),hashlib.sha256(v).hexdigest()) for i,v in enumerate(self.values));raw=b''.join(self.values)
        self.patch=patch.multiple(b,PINS=pins,TOTAL=len(raw),DIGEST=hashlib.sha256(raw).hexdigest());self.patch.start();self.addCleanup(self.patch.stop)
    def test_join_exact_bytes(self):
        b.merge(self.parts,self.archive);self.assertEqual(self.archive.read_bytes(),b''.join(self.values))
    def test_bad_checksum_leaves_no_output(self):
        self.real[2].write_bytes(b'xxx')
        with self.assertRaises(ValueError):b.merge(self.parts,self.archive)
        self.assertFalse(self.archive.exists());self.assertEqual(list(self.base.glob('.merging-*')),[])
    def test_wrong_size(self):
        self.real[0].write_bytes(b'')
        with self.assertRaises(ValueError):b.merge(self.parts,self.archive)
        self.assertFalse(self.archive.exists())
    def test_missing_part(self):
        self.real[3].unlink()
        with self.assertRaises(FileNotFoundError):b.merge(self.parts,self.archive)
        self.assertFalse(self.archive.exists())
    def test_does_not_follow_symlink(self):
        dest=self.base/'same';self.real[0].rename(dest);self.real[0].symlink_to(dest)
        with self.assertRaises(OSError):b.merge(self.parts,self.archive)
        self.assertFalse(self.archive.exists())
    def test_never_replaces_output(self):
        self.archive.write_bytes(b'stay')
        with self.assertRaises(ValueError):b.merge(self.parts,self.archive)
        self.assertEqual(self.archive.read_bytes(),b'stay')
    def test_rejects_escape_before_extraction(self):
        with tarfile.open(self.archive,'w:xz') as tf:
            m=tarfile.TarInfo(b.STEM+'/escape');m.type=tarfile.SYMTYPE;m.linkname='../../outside';tf.addfile(m)
        dest=self.base/'unpacked'
        with self.assertRaises(ValueError):b.scan_and_extract(self.archive,dest)
        self.assertFalse(dest.exists())
    def test_rejects_duplicates_before_extraction(self):
        with tarfile.open(self.archive,'w:xz') as tf:
            for i in range(2):
                m=tarfile.TarInfo(b.STEM+'/a');m.size=1;tf.addfile(m,io.BytesIO(b'x'))
        dest=self.base/'unpacked'
        with self.assertRaises(ValueError):b.scan_and_extract(self.archive,dest)
        self.assertFalse(dest.exists())
    def test_extract_positive(self):
        raw=bytearray(64);raw[:6]=b'\x7fELF\x02\x01';raw[18:20]=(62).to_bytes(2,'little')
        with tarfile.open(self.archive,'w:xz') as tf:
            m=tarfile.TarInfo(b.STEM+'/blender');m.size=len(raw);m.mode=0o755;tf.addfile(m,io.BytesIO(raw))
        dest=self.base/'unpacked'
        if not hasattr(tarfile,'data_filter'):
            with self.assertRaisesRegex(RuntimeError,'extraction filters are required'):b.scan_and_extract(self.archive,dest)
            self.assertFalse(dest.exists());return
        receipt=b.scan_and_extract(self.archive,dest)
        self.assertTrue(receipt['safe_extraction_completed']);self.assertFalse(receipt['blender_executed'])

if __name__=='__main__': unittest.main()
