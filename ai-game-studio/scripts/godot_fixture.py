"""Run only the fixed Godot CPU fixture using a supplied official Linux editor ZIP."""
import argparse
import json
import os
from pathlib import Path
import platform
import resource
import shutil
import signal
import stat
import subprocess
import tempfile
import time
import zipfile

from godot_receipt import (EDITOR_BYTES, EDITOR_SHA, LIMITS, LINUX_TEMPLATE_BYTES, LINUX_TEMPLATE_SHA,
                           NATIVE_LIMITS,
                           TEMPLATE_BYTES, TEMPLATE_SHA, linux_x86_64_elf, require, sha)

BINARY = "Godot_v4.7.2-stable_linux.x86_64"
PROJECT = {
    "project.godot": '''config_version=5
[application]
config/name="CPU fixture"
run/main_scene="res://Main.tscn"
[editor_plugins]
enabled=PackedStringArray("res://addons/fixture/plugin.cfg")
[rendering]
renderer/rendering_method="gl_compatibility"
''',
    "export_presets.cfg": '''[preset.0]
name="Linux"
platform="Linux"
runnable=true
export_filter="all_resources"
include_filter=""
exclude_filter="addons/*"
export_path=""
[preset.0.options]
binary_format/architecture="x86_64"
''',
    "triangle.obj": "o Triangle\nv 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n",
    "Main.tscn": '''[gd_scene load_steps=2 format=3]
[ext_resource type="Script" path="res://probe.gd" id="1"]
[node name="Fixture" type="Node3D"]
script = ExtResource("1")
''',
    "probe.gd": '''extends Node3D
func _ready() -> void:
    var node := get_node_or_null("EditedTriangle") as MeshInstance3D
    var args := OS.get_cmdline_user_args()
    if node == null or node.mesh == null or node.mesh.get_surface_count() != 1 or args.size() != 1:
        get_tree().quit(2)
        return
    var vertices = node.mesh.surface_get_arrays(0)[Mesh.ARRAY_VERTEX]
    if vertices.size() != 3:
        get_tree().quit(3)
        return
    print("STUDIO_RUN %s vertices=3" % args[0])
    get_tree().quit(0)
''',
    "addons/fixture/plugin.cfg": '''[plugin]
name="CPU fixture edit"
description="Save one imported triangle"
author="Fixture"
version="1"
script="editor.gd"
''',
    "addons/fixture/editor.gd": '''@tool
extends EditorPlugin
func _enter_tree() -> void:
    if OS.get_environment("STUDIO_EDIT_FIXTURE") == "1":
        call_deferred("edit_once")

func edit_once() -> void:
    for attempt in range(300):
        var root := EditorInterface.get_edited_scene_root()
        if root != null and root.scene_file_path == "res://Main.tscn":
            var mesh := load("res://triangle.obj") as ArrayMesh
            if mesh == null or mesh.get_surface_count() != 1 or root.has_node("EditedTriangle"):
                get_tree().quit(4)
                return
            var n := MeshInstance3D.new()
            n.name = "EditedTriangle"
            n.mesh = mesh
            root.add_child(n)
            n.owner = root
            # ResourceSaver persists the edited scene without requesting a viewport thumbnail.
            var scene := PackedScene.new()
            if scene.pack(root) != OK or ResourceSaver.save(scene, root.scene_file_path) != OK:
                get_tree().quit(5)
                return
            print("STUDIO_EDIT saved=1 surfaces=1")
            get_tree().quit(0)
            return
        await get_tree().create_timer(0.1).timeout
    get_tree().quit(6)
''',
}


def install_editor(archive, directory):
    fd = os.open(archive, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_size == EDITOR_BYTES, "unexpected editor ZIP size")
        # Pin the exact bytes being extracted even if the input path changes.
        snapshot = directory / "editor.zip"
        with snapshot.open("xb") as dst:
            shutil.copyfileobj(src, dst, 1 << 20)
        import hashlib
        digest = hashlib.sha256()
        with snapshot.open("rb") as inp:
            for block in iter(lambda: inp.read(1 << 20), b""):
                digest.update(block)
        require(digest.hexdigest() == EDITOR_SHA, "incorrect official editor ZIP")
    editor = directory / BINARY
    with zipfile.ZipFile(snapshot) as z:
        member = z.getinfo(BINARY)
        require(0 < member.file_size <= 400 << 20, "unexpected editor size")
        with z.open(member) as src, editor.open("xb") as dst:
            shutil.copyfileobj(src, dst)
    snapshot.unlink()
    with editor.open("rb") as src:
        header = src.read(20)
    require(header[:6] == b"\x7fELF\x02\x01" and header[18:20] == b"\x3e\x00", "expected x86_64 ELF")
    editor.chmod(0o700)
    return editor


def install_template(archive, directory):
    dest = directory / "linux_release.x86_64"
    with zipfile.ZipFile(archive) as bundle:
        name = "templates/linux_release.x86_64"
        matches = [entry for entry in bundle.infolist() if entry.filename == name]
        require(len(matches) == 1 and matches[0].file_size == LINUX_TEMPLATE_BYTES,
                "unexpected Linux release template")
        with bundle.open(matches[0]) as stream, dest.open("xb") as out:
            shutil.copyfileobj(stream, out, 1 << 20)
    with dest.open("rb") as stream:
        require(linux_x86_64_elf(stream.read(64)), "expected Linux x86_64 export template")
    dest.chmod(0o700)
    return dest


