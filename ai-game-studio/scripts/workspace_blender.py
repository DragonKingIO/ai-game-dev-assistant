"""Shipped high-level workspace recipe: stage, verify, render once, retrieve on same lease."""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time
import workspace_stage as ws
import workspace_cli

ROOT=Path(__file__).resolve().parents[1]
ARCHIVE_SHA='4da1c956673c0485e63054e563ee69198cc8f80d8157dd7592dffc8a6a5592e6'
ARCHIVE_BYTES=368852356
def render(bridge,journals,rid,args):
    if bridge.e.job['hardware']!='T4':raise ValueError('workspace-blender requires an existing T4 workspace')
    output=args.output.absolute()
    if not output.parent.is_dir() or output.suffix.lower()!='.png' or output.is_symlink():raise ValueError('expected local .png in existing directory')
    if args.scene.suffix.lower()!='.blend' or ws.pin_file(args.scene)[1]!=args.scene_sha256:raise ValueError('scene pin mismatch')
    if ws.pin_file(args.archive)!=(ARCHIVE_BYTES,ARCHIVE_SHA):raise ValueError('expected verified Blender 4.3.2 Linux archive')
    module=ROOT/'modules/blender_render.py';worker=ROOT/'modules/workspace_blender.py'
    module_sha=ws.pin_file(module)[1];worker_sha=ws.pin_file(worker)[1]
    key='ags-job-'+hashlib.sha256(json.dumps([rid,ARCHIVE_SHA,args.scene_sha256,module_sha,worker_sha]).encode()).hexdigest()[:32]
    tasks=[(args.archive,'archive',ARCHIVE_SHA),(args.scene,'scene',args.scene_sha256),(module,'renderer',module_sha),(worker,'worker',worker_sha)]
    names={name:'ags-'+name+'-'+pin[:32] for _,name,pin in tasks}
    # Probe one fixed receipt before staging: a caller recovering from a lost fetch never re-renders.
    def poll():
        return bridge.call(f"from pathlib import Path\nimport json\nd=Path({bridge.root!r});k={key!r}\nprint('AGS_V2_JSON '+json.dumps('done' if (d/(k+'.json')).is_file() else 'claimed' if (d/(k+'.claim')).exists() else 'new'))")
    status=poll()
    if status not in ('new','done','claimed'):raise ValueError('invalid render state')
    if status=='new':
        if os.path.lexists(output):raise ValueError('refusing to overwrite pre-existing output; no renderer or input upload started')
        for path,name,pin in tasks:ws.stage(bridge,journals,rid,path,names[name],pin,internal=True)
        boot=f"""from pathlib import Path
import json,os,subprocess,sys
d=Path({bridge.root!r});k={key!r}
try:fd=os.open(d/(k+'.claim'),os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
except FileExistsError:pass
else:
 os.close(fd)
 try:subprocess.Popen([sys.executable,'-B',str(d/{names['worker']!r}),k,{args.scene_sha256!r},{module_sha!r},{names['archive']!r},{names['scene']!r},{names['renderer']!r}],cwd=d,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
 except OSError:
  tmp=d/(k+'.bootfail');tmp.write_text(json.dumps(dict(ok=False,key=k,failure='worker_spawn_failed')));os.replace(tmp,d/(k+'.json'))
print('AGS_V2_JSON '+json.dumps('claimed'))
"""
        try:bridge.call(boot)
        except ws.compute.TransientTransport:
            # The provider might have accepted this cell. Never launch it again within this invocation.
            if poll()=='new':raise ValueError('launch not confirmed; use original workspace, never allocate automatically') from None
    deadline=time.monotonic()+320
    while poll()!='done':
        if bridge.left()<25 or time.monotonic()>=deadline:raise ValueError('render unfinished; inspect the original lease')
        time.sleep(3)
    with tempfile.TemporaryDirectory(dir=journals) as tmp:
        receipt=Path(tmp)/'result';workspace_cli.fetch(bridge.e,bridge.session,key+'.json',receipt)
        r=json.loads(receipt.read_text())
    if r.get('key')!=key or not r.get('ok'):raise ValueError('original render did not succeed; no replay')
    c=r['telemetry']['cycles'];frame=r['telemetry']['frame_sha256']
    if r.get('archive_sha256')!=ARCHIVE_SHA or r.get('scene_sha256')!=args.scene_sha256 or r.get('native_drive_verified') is not False or c['engine']!='CYCLES' or c['device']!='GPU' or c['backend']!='CUDA' or not any('T4' in n.split() for n in c['devices']) or not ws.PIN.fullmatch(frame):raise ValueError('invalid render receipt')
    # Do not link to the caller's path until the downloaded bytes also match the render receipt.
    if os.path.lexists(output):
        if ws.pin_file(output)[1]!=frame:raise ValueError('refusing to overwrite unrelated local output')
    else:
        with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
            fresh=Path(tmp)/'frame.png';a=workspace_cli.fetch(bridge.e,bridge.session,key+'.png',fresh)
            with fresh.open('rb') as fd:magic=fd.read(8)
            if a['sha256']!=frame or magic!=b'\x89PNG\r\n\x1a\n':raise ValueError('frame did not match receipt')
            os.link(fresh,output)
    return dict(r,workspace_id=rid,allocated=False,owner_lifecycle='same workspace; explicit workspace-stop or existing watchdog',output_bytes=output.stat().st_size)
