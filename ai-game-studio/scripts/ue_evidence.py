#!/usr/bin/env python3
"""Offline evidence-shape verifier; never launches a runtime or authenticates a provenance source."""
import sys
if sys.version_info < (3, 12) and __name__ == "__main__":  # ai-game-studio interpreter selection
    import os
    _here = os.path.dirname(os.path.abspath(__file__))
    for _dir in (_here, os.path.join(_here, 'scripts'), os.path.join(os.path.dirname(_here), 'scripts')):
        if os.path.isfile(os.path.join(_dir, '_pyguard.py')):
            sys.path.insert(0, _dir)
            import _pyguard
            _pyguard.ensure()
            break
import argparse, binascii, datetime as dt, hashlib, io, json, math, os, re, struct, sys, zipfile
from pathlib import Path


# Legacy 4-argument Python calls replay the frozen RC2 only; this is NOT the
# digest of the package containing this validator. All CLI runs require an external pin.
LEGACY_RC2_BUILD = "fac1e255ead42d2a84ca446d006846c5cf6930a34ecd989e6f3e562ebf547188"
BUILD = LEGACY_RC2_BUILD  # backward-compatible module name for historic callers
ENGINE = "cdff1e0c02010eb4fcf9c38d293cfd0f1afda09272256c146d73db52f570f607"
PROJECT = "5577d0106537da0a967a8a71d03a65d2dde564abae60cbdc18c7b1ca17c97385"
MAP = "/Game/CloudDrive/CityCircuit"
HEX = re.compile(r"[a-f0-9]{64}\Z")
UBT = re.compile(r"^\s*\[\d+/\d+\]\s+(Compile|Link|WriteMetadata)(?:\s+\[[^\]]+\])?\s+(.+)", re.M)
MAX_LOG = 48 << 20
META = 4 << 20
def must(v,m):
    if not v: raise ValueError(m)
def finite(x): return type(x) in (float,int) and math.isfinite(x)
def bounded(p,n):
    p=Path(p); must(p.is_file() and p.stat().st_size<=n,"missing or oversized file"); return p.read_bytes()
def txt(p): return bounded(p, MAX_LOG).decode(errors="replace")
def sha(b): return hashlib.sha256(b).hexdigest()
def positive(x): return finite(x) and x>0
def jread(b): return json.loads(b)
def device(log):
    devices=re.findall(r"LogVulkanRHI: Creating Vulkan Device[^\n]*\r?\n[^\n]*?-?\s*DeviceName:\s*([^\r\n]+)",log)
    must(devices,"no selected Vulkan device; enumeration/nvidia-smi alone is insufficient")
    d=devices[-1].strip()
    must("nvidia" in d.lower() and not re.search("llvmpipe|lavapipe|swiftshader|software",d,re.I),"selected renderer not NVIDIA hardware"); return d
def _png_extrema_stdlib(b):
    """Decode an 8-bit, non-interlaced PNG with the standard library only."""
    import zlib
    pos=8;ihdr=None;idat=[];ended=False
    while pos<len(b):
        must(pos+12<=len(b),"truncated PNG chunk")
        n=struct.unpack(">I",b[pos:pos+4])[0];kind=b[pos+4:pos+8]
        must(pos+12+n<=len(b),"truncated PNG chunk")
        data=b[pos+8:pos+8+n];crc=struct.unpack(">I",b[pos+8+n:pos+12+n])[0]
        must(binascii.crc32(kind+data)&0xffffffff==crc,"PNG CRC mismatch");pos+=12+n
        if ihdr is None:
            must(kind==b"IHDR" and n==13,"PNG must start with IHDR");ihdr=struct.unpack(">IIBBBBB",data)
        elif kind==b"IDAT":idat.append(data)
        elif kind==b"IEND":
            must(pos==len(b),"data after IEND");ended=True;break
    must(ended and idat,"incomplete PNG")
    w,h,depth,ctype,comp,filt,inter=ihdr
    must((w,h)==(1920,1080),"expected native 1920x1080 PNG")
    ch={0:1,2:3,4:2,6:4}.get(ctype)
    must(depth==8 and ch and comp==0 and filt==0 and inter==0,"unsupported PNG layout without Pillow")
    stride=w*ch;expected=h*(stride+1);z=zlib.decompressobj()
    try:raw=z.decompress(b"".join(idat),expected+1)
    except zlib.error as exc:raise ValueError("corrupt PNG image data") from exc
    must(len(raw)==expected and z.eof and not z.unconsumed_tail,"PNG image data size mismatch")
    colors=range(3 if ch>=3 else 1);lo=[255]*len(colors);hi=[0]*len(colors);prev=bytearray(stride)
    for y in range(h):
        i=y*(stride+1);ft=raw[i];line=bytearray(raw[i+1:i+1+stride])
        if ft==1:
            for x in range(ch,stride):line[x]=(line[x]+line[x-ch])&255
        elif ft==2:
            for x in range(stride):line[x]=(line[x]+prev[x])&255
        elif ft==3:
            for x in range(stride):line[x]=(line[x]+(((line[x-ch] if x>=ch else 0)+prev[x])>>1))&255
        elif ft==4:
            for x in range(stride):
                a=line[x-ch] if x>=ch else 0;up=prev[x];c=prev[x-ch] if x>=ch else 0
                q=a+up-c;pa=abs(q-a);pb=abs(q-up);pc=abs(q-c)
                line[x]=(line[x]+(a if pa<=pb and pa<=pc else up if pb<=pc else c))&255
        else:must(ft==0,"invalid PNG filter type")
        for k in colors:
            part=line[k::ch];lo[k]=min(lo[k],min(part));hi[k]=max(hi[k],max(part))
        prev=line
    return list(zip(lo,hi))
