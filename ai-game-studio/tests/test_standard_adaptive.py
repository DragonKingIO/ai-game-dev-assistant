"""No network, provider, GPU or account. Enter through the shipped studio.py + campaign parsers."""
import contextlib,fcntl,hashlib,io,json,os,shutil,subprocess,sys,tempfile,time,unittest
from pathlib import Path
from unittest import mock

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'scripts'))
import campaign,compute,studio,workspace_cli as wc,workspace_stage as ws,workspace_blender as wb
R='a'*32;OTHER='b'*32;SUBJECT='c'*64
ORIGINAL_STOP=wc.stop_reconcile
def h(b):return hashlib.sha256(b).hexdigest()
class Switch(Exception):pass
class EntryError(Exception):pass
class Provider:
    def __init__(self,case):self.c=case;self.job=case.job
    def locate(self,r):return self.c.listed
    def left(self):return self.c.remaining
    def call(self,op,*args,code=None):
        c=self.c
        if op=='sessions':return 'fixture'
        if not args[:2]==('-s','studio-'+R):raise AssertionError('cross-session access')
        if op=='upload':
            src,dest=map(Path,args[-2:]);assert dest.parent==c.cloud;c.puts.append(dest.name)
            action=c.failures.pop(0) if c.failures else None
            if action not in ('missing','partial'):shutil.copyfile(src,dest)
            if action=='partial':dest.write_bytes(b'x')
            if action=='interrupt':raise KeyboardInterrupt
            if action=='changed':c.row['id']=OTHER;raise compute.TransientTransport('upload timed out')
            if action in ('missing','partial','lost'):raise compute.TransientTransport('upload timed out')
            return 'ok'
        if op=='download':
            src,dest=map(Path,args[-2:]);assert src.parent==c.cloud;shutil.copyfile(src,dest);return ''
        if op=='exec':
            if 'def remote_commit(' in code:
                if c.corrupt_once:
                    p=next(c.cloud.glob('ags-wire-*'));p.write_bytes(b'X'*p.stat().st_size);c.corrupt_once=False
            out=io.StringIO()
            # Substitute ONLY the unavailable GPU process, never transfer or integrity logic.
            with contextlib.redirect_stdout(out),mock.patch.object(subprocess,'Popen',side_effect=c.gpu):
                exec(code,{'__name__':'fixture_vm'})
            if 'def remote_commit(' in code and c.commit_lost:
                c.commit_lost=False;raise compute.TransientTransport('commit ACK lost')
            return out.getvalue()
        raise AssertionError(op)
