import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import copy,hashlib,tempfile,unittest
from pathlib import Path
from migration_plan import evaluate,restore_check,Invalid
H=hashlib.sha256(b'asset').hexdigest()
def view():
    return dict(actor='b',source=dict(id='f1',owner='a',type='binary',active=True,can_copy=True,can_download=True,size=5,sha256=H),
                destination=dict(id='d2',owner='b',type='private_folder',restricted=True,active=True,can_add=True),
                scan_complete=True,matching=[])
def one(v):
    v['matching']=[dict(id='f2',parent='d2',owner='b',type='binary',active=True,can_download=True,size=5,sha256=H)]
    return v
class Cases(unittest.TestCase):
    def test_new(self): self.assertEqual(evaluate(view())['decision'],'copy_once_then_reinspect')
    def test_reuse(self): self.assertEqual(evaluate(one(view()))['target_id'],'f2')
    def test_guards(self):
        for path,k,val,error in [('source','owner','b','same_owner'),('destination','can_add',None,'permission'),
            ('source','can_copy',False,'permission'),('destination','restricted',False,'private'),
            ('destination','type','shortcut','private'),('source','sha256','abc','digest')]:
            with self.subTest(k=k,val=val):
                x=view(); x[path][k]=val
                with self.assertRaisesRegex(Invalid,error): evaluate(x)
    def test_actor(self):
        x=view(); x['actor']='a'
        with self.assertRaisesRegex(Invalid,'actor'): evaluate(x)
    def test_scan(self):
        x=view(); x['scan_complete']=False
        with self.assertRaisesRegex(Invalid,'incomplete'): evaluate(x)
    def test_duplicates(self):
        x=one(view()); x['matching']*=2
        with self.assertRaisesRegex(Invalid,'ambiguous'): evaluate(x)
    def test_bad_existing(self):
        for k,val in [('id','f1'),('parent','wrong'),('owner','a'),('type','shortcut'),('sha256','0'*64),('size',6)]:
            with self.subTest(key=k):
                x=one(view());x['matching'][0][k]=val
                with self.assertRaises(Invalid): evaluate(x)
    def test_restore(self):
        plan=evaluate(one(view()))
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/'copy';p.write_bytes(b'asset')
            evidence=dict(origin_id='f2',fresh_provider_fetch=True)
            self.assertIn('local_bytes_verified',restore_check(plan,evidence,p))
            for bad in [dict(evidence,origin_id='f1'),dict(evidence,fresh_provider_fetch=False)]:
                with self.assertRaises(Invalid): restore_check(plan,bad,p)
            p.write_bytes(b'other')
            with self.assertRaisesRegex(Invalid,'mismatch'): restore_check(plan,evidence,p)
if __name__=='__main__':unittest.main()
