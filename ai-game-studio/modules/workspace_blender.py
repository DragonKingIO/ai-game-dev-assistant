"""Private child of workspace-blender, never starts a Colab instance or downloads an archive."""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import subprocess
import sys
import tarfile
import time

ARCHIVE_SHA='4da1c956673c0485e63054e563ee69198cc8f80d8157dd7592dffc8a6a5592e6'
ARCHIVE_BYTES=368852356
STEM='blender-4.3.2-linux-x64'
def sha(p):
    h=hashlib.sha256()
    with p.open('rb') as src:
        for block in iter(lambda:src.read(1<<20),b''):h.update(block)
    return h.hexdigest()

def safe(m,where):
    p=PurePosixPath(m.name)
    if not p.parts or p.parts[0]!=STEM or '..' in p.parts or m.issparse() or not(m.isfile() or m.isdir() or m.issym() or m.islnk()):raise ValueError('untrusted archive member')
    if m.issym() or m.islnk():
        l=m.linkname;t=posixpath.normpath(posixpath.join(posixpath.dirname(m.name),l) if m.issym() else l)
        if PurePosixPath(l).is_absolute() or (t!=STEM and not t.startswith(STEM+'/')):raise ValueError('archive link outside distribution')
    return tarfile.data_filter(m,where)

def render(root,key,scene_sha,render_sha,archive_file,scene_file,render_file):
    if not re.fullmatch('ags-job-[a-f0-9]{32}',key) or not re.fullmatch('studio-[a-f0-9]{32}',root.name) or root.parent!=Path('/content'):raise ValueError('invalid bound workspace')
    if any(not re.fullmatch('ags-[a-z]+-[0-9a-f]{32}',n) for n in (archive_file,scene_file,render_file)):raise ValueError('invalid staged filename')
    archive,scene,module=[root/n for n in (archive_file,scene_file,render_file)]
    if any(p.is_symlink() or not p.is_file() for p in (archive,scene,module)) or archive.stat().st_size!=ARCHIVE_BYTES or sha(archive)!=ARCHIVE_SHA or sha(scene)!=scene_sha or sha(module)!=render_sha:raise ValueError('staged input hash mismatch')
    gpu=subprocess.check_output(['nvidia-smi','--query-gpu=name','--format=csv,noheader'],text=True,timeout=15).strip()
    if len(gpu.splitlines())!=1 or 'T4' not in gpu.split() or shutil.disk_usage(root).free<2*(1<<30):raise ValueError('T4 or disk unavailable')
    work=root/(key+'-work');work.mkdir(mode=0o700)
    with tarfile.open(archive,'r|xz') as tar:tar.extractall(work,filter=safe)
    # Restore the scene suffix expected by the original packaged module; no overwrite.
    blend=work/'input.blend';os.link(scene,blend)
    frame=root/(key+'.png');tele=work/'telemetry.json'
    env=dict(os.environ,STUDIO_INPUT=str(blend),STUDIO_OUTPUT=str(frame),STUDIO_BLENDER=str(work/STEM/'blender'),
             STUDIO_REQUIRE_DRIVE='0',STUDIO_LEASE_GPU='T4',STUDIO_CYCLES_BACKEND='CUDA',STUDIO_BLENDER_RECEIPT=str(tele))
    subprocess.run([sys.executable,'-B',str(module)],env=env,timeout=240,check=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    t=json.loads(tele.read_text());c=t['cycles']
    if t['runtime'].get('source')!='configured' or c['engine']!='CYCLES' or c['device']!='GPU' or c['backend']!='CUDA' or not any('T4' in n.split() for n in c['devices']) or t['frame_sha256']!=sha(frame):raise ValueError('render proof mismatch')
    return dict(ok=True,key=key,archive_sha256=ARCHIVE_SHA,scene_sha256=scene_sha,source='supplied archive via official CLI',native_drive_verified=False,gpu=gpu,telemetry=t)

if __name__=='__main__':
    os.umask(0o077)
    root=Path(__file__).resolve().parent;key=sys.argv[1]
    if not re.fullmatch('ags-job-[a-f0-9]{32}',key):raise SystemExit('invalid workspace recipe key')
    try:r=render(root,*sys.argv[1:])
    except Exception as exc:r={'ok':False,'key':key,'failure':type(exc).__name__}
    partial=root/(key+'.partial');partial.write_text(json.dumps(r));os.replace(partial,root/(key+'.json'))