class Standard(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory();self.addCleanup(td.cleanup);self.b=Path(td.name).resolve()
        self.campaign=self.b/'campaign';self.campaign.mkdir(mode=0o700);self.runtime=self.b/'runtime';self.runtime.mkdir(mode=0o700)
        self.cloud=self.b/'remote';self.cloud.mkdir(mode=0o700)
        self.row={'id':R,'recipe':'workspace','state':'reserved','compute_subject':SUBJECT}
        self.job=dict(workspace=True,campaign_attempt_id=R,name='studio-'+R,hardware='T4',phase='workspace',endpoint='fixture-only',subject_route_digest='f'*64,workspace_deadline=time.time()+2600)
        for dest,content in [(self.runtime/'job.json',self.job),(self.runtime/'operation.lock',{}),(self.campaign/'campaign.json',{})]:
            dest.write_text(json.dumps(content));dest.chmod(0o600)
        self.lock=(self.runtime/'operation.lock').open('rb');fcntl.flock(self.lock,fcntl.LOCK_EX|fcntl.LOCK_NB);self.addCleanup(self.lock.close)
        self.listed=True;self.remaining=2500;self.failures=[];self.puts=[];self.boots=0;self.stops=[];self.corrupt_once=False;self.commit_lost=False
        self.pin_input=self.b/'archive';self.pin_input.write_bytes(bytes(range(251))*15800)
        self.scene=self.b/'any.blend';self.scene.write_bytes(b'BLENDER synthetic fixture, not a production scene')
        self.out=self.b/'result.png'
        self.stack=contextlib.ExitStack();self.addCleanup(self.stack.close)
        for obj,n,fun in [
            (wc,'private_ledger',lambda s:{'multi_meter':{},'attempts':[self.row]}),
            (wc.multi_meter,'compute_dir',lambda *args:self.runtime),
            (compute,'subject_route',lambda *a:self.campaign/'subject-routes'/('studio-'+R)),
            (compute,'remote',lambda j:str(self.cloud)),(compute,'Executor',lambda _:Provider(self)),
            (wb,'ARCHIVE_SHA',h(self.pin_input.read_bytes())),(wb,'ARCHIVE_BYTES',self.pin_input.stat().st_size),
            (wc,'stop_reconcile',self.stop),
        ]:self.stack.enter_context(mock.patch.object(obj,n,fun))
    def stop(self,state,rid):
        self.stops.append(rid);self.assertEqual(rid,R);return dict(workspace_id=rid,state='released',active=0,rate=0)
    def gpu(self,argv,**kw):
        self.boots+=1;self.assertEqual(self.boots,1);d=kw['cwd'];k=argv[3];sc,rm=argv[4:6];ar,se,mod=argv[6:9]
        self.assertEqual((d/ar).read_bytes(),self.pin_input.read_bytes());self.assertEqual(h((d/se).read_bytes()),sc);self.assertEqual(h((d/mod).read_bytes()),rm)
        self.assertEqual(h(Path(argv[2]).read_bytes()),ws.pin_file(ROOT/'modules/workspace_blender.py')[1])
        png=b'\x89PNG\r\n\x1a\nfixture-only-no-render';(d/(k+'.png')).write_bytes(png)
        (d/(k+'.json')).write_text(json.dumps(dict(ok=True,key=k,archive_sha256=wb.ARCHIVE_SHA,scene_sha256=sc,native_drive_verified=False,telemetry={'cycles':dict(engine='CYCLES',device='GPU',backend='CUDA',devices=['fixture Tesla T4']),'frame_sha256':h(png)})))
    def invoke(self,action,*args):
        outer=['studio.py','campaign','--state',str(self.campaign),action,*map(str,args)]
        data=io.StringIO()
        def transition(exe,argv):
            self.assertEqual(Path(argv[2]).name,'campaign.py')
            with mock.patch.object(sys,'argv',argv[2:]):campaign.main()
            raise Switch
        error=io.StringIO()
        with mock.patch.object(sys,'argv',outer),mock.patch.object(os,'execv',transition),contextlib.redirect_stdout(data),contextlib.redirect_stderr(error):
            try:
                rc=studio.main()
            except Switch:pass
            else:raise EntryError(f'entry returned {rc}: '+error.getvalue())
        return json.loads(data.getvalue())
    def generic(self,rid=R,pin=None,dest='asset.bin'):
        return self.invoke('workspace-stage','--id',rid,'--input',self.pin_input,'--sha256',pin or h(self.pin_input.read_bytes()),'--artifact',dest)
    def blender(self,*other):
        return self.invoke('workspace-blender','--id',R,'--archive',self.pin_input,'--scene',self.scene,'--scene-sha256',h(self.scene.read_bytes()),'--output',self.out,*other)
    def test_01_standard_stage_real_bytes_and_sha(self):
        r=self.generic();self.assertTrue(r['cloud_bytes_verified']);self.assertFalse(r['allocated']);self.assertEqual((self.cloud/'asset.bin').read_bytes(),self.pin_input.read_bytes());self.assertGreater(r['verified_parts'],1)
    def test_02_lost_ack_complete_probe_no_reput(self):
        self.failures=['lost'];self.generic();base=len(self.puts);self.assertEqual(len(set(self.puts)),base);self.assertTrue(self.generic()['reused']);self.assertEqual(base,len(self.puts))
    def test_03_partial_dirty_part_not_assembled(self):
        self.failures=['partial'];r=self.generic();self.assertEqual(r['transient_recoveries'],1);self.assertEqual((self.cloud/'asset.bin').read_bytes(),self.pin_input.read_bytes())
    def test_04_keyboard_resume_does_not_retransmit_pending(self):
        self.failures=['interrupt']
        with self.assertRaises(KeyboardInterrupt):self.generic()
        before=self.puts[0];self.generic();self.assertEqual(self.puts.count(before),1);self.assertEqual(self.stops,[])
    def test_05_lost_commit_resume_adopts_whole_verified_artifact(self):
        self.commit_lost=True
        with self.assertRaises(compute.TransientTransport):self.generic()
        n=len(self.puts);self.assertTrue(self.generic()['reused']);self.assertEqual(n,len(self.puts))
    def test_06_unbounded_retry_is_forbidden(self):
        self.failures=['missing']*20
        with self.assertRaises(EntryError):self.generic()
        self.assertLessEqual(len(self.puts),4);self.assertFalse((self.cloud/'asset.bin').exists())
    def test_07_wrong_source_or_workspace_conflict(self):
        with self.assertRaises(EntryError):self.generic(pin='0'*64)
        (self.cloud/'asset.bin').write_bytes(b'preserve')
        with self.assertRaises(EntryError):self.generic()
        self.assertEqual(self.puts,[]);self.assertEqual((self.cloud/'asset.bin').read_bytes(),b'preserve')
    def test_08_wrong_id_and_no_supervisor_denied(self):
        with self.assertRaises(EntryError):self.generic(rid=OTHER)
        fcntl.flock(self.lock,fcntl.LOCK_UN)
        with self.assertRaises(EntryError):self.generic()
        self.assertEqual(self.puts,[])
    def test_09_changed_owner_stops(self):
        self.failures=['changed']
        with self.assertRaises(EntryError):self.generic()
        self.assertEqual(len(self.puts),1)
    def test_10_tampered_part_prevents_publication(self):
        self.corrupt_once=True
        with self.assertRaises(EntryError):self.generic()
        self.assertFalse((self.cloud/'asset.bin').exists())
    def test_11_deadline_stops_without_allocation_or_write(self):
        self.remaining=300
        with self.assertRaises(EntryError):self.generic()
        self.assertFalse(self.puts)
    def test_12_end_to_end_fixture_stages_worker_and_publishes_receipt(self):
        v=self.blender('--release-on-finish');self.assertTrue(v['ok']);self.assertEqual(v['release']['state'],'released');self.assertEqual(self.stops,[R]);self.assertEqual(v['telemetry']['frame_sha256'],h(self.out.read_bytes()))
    def test_13_repeated_blender_retrieves_without_second_launch(self):
        self.blender();m=len(self.puts);self.out.unlink();self.blender();self.assertEqual((self.boots,len(self.puts)),(1,m));self.assertEqual(self.stops,[])
    def test_14_terminal_error_and_ctrl_c_release_exact_id_when_requested(self):
        self.failures=['interrupt']
        with self.assertRaises(KeyboardInterrupt):self.blender('--release-on-finish')
        self.assertEqual(self.stops,[R]);self.assertEqual(self.boots,0)
    def test_15_cannot_traverse_name(self):
        with self.assertRaises(EntryError):self.generic(dest='../sensitive')
        self.assertFalse(self.puts)
    def test_16_reserved_namespace(self):
        with self.assertRaisesRegex(EntryError,'artifact filename'):self.generic(dest='ags-job-'+'9'*32+'.json')
        self.assertFalse(self.puts)
    def test_17_checkpoint_cannot_redirect_remote_probe(self):
        self.failures=['interrupt']
        with self.assertRaises(KeyboardInterrupt):self.generic()
        p=next(self.runtime.glob('stage-v2-*.json'));d=json.loads(p.read_text());d['pending']['name']='../../unrelated';p.write_text(json.dumps(d))
        with self.assertRaisesRegex(EntryError,'unsafe transfer checkpoint'):self.generic()
        self.assertEqual(len(self.puts),1)
    def test_18_actual_release_route_and_ledger_reconciliation(self):
        def stop_only(cmd,**kw):
            self.assertIn('release',cmd);self.assertEqual(cmd[-2:],['--workspace-id',R]);self.stops.append(R)
            self.row.update(state='released',after={'active':0,'rate':0.0,'balance':'fixture'})
            return subprocess.CompletedProcess(cmd,0,stdout='{"ok":true}',stderr='')
        meter=mock.Mock(origin=SUBJECT,account=SUBJECT,usage=lambda _:dict(
            verified_subject_key=SUBJECT,balance='100',active=0,rate=0.0,epoch=time.time()))
        with mock.patch.object(wc,'stop_reconcile',ORIGINAL_STOP),mock.patch.object(subprocess,'run',side_effect=stop_only), \
                mock.patch.object(wc,'private_ledger',side_effect=lambda s:dict(
                    multi_meter=dict(version=1,origin=SUBJECT,legacy_count=0,
                                     accounts={SUBJECT:dict(last_balance='100',max_observed_debit='0')}),
                    attempts=[self.row])),mock.patch('campaign_binding.build',return_value=meter):
            v=self.blender('--release-on-finish')
        self.assertEqual(v['release']['workspace_id'],R);self.assertEqual(self.stops,[R]);self.assertEqual(self.row['state'],'released')
    def test_19_publication_never_overwrites_unrelated_local_png(self):
        self.out.write_bytes(b'preserve unrelated file')
        with self.assertRaisesRegex(EntryError,'refusing to overwrite'):self.blender()
        self.assertEqual(self.out.read_bytes(),b'preserve unrelated file');self.assertEqual(self.boots,0);self.assertFalse(self.puts)
    def test_20_real_subprocess_help_network_independent(self):
        for op,opt in [('workspace-stage','--artifact'),('workspace-blender','--release-on-finish')]:
            r=subprocess.run([sys.executable,'-B',str(ROOT/'scripts/studio.py'),'campaign','--state','/nonexistent-ags-test',op,'--help'],capture_output=True,text=True)
            self.assertEqual(r.returncode,0);self.assertIn(opt,r.stdout)
if __name__=='__main__':unittest.main(verbosity=2)