def child_limits(native=False):
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    maximum = (96 if native else 16) << 20
    resource.setrlimit(resource.RLIMIT_FSIZE, (maximum, maximum))


def run(archive, output, *, templates=None, member_template=None, downloads=None):
    native = templates is not None or member_template is not None
    limits = NATIVE_LIMITS if native else LIMITS
    require(platform.system() == "Linux" and platform.machine() == "x86_64", "Linux x86_64 required")
    require(not os.path.lexists(output), "result path already exists")
    with tempfile.TemporaryDirectory(dir=output.absolute().parent) as temp:
        work = Path(temp)
        editor = install_editor(archive, work)
        project, empty = work / "project", work / "empty"
        empty.mkdir()
        for name, content in PROJECT.items():
            if name == "export_presets.cfg" and native:
                template = member_template or install_template(templates, work)
                content += f'custom_template/release="{template}"\nbinary_format/embed_pck=false\n'
            path = project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        env = dict(HOME=str(work), PATH="/usr/bin:/bin", LANG="C.UTF-8", GODOT_SILENCE_ROOT_WARNING="1")
        stages = {}

        def stage(name, args, cwd=project, edit=False, binary=editor):
            log = work / (name + ".log")
            start = time.monotonic()
            with log.open("xb") as stream:
                proc = subprocess.Popen([str(binary), *args], cwd=cwd, env=dict(env, STUDIO_EDIT_FIXTURE=str(int(edit))),
                                        stdin=subprocess.DEVNULL, stdout=stream, stderr=subprocess.STDOUT,
                                        start_new_session=True, preexec_fn=lambda: child_limits(native))
                try:
                    code = proc.wait(timeout=60)
                finally:
                    if proc.poll() is None:
                        os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait()
            if code or log.stat().st_size > limits[log.name]:
                with log.open("rb") as failure:
                    failure.seek(max(0, log.stat().st_size-8192))
                    tail = failure.read(8192).decode("utf-8", errors="replace")
                raise ValueError(name + " failed: " + tail)
            stages[name] = dict(exit=code, elapsed_ms=round((time.monotonic()-start)*1000))

        stage("version", ["--version"])
        stage("import", ["--headless", "--import"])
        stage("edit", ["--headless", "--editor", "res://Main.tscn"], edit=True)
        stage("source", ["--headless", "--", "source"])
        pack = work / "fixture.pck"
        stage("export", ["--headless", "--export-pack", "Linux", str(pack)])
        stage("packed", ["--headless", "--main-pack", str(pack), "--", "packed"], cwd=empty)
        extra = {}
        if native:
            standalone = work / "standalone"
            standalone.mkdir()
            binary = standalone / "fixture.x86_64"
            stage("native_export", ["--headless", "--export-release", "Linux", str(binary)])
            require(binary.is_file() and os.access(binary, os.X_OK), "missing executable export")
            stage("native_run", ["--headless", "--", "standalone"], cwd=empty, binary=binary)
            extra = {"standalone/fixture.x86_64": binary, "standalone/fixture.pck": binary.with_suffix(".pck")}
        files = {**{s+".log": work/(s+".log") for s in stages}, "fixture.pck": pack,
                 "Main.tscn": project/"Main.tscn", **extra}
        artifacts = {}
        result = work / "result.zip"
        with zipfile.ZipFile(result, "x") as z:
            for name, path in files.items():
                require(0 < path.stat().st_size <= limits[name], name+" exceeds artifact bounds")
                data = path.read_bytes()
                if name == "standalone/fixture.x86_64":
                    entry = zipfile.ZipInfo(name)
                    entry.create_system = 3
                    entry.external_attr = 0o100755 << 16
                    z.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)
                else:
                    z.writestr(name, data)
                artifacts[name] = dict(bytes=len(data), sha256=sha(data))
            receipt = dict(fixture="godot-linux-native-v1" if native else "godot-linux-cpu-v1", platform="Linux/x86_64",
                           editor_bytes=EDITOR_BYTES, editor_sha256=EDITOR_SHA, stages=stages, artifacts=artifacts)
            if native:
                receipt.update(template_sha256=LINUX_TEMPLATE_SHA if member_template else TEMPLATE_SHA,
                               template_bytes=LINUX_TEMPLATE_BYTES if member_template else TEMPLATE_BYTES,
                               downloads=downloads)
            z.writestr("receipt.json", json.dumps(receipt))
        # Preserve bounded stage logs even when the owner-side validator rejects them.
        os.link(result, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--editor-zip", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    source = args.editor_zip or os.environ.get("STUDIO_INPUT")
    dest = args.output or os.environ.get("STUDIO_OUTPUT")
    if not source or not dest:
        parser.error("supply editor ZIP and output via flags or STUDIO_INPUT/STUDIO_OUTPUT")
    run(Path(source), Path(dest))
