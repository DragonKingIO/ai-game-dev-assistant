import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
"""Unittest fixtures exercise validator behavior only; none are deployment receipts."""
import hashlib,io,json,struct,tempfile,unittest,zipfile
from pathlib import Path
try:
    from PIL import Image
except ImportError:
    Image = None
import zlib
def stdlib_png(w=1920,h=1080,marks=(),filters=(0,)):
    """Test fixture PNG built with the standard library only (8-bit RGB)."""
    rows=[bytearray(w*3) for _ in range(h)]
    for (x,y),rgb in marks:rows[y][x*3:x*3+3]=bytes(rgb)
    raw=bytearray();prev=bytearray(w*3)
    for y,row in enumerate(rows):
        ft=filters[y%len(filters)];raw.append(ft)
        if ft==0:raw+=row
        elif ft==2:raw+=bytes((row[i]-prev[i])&255 for i in range(len(row)))
        elif ft==1:raw+=bytes((row[i]-(row[i-3] if i>=3 else 0))&255 for i in range(len(row)))
        else:raise ValueError("fixture filter")
        prev=row
    def chunk(k,d):return struct.pack(">I",len(d))+k+d+struct.pack(">I",zlib.crc32(k+d)&0xffffffff)
    return b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",w,h,8,2,0,0,0))+chunk(b"IDAT",zlib.compress(bytes(raw)))+chunk(b"IEND",b"")
