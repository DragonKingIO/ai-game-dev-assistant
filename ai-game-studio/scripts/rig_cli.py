"""Owner-side GLB processing. No asset upload, cloud start or package installation."""
import json
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def configure(parser):
    actions=parser.add_subparsers(dest="rig_command",required=True)
    for name in ("bind","retarget","rigify"):
        p=actions.add_parser(name)
        p.add_argument("input",type=Path)
        p.add_argument("--output",type=Path,required=True)
        if name=="bind":
            p.add_argument("--anigen-height-m",type=float,
                           help="Replace a static AniGen rig at the specified height in metres")
        if name=="rigify":
            p.add_argument("--blender",type=Path)
        else:
            p.add_argument("--motion",type=Path,required=name=="retarget")
            p.add_argument("--pose-model",type=Path,help="Trusted local MediaPipe Pose Landmarker .task for video")
            p.add_argument("--crop",type=int,nargs=4,metavar=("X","Y","W","H"),help="Video region in pixels")
            p.add_argument("--clip",type=int,default=0)
            p.add_argument("--fps",type=int,default=30)


def math_environment():
    try:
        import numpy, scipy
        return
    except ImportError:
        pass
    candidates=[os.environ.get("STUDIO_RIG_PYTHON")]
    root=Path.home()/".local"/"share"/"ai-game-studio"/"rig-venv"
    candidates.extend([root/"bin"/"python",root/"Scripts"/"python.exe"])
    for path in candidates:
        if not path or not Path(path).is_absolute() or not Path(path).is_file():
            continue
        if os.environ.get("_STUDIO_RIG_RUNTIME")=="1":break
        probe=subprocess.run([str(path),"-I","-c","import sys,numpy,scipy;assert sys.version_info>=(3,12)"],
                             capture_output=True,timeout=15)
        if probe.returncode==0:
            os.execve(str(path),[str(path),"-B",str(ROOT/"scripts"/"studio.py"),*sys.argv[1:]],
                      {**os.environ,"_STUDIO_RIG_RUNTIME":"1"})
    raise ValueError("Auto-rig needs Python 3.12+, NumPy and SciPy. Set STUDIO_RIG_PYTHON to the venv interpreter. See references/rig.md.")


def digest(path):
    with path.open('rb') as f:return hashlib.file_digest(f,"sha256").hexdigest()


def rigify(args,src,dest):
    executable=args.blender or shutil.which("blender")
    if not executable:raise ValueError("Blender with Rigify required. Specify --blender PATH")
    with tempfile.TemporaryDirectory(dir=dest.parent) as folder:
        scene=Path(folder)/"Rig.blend"
        report=Path(folder)/"check.json"
        run=[str(executable),"-b","--factory-startup","--disable-autoexec","--python-exit-code","1",
             "-P",str(ROOT/"modules"/"rigify_bridge.py"),"--",str(src),str(scene),str(report)]
        try:
            r=subprocess.run(run,capture_output=True,timeout=900,text=True,errors="replace")
        except subprocess.TimeoutExpired as ex:
            raise ValueError("Blender timed out after 900 seconds") from ex
        if r.returncode or not report.is_file() or not scene.is_file():
            raise ValueError("Rigify failed: "+(r.stdout+r.stderr)[-1200:])
        data=json.loads(report.read_bytes())
        if data.get("status") != "PASS" or data.get("output_sha256") != digest(scene) or scene.stat().st_size<512:
            raise ValueError("Rigify validation failed")
        os.link(scene,dest)
        data["output"]=str(dest)
    return data


def run(args):
    if getattr(args,"pose_model",None) or getattr(args,"crop",None):
        if not args.motion or args.motion.suffix.lower() in (".glb",".c3d"):
            raise ValueError("Pose model and crop are only for video motion")
    src=args.input.absolute()
    dest=args.output.absolute()
    if src.suffix.lower()!=".glb" or not src.is_file():raise ValueError("Input must be an existing GLB")
    if os.path.lexists(dest):raise FileExistsError(dest)
    if dest.suffix.lower()!=(".blend" if args.rig_command=="rigify" else ".glb"):
        raise ValueError("Use .blend for Rigify and .glb for bind or retarget")
    sys.path.insert(0,str(ROOT/"modules"))
    math_environment()
    from rig_glb import read,mesh,bind,add_motion,write
    doc,buf=read(src)
    result={"operation":args.rig_command,"input_sha256":digest(src),"allocated":False}
    dest.parent.mkdir(exist_ok=True,parents=True)
    if args.rig_command=="rigify":
        if not doc.get("skins"):raise ValueError("Bind the mesh before building Rigify controls")
        result["rigify"]=rigify(args,src,dest)
    else:
        if args.rig_command=="bind":
            from rig_fit import skin
            if args.anigen_height_m is not None:
                from rig_glb import prepare_anigen
                doc,buf=prepare_anigen(doc,buf,args.anigen_height_m)
                result["anigen_rebind_height_m"]=args.anigen_height_m
            p,f=mesh(doc,buf)
            b,ids,w,result["binding"]=skin(p,f)
            doc,buf=bind(doc,buf,b,ids,w)
        if args.motion:
            from rig_motion import retarget
            if not args.motion.is_file():raise ValueError("Motion file missing")
            result["motion_sha256"]=digest(args.motion)
            if args.motion.suffix.lower()==".glb":
                other,blob=read(args.motion)
                t,v,q,result["retarget"]=retarget(doc,other,blob,args.clip,args.fps)
            else:
                if args.clip:raise ValueError("Clip index is for animated GLB only")
                from rig_capture import capture
                t,v,q,result["retarget"]=capture(doc,args.motion,args.fps,args.pose_model,args.crop)
                if args.pose_model:result["pose_model_sha256"]=digest(args.pose_model)
                if args.crop:result["crop"]=args.crop
            doc,buf=add_motion(doc,buf,"Retarget",t,v,q)
        write(dest,doc,buf)
    result.update(ok=True,output=str(dest),bytes=dest.stat().st_size,sha256=digest(dest))
    return result