def png(b):
    must(len(b)<=40<<20 and b.startswith(b'\x89PNG\r\n\x1a\n') and b[-12:]==b'\0\0\0\0IEND\xaeB\x60\x82',"incomplete PNG")
    try:
        from PIL import Image
    except ImportError:
        Image=None
    if Image is None:
        lohi=_png_extrema_stdlib(b)
    else:
        try:
            with Image.open(io.BytesIO(b)) as im:
                must(im.format=="PNG" and im.size==(1920,1080),"expected native 1920x1080 PNG"); im.verify()
            with Image.open(io.BytesIO(b)) as im:
                im.load(); lohi=im.convert("RGB").getextrema()
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("corrupt PNG") from exc
    must(max(hi-lo for lo,hi in lohi)>12,"uniform or near-uniform image")
    return {"png_sha256":sha(b),"dimensions":[1920,1080],"visual_review_required":True}
def render(log,frame):
    d=device(log);must(re.search(r"LogInit:.*Engine is initialized",log),"editor initialization not evidenced")
    return dict(device=d,**png(frame))
def content(result):
    must(isinstance(result,dict) and not result.get("isError") and "error" not in result,"MCP error")
    if "jsonrpc" in result:
        must(result["jsonrpc"]=="2.0" and result.get("id") is not None,"MCP envelope")
        result=result["result"]; must(not result.get("isError"),"MCP RPC error")
    texts=[x["text"] for x in result["content"] if x.get("type")=="text"]
    for t in texts:
        try: v=json.loads(t)
        except ValueError: continue
        if isinstance(v,dict) and "returnValue" in v: return v["returnValue"]
    raise ValueError("no executed MCP tool result")
def editor(path):
    v=content(jread(bounded(path,META)))
    must(v==MAP+".CityCircuit","no tool result reading back actual CityCircuit editor object")
    return {"observed_map":v,"scope":"editor object readback, not full scene creation or ownership of RPC"}
def pie(log):
    rows=[]
    for line in log.splitlines():
        key,sep,raw=line.partition(" ")
        if key not in ("start_drive","drive_sample","end_drive"): continue
        rows.append((key,content(jread(raw))))
    must(len(rows)>=4 and rows[0]==("start_drive","Play in Editor requested") and rows[-1]==("end_drive","PIE end requested"),"no complete PIE request sequence")
    samples=[jread(v) for k,v in rows if k=="drive_sample"]
    must(len(samples)>=2,"two PIE samples required")
    a,b=samples[0],samples[-1]
    must(a["world"]==b["world"] and re.search(r"/UEDPIE_\d+_CityCircuit\.CityCircuit$",a["world"]),"wrong/different PIE world")
    must(a["car"] and a["car"]==b["car"] and "Car" in a["car"],"not the same vehicle")
    for t in (a,b): must(len(t["position_cm"])==3 and all(finite(n) for n in t["position_cm"]) and finite(t["forward_speed"]),"invalid samples")
    displacement=math.dist(a["position_cm"],b["position_cm"]);must(displacement>100 and b["forward_speed"]>0,"no meaningful vehicle motion")
    return {"world":a["world"],"vehicle":a["car"],"displacement_cm":displacement,"end_request_observed":True,"not_proof_of_session_release":True}
def checkzip(z,action):
    names=z.namelist();must(len(names)<=100000 and len(names)==len(set(names)),"duplicate/oversized ZIP file list")
    def read(name,cap):
        must(z.getinfo(name).file_size<=cap,"member exceeds cap"); return z.read(name)
    r=jread(read("report.json",META));must(r.get("ok") is True and r.get("engine_version")=="5.8.4" and r.get("action")==action,"worker failed/wrong version or action")
    arts=r["artifacts"]; must(isinstance(arts,dict) and set(arts)==set(names)-{"report.json"},"artifact inventory mismatch")
    must(sum(i.file_size for i in z.infolist())<=8<<30,"result too large")
    for n,meta in arts.items():
        info=z.getinfo(n);must(meta["bytes"]==info.file_size and HEX.fullmatch(meta.get("sha256","")),"size or invalid digest")
        h=hashlib.sha256()
        with z.open(n) as f:
            for chunk in iter(lambda:f.read(1<<20),b""): h.update(chunk)
        must(h.hexdigest()==meta["sha256"],"artifact digest mismatch")
    return r,read
