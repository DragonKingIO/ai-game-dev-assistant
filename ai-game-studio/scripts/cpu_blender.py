"""Measure pinned Linux Blender restoration and relaunch on one fresh CPU instance."""
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import time
import zipfile

SCENE_SHA = "361e594b97213f3f8a152563f0820bc315c7ffb346c20cde6a1a900338577f2b"
SCENE_SIZE = 458896
FIXTURE_CHECK = "import bpy\nassert bpy.context.scene['studio_cache_fixture'] == 913\n"
RESTORE = """import bpy, os
assert bpy.context.scene.camera is not None
bpy.context.scene['restored_from_prior_vm'] = True
bpy.ops.wm.save_as_mainfile(filepath=os.environ['STUDIO_CACHE_SCENE'], compress=False)
"""
CREATE = """import bpy, os
bpy.context.scene['studio_cache_fixture'] = 913
bpy.ops.wm.save_as_mainfile(filepath=os.environ['STUDIO_CACHE_SCENE'], compress=False)
"""
OPEN = """import bpy
assert bpy.context.scene.camera is not None
assert bpy.app.version[:3] == (4,3,2)
print('STUDIO_REOPENED')
"""


def scene_record(payload):
    import transfer_worker
    selected = payload.startswith("{")
    record = json.loads(payload) if selected else dict(url=payload, size=SCENE_SIZE, sha256=SCENE_SHA)
    if transfer_worker.signed_target(record["url"])[0] != transfer_worker.ATTACHMENT_HOST:
        raise ValueError("Unexpected scene source")
    return record, selected


def bundle(destination):
    here = Path(__file__).resolve()
    with zipfile.ZipFile(destination,"x",zipfile.ZIP_DEFLATED) as z:
        z.write(here,"__main__.py")
        z.write(here.with_name("transfer_worker.py"),"transfer_worker.py")
        z.write(here.parents[1]/"modules/blender_render.py","blender_render.py")


def check(path):
    with zipfile.ZipFile(path) as z:
        if sum(i.file_size for i in z.infolist()) > 8 << 20:
            raise ValueError("Oversized Blender receipt")
        if z.namelist()==["failure.json"]:
            f=json.loads(z.read("failure.json"))
            raise ValueError(f"Blender cache failed at {f['stage']}: {f['error']}")
        if sorted(z.namelist())!=["fixture.blend","receipt.json"]:
            raise ValueError("Missing Blender fixture or receipt")
        result=json.loads(z.read("receipt.json"))
        scene=z.read("fixture.blend")
    if (not scene.startswith(b"BLENDER") or hashlib.sha256(scene).hexdigest()!=result["scene_sha256"]
            or result["backend"]!="headless-cpu" or result["system"]!=["Linux","x86_64"]
            or result["cache_reused"] is not True or result["reopened"] is not True):
        raise ValueError("Invalid Blender cache evidence")
    return result


def main():
    import blender_render
    from unittest.mock import patch
    output = Path(os.environ["STUDIO_OUTPUT"])
    stage = "cold_restore"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            first=root/"first"
            second=root/"second"
            first.mkdir()
            second.mkdir()
            scene=root/"fixture.blend"
            began=time.monotonic()
            if os.environ.get("STUDIO_BLENDER"):
                raise ValueError("Cache test requires the automatic pinned Linux runtime")
            with patch.object(blender_render, "urlopen", wraps=blender_render.urlopen) as fetch:
                a=blender_render.blender_binary(first)
                if not fetch.called:
                    raise ValueError("Expected a fresh cache with an official distribution download")
            cold=time.monotonic()-began
            identity=a.stat()
            stage="save_scene"
            command=["--background","--factory-startup","--disable-autoexec","--python-exit-code","1"]
            began=time.monotonic()
            previous=os.environ.get("STUDIO_INPUT")
            edit=["--python-expr",CREATE]
            reopen = FIXTURE_CHECK + OPEN
            if previous:
                import transfer_worker
                stage="restore_private_scene"
                source = Path(previous)
                try:
                    payload = source.read_text().strip()
                finally:
                    source.unlink(missing_ok=True)
                record, selected = scene_record(payload)
                edit_expr = FIXTURE_CHECK + RESTORE
                if selected:
                    edit_expr = """import bpy, os
bpy.context.scene['studio_restore_input_sha256'] = os.environ['STUDIO_PARENT_DIGEST']
bpy.ops.wm.save_as_mainfile(filepath=os.environ['STUDIO_CACHE_SCENE'], compress=False)
"""
                if selected:
                    reopen = f"""import bpy
assert bpy.app.version[:3] == (4,3,2)
assert bpy.context.scene['studio_restore_input_sha256'] == {record["sha256"]!r}
print('STUDIO_REOPENED')
"""
                cache=root/"scene-cache"
                pulled=time.monotonic()
                if transfer_worker.download(record,cache)!="committed":
                    raise ValueError("Expected cold scene restore")
                restore_seconds=time.monotonic()-pulled
                original=root/"from-prior-instance.blend"
                os.link(cache/record["sha256"], original)
                edit=[str(original),"--python-expr",edit_expr]
                stage="edit_prior_scene"
            subprocess.run([str(a),*command,*edit],check=True,timeout=90,
                           env=dict(os.environ,STUDIO_CACHE_SCENE=str(scene), STUDIO_PARENT_DIGEST=record["sha256"] if previous else ""),stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
            save=time.monotonic()-began
            stage="warm_restore"
            began=time.monotonic()
            with patch.object(blender_render, "urlopen", side_effect=ValueError("Unexpected warm download")):
                b=blender_render.blender_binary(second)
            warm=time.monotonic()-began
            newer=b.stat()
            if (identity.st_dev,identity.st_ino,identity.st_mtime_ns)!=(newer.st_dev,newer.st_ino,newer.st_mtime_ns):
                raise ValueError("Installed executable changed between launches")
            stage="reopen_scene"
            began=time.monotonic()
            proc=subprocess.run([str(b),*command,str(scene),"--python-expr",reopen+("\nassert bpy.context.scene['restored_from_prior_vm']" if previous and not selected else "")],check=True,timeout=90,
                                stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
            if b"STUDIO_REOPENED" not in proc.stdout:
                raise ValueError("Blender failed to reopen saved fixture")
            result=dict(system=[platform.system(),platform.machine()],backend="headless-cpu",cache_reused=True,
                        reopened=True,cold_restore_s=cold,warm_restore_s=warm,save_s=save,reopen_s=time.monotonic()-began,
                        scene_sha256=hashlib.sha256(scene.read_bytes()).hexdigest())
            if previous:
                result.update(parent_sha256=record["sha256"], scene_restore_s=restore_seconds)
            with zipfile.ZipFile(output,"x",zipfile.ZIP_DEFLATED) as z:
                z.write(scene,"fixture.blend")
                z.writestr("receipt.json",json.dumps(result))
    except Exception as exc:
        if output.exists():raise
        error=str(exc)
        if "://" in error or len(error)>150: error=type(exc).__name__
        with zipfile.ZipFile(output,"x") as z:
            z.writestr("failure.json",json.dumps(dict(stage=stage,error=error)))

if __name__=="__main__":
    main()
