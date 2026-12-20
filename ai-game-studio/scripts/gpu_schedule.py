"""Owner-only Cycles samples. Selection never submits fallback jobs or changes account."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import sys
import tempfile
import time
import uuid
import zipfile

import gpu_preflight

NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,126}")
HEX = re.compile("[0-9a-f]{64}")


def arguments(commands):
    a = commands.add_parser("workspace-benchmark", help="sample an existing GPU workspace")
    a.add_argument("--id", required=True)
    src = a.add_mutually_exclusive_group(required=True)
    src.add_argument("--scene", help="packed .blend in the workspace")
    src.add_argument("--driver", help="owner-trusted staged .py exposing prepare_frame(index)")
    a.add_argument("--input", action="append", default=[], help="additional staged input to fingerprint")
    a.add_argument("--frames", nargs="+", type=int, required=True)
    a.add_argument("--size", nargs=2, type=int, required=True)
    a.add_argument("--samples", type=int, required=True)
    a.add_argument("--backend", choices=("OPTIX","CUDA"), default="OPTIX")
    a.add_argument("--output", type=Path, required=True)


def validate_spec(s):
    names = s["files"]
    if not (bool(s["scene"]) ^ bool(s["driver"])) or not 1 <= len(names) <= 64:
        raise ValueError("expected one scene or driver and up to 64 inputs")
    src = s["scene"] or s["driver"]
    if not all(NAME.fullmatch(n) for n in names) or src not in names or not src.endswith(
            ".blend" if s["scene"] else ".py"):
        raise ValueError("expected staged basenames")
    if (len(s["size"]) != 2 or not all(type(v) is int and 16 <= v <= 8192 for v in s["size"])
            or s["backend"] not in ("CUDA","OPTIX") or type(s["samples"]) is not int
            or not 1 <= s["samples"] <= 4096):
        raise ValueError("invalid render settings")
    f = s["frames"]
    if not 3 <= len(f) <= 12 or any(type(k) is not int or not 0 <= k <= 1048574 for k in f) or len(set(f)) != len(f):
        raise ValueError("select 3 to 12 distinct frames")


def positive(v):
    return type(v) in (int,float) and math.isfinite(v) and v > 0


def read(path):
    """Read the bounded archive without extracting or executing its contents."""
    try:
        with zipfile.ZipFile(path) as z:
            if (len(z.infolist()) > 13 or len(set(z.namelist())) != len(z.namelist())
                    or sum(i.file_size for i in z.infolist()) > 32 << 20
                    or z.getinfo("report.json").file_size > 65536):
                raise ValueError("invalid benchmark archive")
            r = json.loads(z.read("report.json"))
            s,hw,rows = r["spec"], r["hardware"], r["frames"]
            validate_spec(s)
            if (r["schema"] != "studio/cycles-v1" or not re.fullmatch("[0-9a-f]{32}",r["workspace"])
                    or not positive(r["epoch"]) or not -120 <= time.time()-r["epoch"] <= 7*86400
                    or not positive(r["memory_mib"]) or not positive(r["setup_s"])
                    or not all(re.fullmatch(gpu_preflight.MODELS[hw],r[k],re.I) for k in ("gpu","device"))
                    or not s["blender"] or not all(HEX.fullmatch(v) for v in s["files"].values())
                    or [x["index"] for x in rows] != s["frames"] or len(rows)+1 != len(z.namelist())):
                raise ValueError("stale or mismatched GPU report")
            for i,x in enumerate(rows):
                b = z.read(f"{i}.jpg")
                if (not b.startswith(b"\xff\xd8") or not b.endswith(b"\xff\xd9") or
                        hashlib.sha256(b).hexdigest() != x["sha256"] or
                        not positive(x["seconds"]) or not positive(x["render_s"]) or
                        x["render_s"] > x["seconds"]):
                    raise ValueError("invalid frame evidence")
    except (KeyError,TypeError,zipfile.BadZipFile,IndexError,OverflowError,AttributeError) as exc:
        raise ValueError("invalid benchmark report") from exc
    profile = hashlib.sha256(json.dumps(s,sort_keys=True,allow_nan=False).encode()).hexdigest()
    return dict(profile=profile,hardware=hw,device=r["device"],memory_mib=r["memory_mib"],
                workspace_id=r["workspace"],setup_s=r["setup_s"],first_s=rows[0]["seconds"],
                warm_s=statistics.median(x["seconds"] for x in rows[1:]),epoch=r["epoch"])


def choose(args, estimate):
    if args.hardware != "auto":
        if args.benchmarks or args.exclude_gpu or args.min_memory_mib:
            raise ValueError("selection options require --hardware auto")
        return
    if not args.benchmarks or len(args.benchmarks) > 32 or not args.batch_cap_cu or args.min_memory_mib < 0:
        raise ValueError("auto requires 1-32 matching benchmark ZIPs and a task cap")
    import multi_meter
    cap = multi_meter.amount(args.batch_cap_cu)
    if not 0 < cap <= 5:
        raise ValueError("invalid workspace cap")
    seen = {}
    for path in args.benchmarks:
        row = read(path)
        hw = row["hardware"]
        if seen and row["profile"] != next(iter(seen.values()))["profile"]:
            raise ValueError("different render inputs or settings")
        if hw not in seen or row["epoch"] > seen[hw]["epoch"]:
            seen[hw] = row
    eligible = [x for h,x in seen.items() if h not in args.exclude_gpu and
                x["memory_mib"] >= args.min_memory_mib and estimate(h,cap,args.minutes)["fits"]]
    if not eligible:
        raise ValueError("no measured GPU fits memory, exclusions and lease")
    eligible.sort(key=lambda x:(x["warm_s"],x["first_s"],x["hardware"]))
    args.hardware = eligible[0]["hardware"]
    args.selection = {"policy":"lowest_warm_median","eligible":eligible}


def benchmark(args, route):
    def invoke(action,**kw):
        return route(argparse.Namespace(action=action,state=args.state,**kw))
    def live():
        state=invoke("workspace-status")
        if (state.get("workspace_id") != args.id or state["phase"] != "workspace"
                or state["hardware"] not in gpu_preflight.MODELS or state["metering"] != "live"
                or state["planned_seconds_left"] <= 30):
            raise ValueError("need original supervised GPU workspace, live metering and time to retrieve")
        return state
    spec=dict(scene=args.scene,driver=args.driver,files=sorted(set(args.input+[args.scene or args.driver])),
              size=args.size,frames=args.frames,samples=args.samples,backend=args.backend)
    validate_spec(spec)
    if args.output.exists() or args.output.is_symlink() or not args.output.parent.is_dir():
        raise ValueError("use a new output ZIP in an existing directory")
    status=live()
    key="speed-"+uuid.uuid4().hex
    cfg=dict(id=args.id,key=key,spec=spec,hardware=status["hardware"],
             expected=gpu_preflight.MODELS[status["hardware"]])
    worker=Path(__file__).with_name("cycles_probe.py").read_text()
    root="/content/studio-"+args.id
    launch=f"""import os, pathlib, subprocess, sys