def elf(z,n):
    size=z.getinfo(n).file_size
    with z.open(n) as f:
        h=f.read(64)
        if len(h)!=64 or h[:7]!=b"\x7fELF\x02\x01\x01": return False
        et,machine,version=struct.unpack_from("<HHI",h,16)
        phoff=struct.unpack_from("<Q",h,32)[0]
        ehsize,entsize,count=struct.unpack_from("<HHH",h,52)
        if not(et in (2,3) and machine==62 and version==1 and ehsize==64 and entsize==56 and 0<count<=4096 and 64<=phoff<=1<<20 and phoff+entsize*count<=size): return False
        f.seek(phoff)
        for _ in range(count):
            rec=f.read(entsize)
            typ,flags,offset,_,_,filesz,memsz,_=struct.unpack("<IIQQQQQQ",rec)
            if typ==1 and flags&1 and 0<filesz<=memsz and offset+filesz<=size:return True
    return False
def cooked_pak(z,n):
    size=z.getinfo(n).file_size
    if not n.startswith("package/") or not n.endswith(".pak") or size<48:return False
    with z.open(n) as f:
        f.seek(max(0,size-4096)); return bytes.fromhex("e1126f5a") in f.read(4096)
def compiled(path):
    with zipfile.ZipFile(path) as z:
        r,read=checkzip(z,"compile");must(any(n.startswith("Binaries/Linux/") and n.endswith(".so") and elf(z,n) for n in r["artifacts"]),"x86-64 Linux editor module missing")
        inc=r["incremental"]; src=Path(inc["source"]).name
        must(src.endswith(".cpp"),"incremental source not C++")
        stages=inc["stages"]; act={}
        for name in ("cold","unchanged","edited"):
            s=stages[name]; log=read("logs/"+name+".log",MAX_LOG).decode(errors="replace")
            actions=UBT.findall(log)
            comp=[x for typ,x in actions if typ=="Compile"]; links=[x for typ,x in actions if typ=="Link"]
            hit=any(Path(x.split()[0]).name==src for x in comp)
            uptodate=bool(re.search(r"\bTarget is up to date\b",log,re.I))
            must(s["compile_actions"]==len(comp) and s["link_actions"]==len(links) and s["target_up_to_date"] is uptodate and s["compiled_changed_source"] is hit and positive(s["elapsed_s"]) and HEX.fullmatch(s["source_sha256"]),"UBT counters or digest not corroborated")
            act[name]=(len(comp),len(links),hit,uptodate)
        c,u,e=[act[n] for n in ("cold","unchanged","edited")]
        must(c[2] and u==(0,0,False,True) and e[2] and 0<e[0]<c[0],"cold/no-op/edited UBT actions not distinct")
        must(stages["cold"]["source_sha256"]==stages["unchanged"]["source_sha256"]!=stages["edited"]["source_sha256"],"source change not established")
        return {"changed_source":src,"compile_counts":{k:v[0] for k,v in act.items()}}
def packaged_log(l):
    d=device(l)
    must(re.search(r"LogWorld: Bringing World "+re.escape(MAP)+r"\.CityCircuit up for play",l) and "COLAB_SMOKE_START_PLAY map=CityCircuit" in l,"wrong or unloaded game world")
    m=re.search(r"DRIVE_BENCH pawn=(\S+) throttle=1(?:\.0+)? distance_cm=([0-9.]+) frames=(\d+) seconds=([0-9.]+)",l)
    must(m and "Car" in m[1] and float(m[2])>100 and int(m[3])>2 and float(m[4])>=1,"no playable vehicle evidence")
    must("Engine exit requested" in l and not re.search(r"Fatal error:|Unhandled Exception",l,re.I),"missing clean shutdown request or fatal error")
    return {"device":d,"vehicle":m[1],"distance_cm":float(m[2])}
def packaged(path, runtime_log):
    with zipfile.ZipFile(path) as z:
        r,read=checkzip(z,"package"); game=r["target"]
        must(r["map"]==MAP and any(cooked_pak(z,n) for n in r["artifacts"]),"missing map or cooked PAK")
        must(any(n.startswith("package/") and Path(n).name in {game,game+"-Linux-Development","UnrealGame"} and elf(z,n) for n in r["artifacts"]),"no x86-64 packaged executable")
        l=read("logs/package.log",MAX_LOG).decode(errors="replace")
        must("BUILD SUCCESSFUL" in l and re.search(r"AutomationTool exiting with ExitCode=0",l),"UAT successful exit not evidenced")
        return dict(target=game,map=MAP,**packaged_log(txt(runtime_log)))