import ue_evidence as v
import os
H=Path(os.environ["STUDIO_HISTORICAL_UE_EVIDENCE"]) if os.environ.get("STUDIO_HISTORICAL_UE_EVIDENCE") else None
def makezip(path,action,data,other=None,tamper=False):
    meta={n:{"bytes":len(b),"sha256":v.sha(b)} for n,b in data.items()}
    if tamper:meta[next(iter(meta))]["sha256"]="0"*64
    r={"action":action,"ok":True,"engine_version":"5.8.4","artifacts":meta,**(other or {})}
    with zipfile.ZipFile(path,"w",compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("report.json",json.dumps(r))
        for n,b in data.items():z.writestr(n,b)
def synthetic_elf():
    h=bytearray(64); h[:7]=b"\x7fELF\x02\x01\x01";struct.pack_into("<HHI",h,16,3,62,1);struct.pack_into("<Q",h,32,64);struct.pack_into("<HHH",h,52,64,56,1)
    return bytes(h)+struct.pack("<IIQQQQQQ",1,5,0,0,0,121,121,4096)+b"\x00"
def compile_fixture(p,mismatch=False):
    rows={}; data={"Binaries/Linux/libUnrealEditor-Test.so":synthetic_elf()}
    for stage,lines,c,l,hit,up,which in (("cold","[1/3] Compile Car.cpp\n[2/3] Compile Other.cpp\n[3/3] Link libTest.so",2,1,True,False,"1"),("unchanged","Target is up to date",0,0,False,True,"1"),("edited","[1/2] Compile Car.cpp\n[2/2] Link libTest.so",1,1,True,False,"2")):
        rows[stage]={"compile_actions":c,"link_actions":l,"target_up_to_date":up,"compiled_changed_source":hit,"elapsed_s":2,"source_sha256":which*64}
        data["logs/"+stage+".log"]=(lines if not mismatch or stage!="edited" else "Target is up to date").encode()
    makezip(p,"compile",data,{"incremental":{"source":"Source/Car.cpp","stages":rows}})
class Gates(unittest.TestCase):
    def setUp(self):
        self.t=tempfile.TemporaryDirectory();self.addCleanup(self.t.cleanup);self.d=Path(self.t.name)
    def test_nvidia(self):
        self.assertEqual(v.device("LogVulkanRHI: Creating Vulkan Device ...\nLogVulkanRHI: Display: - DeviceName: NVIDIA L4"),"NVIDIA L4")
    def test_inventory_is_not_selected_gpu(self):
        with self.assertRaises(ValueError):v.device("NVIDIA L4 (nvidia-smi)\nGPU 0 Vulkan: NVIDIA L4")
    def test_soft(self):
        with self.assertRaises(ValueError):v.device("LogVulkanRHI: Creating Vulkan Device ...\nLogVulkanRHI: Display: - DeviceName: llvmpipe")
    def test_png(self):
        b=stdlib_png()
        with self.assertRaises(ValueError):v.png(b)
        with self.assertRaises(ValueError):v.png(b[:-9])
    def test_png_stdlib_decoder(self):
        good=stdlib_png(marks=[((5,1),(255,255,255))],filters=(0,1,2))
        self.assertEqual(v._png_extrema_stdlib(good),[(0,255),(0,255),(0,255)])
        with self.assertRaises(ValueError):v._png_extrema_stdlib(stdlib_png(w=64,h=64))
        bad=bytearray(good);bad[40]^=1
        with self.assertRaises(ValueError):v._png_extrema_stdlib(bytes(bad))
        self.assertEqual(v._png_extrema_stdlib(stdlib_png())[0],(0,0))
    @unittest.skipUnless(Image is not None,"optional Pillow cross-check")
    def test_png_pillow_agrees(self):
        b=io.BytesIO();im=Image.new("RGB",(1920,1080));im.putpixel((7,3),(10,200,90));im.save(b,format="PNG")
        self.assertEqual(v._png_extrema_stdlib(b.getvalue()),list(Image.open(io.BytesIO(b.getvalue())).convert("RGB").getextrema()))
    def test_rpc_error(self):
        p=self.d/"s";p.write_text(json.dumps({"isError":True,"content":[{"type":"text","text":json.dumps({"returnValue":v.MAP+".CityCircuit"})}]}))
        with self.assertRaises(ValueError):v.editor(p)
    def test_pie_missing_end(self):
        with self.assertRaises(ValueError):v.pie("start_drive "+json.dumps({"content":[{"type":"text","text":json.dumps({"returnValue":"Play in Editor requested"})}]}))
    def test_compile_shape(self):
        z=self.d/"r.zip";compile_fixture(z);self.assertEqual(v.compiled(z)["compile_counts"]["edited"],1)
    def test_compile_wrong_log(self):
        z=self.d/"r.zip";compile_fixture(z,True)
        with self.assertRaises(ValueError):v.compiled(z)
    def test_artifact_mismatch(self):
        z=self.d/"r.zip";makezip(z,"compile",{"a":b"xyz"},{},True)
        with zipfile.ZipFile(z) as buf,self.assertRaises(ValueError):v.checkzip(buf,"compile")
    def test_forged_elf_header(self):
        z=self.d/"r.zip";makezip(z,"package",{"game":b"\x7fELF"+b"\0"*100})
        with zipfile.ZipFile(z) as f:self.assertFalse(v.elf(f,"game"))
    def test_packaging_needs_run(self):
        z=self.d/"p.zip";makezip(z,"package",{"package/G/Binaries/Linux/UE5ColabSmoke":synthetic_elf(),"package/g.pak":b"\0"*120+bytes.fromhex("e1126f5a")+b"\0"*40,"logs/package.log":b"BUILD SUCCESSFUL\nAutomationTool exiting with ExitCode=0"},{"target":"UE5ColabSmoke","map":v.MAP});l=self.d/"run.log";l.write_text("EXISTS")
        with self.assertRaises(ValueError):v.packaged(z,l)
    def test_recovery_rejects_same_lease_and_slow_resume(self):
        # Artificial receipts for exercising this gate, not a deployment or time claim.
        frame=stdlib_png(marks=[((5,1),(255,255,255))])
        runs=[];zs=[]
        for i in (1,2):
            z=self.d/("r%d.zip"%i);zs.append(z)
            log=("LogVulkanRHI: Creating Vulkan Device %s\nLogVulkanRHI: Display: - DeviceName: NVIDIA L4\nLogInit: Display: Engine is initialized"%i).encode()
            makezip(z,"render",{"frame.png":frame,"logs/render.log":log},{"snapshot":"a"*64})
            runs.append(dict(candidate_sha256=v.BUILD,project_archive_sha256=v.PROJECT,engine_archive_sha256=v.ENGINE,
                             attempt_id="fixture-attempt-"+str(i),allocation_id="fixture-vm-"+str(i),lease_released=True,new_allocation=True,active_after=0,rate_after=0,
                             result_zip_sha256=v.sha(z.read_bytes()),project_snapshot="a"*64,
                             allocated_at="2026-01-0%dT10:00:00Z"%i,first_frame_at="2026-01-0%dT10:00:05Z"%i,released_at="2026-01-0%dT11:00:00Z"%i))
        p=self.d/"r.json";p.write_text(json.dumps({"runs":runs}))
        self.assertEqual(v.recovery(p,*zs,6)["new_allocation_to_first_frame_s"],5)
        with self.assertRaisesRegex(ValueError,"exceeded"):v.recovery(p,*zs,3)
        runs[1]["allocation_id"]=runs[0]["allocation_id"];p.write_text(json.dumps({"runs":runs}))
        with self.assertRaisesRegex(ValueError,"reused"):v.recovery(p,*zs,6)
    @unittest.skipUnless(H is not None and H.is_dir(),"optional historical reference files unavailable")
    def test_old_samples_recognized(self):
        self.assertEqual(v.render(v.txt(H/"editor-runtime.log"),v.bounded(H/"Boulevard-final.png",40<<20))["device"],"NVIDIA L4");self.assertGreater(v.pie(v.txt(H/"pie-extended.txt"))["displacement_cm"],100);v.editor(H/"codex-city-final.json");v.packaged_log(v.txt(H/"packaged-run.log"))
if __name__=="__main__":unittest.main()