root=pathlib.Path({root!r})
with (root/{(key+'.py')!r}).open('x') as f: f.write({worker!r})
with (root/{(key+'.log')!r}).open('x') as log:
    p=subprocess.Popen([sys.executable,'-u',{(key+'.py')!r},{json.dumps(cfg)!r}],cwd=root,
        start_new_session=True,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,
        env=dict(os.environ,PYTHONPATH=str(root/'site'),OPENBLAS_NUM_THREADS='1'))
print('PROBE_PID',p.pid)
"""
    with tempfile.TemporaryDirectory() as tmp:
        script=Path(tmp)/"step.py"
        def run(source):
            script.write_text(source)
            return invoke("workspace-exec",id=args.id,script=script)["stdout"]
        hit=re.search(r"^PROBE_PID (\d+)$",run(launch),re.M)
        if not hit:
            raise ValueError(f"uncertain launch; inspect {key}.log before retrying")
        pid=int(hit[1])
        print(f"Probe {key} started on {status['hardware']}",file=sys.stderr,flush=True)
        until=time.monotonic()+min(1200,status["planned_seconds_left"]-25)
        while time.monotonic()<until:
            time.sleep(8)
            live()
            poll=run(f"""from pathlib import Path
p=Path('/proc/{pid}/stat')
done=Path({(root+'/'+key+'.zip')!r}).is_file()
print('READY' if done else 'RUNNING' if p.exists() and p.read_text().split()[2]!='Z' else 'FAILED')
""").splitlines()
            if "READY" in poll:
                break
            if "RUNNING" not in poll:
                raise ValueError(f"inspect {key}.log in the same workspace")
        else:
            raise ValueError(f"probe deadline reached; check {key}.log and stop or resume original lease")
    receipt=invoke("workspace-fetch",id=args.id,artifact=key+".zip",output=args.output)
    report=read(args.output)
    with zipfile.ZipFile(args.output) as archive:
        actual = json.loads(archive.read("report.json"))["spec"]
    if any(actual[k] != spec[k] for k in spec if k != "files") or sorted(actual["files"]) != spec["files"]:
        raise ValueError("returned sample settings do not match the request")
    if report["workspace_id"]!=args.id or report["hardware"]!=status["hardware"]:
        raise ValueError("benchmark owner mismatch")
    return dict(receipt,benchmark=report,allocated=False)