def parsedtime(s):
    v=dt.datetime.fromisoformat(s.replace("Z","+00:00"));must(v.utcoffset() is not None,"timestamp lacks timezone");return v
def release_digest(value):
    must(isinstance(value,str) and HEX.fullmatch(value) is not None,
         "expected a trusted external lowercase SHA-256 (64 hex characters)")
    return value

def recovery(record_file,z1,z2,sla,expected_candidate=LEGACY_RC2_BUILD):
    # Caller must independently supply account-bounded owner-ledger metadata. This validates
    # correspondence, not Google signatures or authorship.
    expected_candidate=release_digest(expected_candidate)
    rec=jread(bounded(record_file,META)); a,b=rec["runs"]; must(positive(sla),"positive predeclared SLA required")
    for i,(run,zpath) in enumerate(((a,z1),(b,z2))):
        must(run["candidate_sha256"]==expected_candidate and run["project_archive_sha256"]==PROJECT and run["engine_archive_sha256"]==ENGINE,"wrong source hashes")
        must(HEX.fullmatch(run["result_zip_sha256"]) and run["new_allocation"] is True and run["lease_released"] is True and run["active_after"]==0 and run["rate_after"]==0,"missing lease / release evidence")
        h=hashlib.sha256()
        with open(zpath,"rb") as f:
            for chunk in iter(lambda:f.read(1<<20),b""): h.update(chunk)
        must(h.hexdigest()==run["result_zip_sha256"],"result is not the receipt-bound ZIP")
        with zipfile.ZipFile(zpath) as z:
            r,read=checkzip(z,"render"); render(read("logs/render.log",MAX_LOG).decode(errors="replace"),read("frame.png",40<<20)); must(r["snapshot"]==run["project_snapshot"] and HEX.fullmatch(r["snapshot"]),"snapshot mismatch")
        start,frame,end=map(parsedtime,(run["allocated_at"],run["first_frame_at"],run["released_at"]))
        must(start<frame<=end,"invalid stage timestamps")
    for k in ("attempt_id","allocation_id"):
        must(all(isinstance(t[k],str) and t[k].strip() for t in (a,b)) and a[k]!=b[k],"reused attempt or provider allocation")
    must(a["result_zip_sha256"]!=b["result_zip_sha256"] and a["project_snapshot"]==b["project_snapshot"] and parsedtime(a["released_at"])<=parsedtime(b["allocated_at"]),"not fresh sequential recovery of same snapshot")
    elapsed=(parsedtime(b["first_frame_at"])-parsedtime(b["allocated_at"])).total_seconds()
    must(elapsed<=sla,"functional recovery exceeded the declared SLA")
    return {"candidate_sha256":expected_candidate,"new_allocation_to_first_frame_s":elapsed,"predeclared_sla_s":sla,"provenance_requires_owner_ledger_review":True}
def main():
    p=argparse.ArgumentParser(description=__doc__); s=p.add_subparsers(dest="cmd",required=True)
    for mode,args in {"render":["editor_log","frame_png"],"editor":["mcp_scene_readback"],"pie":["mcp_drive_trace"],"compile":["worker_zip"],"package":["worker_zip","independent_game_log"],"recovery":["owner_ledger_extract","first_render_zip","fresh_render_zip","predeclared_sla_seconds"]}.items():
        op=s.add_parser(mode)
        for a in args:op.add_argument(a)
    s.choices["recovery"].add_argument("--candidate-sha256", required=True, help="Required: SHA-256 from an independently trusted release record, never from the receipts being checked.")
    a=p.parse_args();
    if a.cmd == "recovery" and not HEX.fullmatch(a.candidate_sha256): p.error("expected lowercase SHA-256")
    funcs={"render":lambda:render(txt(a.editor_log),bounded(a.frame_png,40<<20)),"editor":lambda:editor(a.mcp_scene_readback),"pie":lambda:pie(txt(a.mcp_drive_trace)),"compile":lambda:compiled(a.worker_zip),"package":lambda:packaged(a.worker_zip,a.independent_game_log),"recovery":lambda:recovery(a.owner_ledger_extract,a.first_render_zip,a.fresh_render_zip,float(a.predeclared_sla_seconds),a.candidate_sha256)}
    try: print(json.dumps(dict(content_checks="matched",gate=a.cmd,deployment_certified=False,details=funcs[a.cmd]()),ensure_ascii=False))
    except Exception as e: print(json.dumps(dict(content_checks="not_established", gate=a.cmd, error=str(e)[:300]),ensure_ascii=False));return 1
if __name__=="__main__":sys.exit(main())
