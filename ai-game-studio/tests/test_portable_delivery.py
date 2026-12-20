"""RC3 offline client-adapter and public CLI acceptance. Starts no proprietary clients."""
import hashlib, json, os, subprocess, sys, tempfile, unittest, wave, zipfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
PROJECT = {"antigravity":".agents/skills","codex":".agents/skills","claude":".claude/skills","gemini":".gemini/skills","cursor":".cursor/skills","opencode":".opencode/skills","copilot":".github/skills"}
HOME = {**PROJECT,"antigravity":".gemini/config/skills","opencode":".config/opencode/skills","copilot":".copilot/skills"}
class Delivery(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup);self.base=Path(folder.name)
        self.home=self.base/"home"; self.home.mkdir()
        self.env={"HOME":str(self.home),"PATH":"/usr/bin:/bin","LANG":"C","PYTHONNOUSERSITE":"1","PYTHONDONTWRITEBYTECODE":"1","TMPDIR":str(self.base)}
    def proc(self,file,*args,rc=0,inp=None):
        run=subprocess.run([sys.executable,"-B",str(file),*map(str,args)],env=self.env,cwd=self.base,
                           input=inp,text=True,capture_output=True,timeout=25)
        self.assertEqual(run.returncode,rc,run.stderr[-1200:]);return run.stdout
    def cli(self,*args):return json.loads(self.proc(ROOT/'scripts/studio.py',*args))
    def test_manifest_and_evidence(self):
        c=self.cli("portable","describe");self.assertFalse(c["model_provider_required"])
        self.assertEqual(c["version"],(ROOT/"VERSION").read_text().strip());self.assertFalse(c['optional_mcp']['auto_register'])
        self.assertEqual({tool["name"] for tool in c["offline_tools"]},
                         {"drive-plan","blender-source","blender-join","ue-validate","ue-payload","review-plan"})
        review=self.cli("portable","review-plan","--frames","48","--fps","24","--cuts","1")
        self.assertEqual(review["cut_pairs"],[[23,24]])
        self.assertFalse(review["reviewed"])
        evidence = self.cli("portable", "evidence")
        self.assertEqual(c["version"], evidence["snapshot_version"])
        self.assertEqual(c["release_level"], evidence["published_release_level"])
        ue = evidence["summary"]["ue_editor_full_chain"]
        self.assertEqual(ue["status"], "partially_verified_on_rc6_l4")
        self.assertIn("new L4 build cache recovery", ue["pending"])
        t4_editor = evidence["summary"]["ue_editor_t4_validation"]
        self.assertEqual(t4_editor["status"], "blueprint_and_both_vulkan_frames_passed")
        self.assertEqual(t4_editor["development_cache_status"], "saved_to_drive_and_readback_verified")
        standalone = evidence["summary"]["ue_linux_standalone"]
        self.assertEqual(standalone["status"], "passed_on_rc6_t4")
        self.assertEqual(standalone["archive_bytes"], ue["linux_package_bytes"])
    def test_generic_ai_cli_and_game_audio(self):
        p=self.cli("plan","asset-check");self.assertFalse(p["allocated"]);self.assertEqual(p["selection"]["id"],"asset-check")
        out=self.base/"pickup.wav";self.cli("game-audio","--preset","pickup","--output",out)
        with wave.open(str(out)) as a:self.assertGreater(a.getnframes(),0)
    def layouts(self,which,layouts):
        project=self.base/("isolated-"+which);project.mkdir()
        for client,rel in layouts.items():
            with self.subTest(scope=which,client=client):
                self.proc(ROOT/'install.py','install','--client',client,'--'+which,project)
                l=project/rel/'ai-game-studio'
                self.assertTrue(l.is_symlink());self.assertEqual((l/'SKILL.md').resolve(),ROOT/'SKILL.md')
                self.assertEqual(json.loads(self.proc(l/'scripts/studio.py','portable','describe'))['name'],'ai-game-studio')
                self.proc(ROOT/'install.py','uninstall','--client',client,'--'+which,project)
                self.assertFalse(os.path.lexists(l))
    def test_seven_project_adapters(self):self.layouts('project',PROJECT)
    def test_seven_home_adapters(self):self.layouts('home',HOME)
    def test_optional_stdio_protocol(self):
        def rpc(id,method,params):
            r={"jsonrpc":"2.0","method":method,"params":params}
            if id is not None:r["id"]=id
            return json.dumps(r)+'\n'
        src=rpc(1,"initialize",{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"generic-client","version":"1"}})+rpc(None,"notifications/initialized",{})+rpc(2,"tools/list",{})
        rows=[json.loads(s) for s in self.proc(ROOT/'scripts/mcp_server.py',inp=src).splitlines()]
        self.assertEqual(rows[0]["result"]["serverInfo"]["version"],(ROOT/"VERSION").read_text().strip())
        self.assertIn("job_result",{i["name"] for i in rows[1]["result"]["tools"]})
    def test_describe_with_no_site_packages(self):
        r=subprocess.run([sys.executable,"-I","-S","-B",str(ROOT/'scripts/portable.py'),'describe'],cwd=self.base,env=self.env,capture_output=True,text=True,timeout=10)
        self.assertEqual(r.returncode,0,r.stderr);self.assertEqual(json.loads(r.stdout)['schema'],'ai-game-studio/portable/v1')
    def test_ue_payload_trusted_archive_and_worker(self):
        z=self.base/'worker.zip';trusted=ROOT/'unreal/job.py'
        with zipfile.ZipFile(z,"w") as arc:arc.write(trusted,"ai-game-studio/unreal/job.py")
        command=('portable','ue-payload','--bundle',z,'--bundle-sha256')
        tail=('a'*32,'cold','--project-archive','Projects/approved.zip')
        h=hashlib.sha256(z.read_bytes()).hexdigest();code=self.proc(ROOT/'scripts/studio.py',*command,h,*tail)
        compile(code,'<prepared-only>','exec');self.assertIn('/content/studio-',code)
        self.proc(ROOT/'scripts/studio.py',*command,'0'*64,*tail,rc=1)
        with zipfile.ZipFile(z,"w") as arc:arc.writestr("ai-game-studio/unreal/job.py",b'# different worker')
        self.proc(ROOT/'scripts/studio.py',*command,hashlib.sha256(z.read_bytes()).hexdigest(),*tail,rc=1)
    def test_missing_cache_and_invalid_vault_fail_closed(self):
        z=self.proc(ROOT/'scripts/studio.py','portable','blender-source','--parts-dir',self.base,rc=1);self.assertFalse(json.loads(z)['runtime_render_verified'])
        self.proc(ROOT/'scripts/studio.py','portable','blender-source','--drive-root',self.base,'--vault-relative','../elsewhere',rc=2)
