#!/usr/bin/env python3
"""Single CLI for offline asset work and managed Colab jobs."""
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
import argparse
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

from asset_format import LIMIT, digest, inspect_glb, restore

ROOT = Path(__file__).resolve().parents[1]
VERSION = (ROOT / "VERSION").read_text().strip()



def output(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False))


def inventory():
    entries = json.loads((ROOT / "references/catalog.json").read_text())
    return entries


def normalized(text):
    return text.strip().casefold().replace("_", "-")


def plan(text):
    entries = inventory()
    request = normalized(text)
    exact = [e for e in entries if normalized(e["id"]) == request]
    if exact:
        return {"selection": exact[0], "allocated": False}

    # Match user-facing names and aliases. Return ties for the agent to resolve.
    aliases = {"asset-check": ["检查网格", "检查模型", "检查 glb", "glb 检查", "资产检查"]}
    candidates = []
    for e in entries:
        words = [e["id"], *e.get("aliases", []), *aliases.get(e["id"], [])]
        hits = [s for s in words if normalized(s) in request]
        if hits:
            candidates.append((max(len(s) for s in hits), e))
    candidates.sort(key=lambda pair: -pair[0])
    return {"candidates": [entry for _, entry in candidates], "allocated": False,
            "next": "选择匹配产物的模块 ID。" if candidates else "通过 capabilities 查看模块及输入格式；规划不会分配资源。"}


def doctor():
    cli = shutil.which("colab")
    version = None
    if cli:
        try:
            p = subprocess.run([cli, "version"], capture_output=True, text=True, timeout=10)
            if not p.returncode:
                version = p.stdout.strip()[:200]
        except (OSError, subprocess.TimeoutExpired):
            pass
    return {"version": VERSION, "python": sys.version.split()[0],
            "python_executable": sys.executable,
            "python_reexec_from": os.environ.get("STUDIO_PYGUARD_FROM"),
            "colab_cli_found": bool(cli), "colab_version": version,
            "clients_on_path": {n: bool(shutil.which(n)) for n in ("codex","agy","claude","gemini","cursor","opencode")},
            "authentication": "未探测；doctor 不打开浏览器或申请实例", "compute_units_requested": 0}


def publish(dest, data):
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.link(tmp, dest)  # Atomic no-clobber publication.
        finally:
            tmp.unlink(missing_ok=True)


def asset_task(args):
    source = Path(args.input)
    if args.command == "restore-file":
        data, record = restore(source)
        publish(args.output, data)
        return record
    with source.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    record = {"asset": inspect_glb(data), "bytes": len(data), "sha256": digest(data)}
    if args.command == "backup-file":
        import io
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("asset.glb", data)
            archive.writestr("manifest.json", json.dumps(record, sort_keys=True))
        buffer.seek(0)
        restored, _ = restore(buffer)
        if restored != data:
            raise ValueError("backup round-trip differs")
        publish(args.output, buffer.getvalue())
    return record


def dispatch(args):
    command = args.command
    if command == "account-enroll":
        import account_enroll
        return account_enroll.run(args)
    if command == "account-read":
        import account_read
        return account_read.run(args)
    if command == "account-list":
        import account_read
        return account_read.list_registered(args)
    if command == "profiles":
        import profiles
        return profiles.run(args)
    if command == "sculta":
        import sculta_cli
        return sculta_cli.run(args, publish)
    if command == "auto-rig":
        import rig_cli
        return rig_cli.run(args)
    if command == "kokoro":
        sys.path.insert(0, str(ROOT / "modules"))
        from kokoro import synthesize
        if os.path.lexists(args.output):
            raise FileExistsError(args.output)
        return synthesize(args.input, args.model_dir, args.output)
    if command == "game-audio":
        sys.path.insert(0, str(ROOT / "modules"))
        from game_audio import render
        if os.path.lexists(args.output):
            raise FileExistsError(args.output)
        if args.output.suffix.lower() != ".wav" or not 0 <= args.seed <= 2**32 - 1:
            raise ValueError("Choose a new .wav path and a seed from 0 to 4294967295")
        wav, receipt = render(args.preset, args.seed)
        publish(args.output, wav)
        return dict(receipt, bytes=len(wav), sha256=digest(wav), compute_units_requested=0)
    if command == "upscale":
        sys.path.insert(0, str(ROOT / "modules"))
        from upscale import upscale
        return dict(upscale(args.input, args.weights, args.output), compute_units_requested=0)
    if command == "blender-fixture":
        import blender_fixture
        return blender_fixture.run(args.output)
    if command == "blender-pbr":
        import blender_pbr
        return blender_pbr.run(args.input, args.albedo, args.output)
    if command == "exchange-file":
        import exchange_file
        return exchange_file.run(args.input, args.output, args.format)
    if command == "engine-build":
        source = args.input.resolve(strict=True)
        dest = args.output.absolute()
        if os.path.lexists(dest):
            raise FileExistsError(dest)
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            result = Path(tmp) / "result.zip"
            subprocess.run([sys.executable, "-B", str(ROOT / "modules/game_build.py")],
                           env=dict(os.environ, STUDIO_INPUT=str(source), STUDIO_OUTPUT=str(result)),
                           stdin=subprocess.DEVNULL, stdout=sys.stderr, check=True)
            os.link(result, dest)
        return {"output": str(dest), "bytes": dest.stat().st_size}
    if command == "wechat-build":
        sys.path.insert(0, str(ROOT / "modules"))
        from wechat_ci import run
        return run(args.sdk, args.input, args.output_dir)
    if command == "cocos-web":
        sys.path.insert(0, str(ROOT / "modules"))
        from game_build import unpack
        output_path = args.output.absolute()
        with tempfile.TemporaryDirectory(dir=output_path.parent) as tmp:
            site = Path(tmp) / "site"
            site.mkdir()
            unpack(args.input, site)
            if not (site / "index.html").is_file() or (site / "runtime").exists():
                raise ValueError("Expected index.html at ZIP root and a free runtime directory")
            subprocess.run(["node", str(ROOT / "modules/cocos_web.cjs"),
                            str(args.engine.resolve(strict=True)), str(site / "runtime")], check=True)
            archive = shutil.make_archive(str(Path(tmp) / "result"), "zip", site)
            os.link(archive, output_path)
        return {"output": str(output_path), "target": "HTML5", "editor": False}
    if command == "h5-check":
        import h5_check
        return h5_check.run(args.project, args.evidence, args.timeout)
    if command == "taptap-convert":
        os.execv(sys.executable, [sys.executable, "-B", str(ROOT / "modules/taptap_convert.py"),
                                  "--input", args.input, "--output", args.output,
                                  "--extension", args.extension, "--version", args.product_version])
    if command == "archive-attempt":
        import archive_attempt
        return archive_attempt.archive(args.state, args.attempt_id, args.sha256)
    if command == "stage-object":
        extra = []
        if args.resource_registry is not None:
            extra.extend(["--resource-registry", str(args.resource_registry)])
        if args.scene_pin is not None:
            extra.extend(["--scene-pin", args.scene_pin])
        os.execv(sys.executable, [sys.executable, "-B", str(ROOT / "scripts/stage_object.py"),
                                 args.source, "--output", str(args.output), *extra])
    if command == "drive-auth":
        os.execv(sys.executable, [sys.executable, "-B", str(ROOT / "scripts/drive_oauth.py"), args.action])
    if command == "campaign":
        help_only = args.parameters in (["-h"], ["--help"])
        if args.campaign_action == "workspace-ue5":
            from ue_stage_control import configure_parser
            nested = argparse.ArgumentParser(prog="studio.py campaign workspace-ue5")
            configure_parser(nested)
            values = nested.parse_args(args.parameters)
            values.state = args.state.resolve()
            values.action = args.campaign_action
            import workspace_cli
            return workspace_cli.route(values)
        state = args.state.resolve(strict=not help_only)
        if not help_only and not (state / "campaign.json").is_file():
            raise ValueError("An existing cumulative campaign ledger is required")
        command_line = [sys.executable, "-B", str(ROOT / "scripts/campaign.py"),
                        "--state", str(state), args.campaign_action, *args.parameters]
        os.execv(sys.executable, command_line)
    if command == "doctor":
        return doctor()
    if command == "capabilities":
        return inventory()
    if command == "plan":
        return plan(args.task)
    if command in {"analyze-file", "backup-file", "restore-file"}:
        return asset_task(args)
    import job_service
    if command == "run":
        values = {"operation": args.operation}
        if args.profile:
            values["profile"] = args.profile
        if args.source_job_id:
            values["source_job_id"] = args.source_job_id
        return job_service.call("job_submit", values)
    if command == "tools":
        return job_service.tools_list()
    if command == "call":
        values = json.loads(args.arguments)
        if not isinstance(values, dict):
            raise ValueError("arguments must be a JSON object")
        return job_service.call(args.name, values)
    raise ValueError("Use tools and call to submit or manage a registered job")


def main():
    if sys.argv[1:2] == ["portable"]:
        from portable import main as portable_main
        return portable_main(sys.argv[2:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("portable", help="Provider-independent plugin contract and offline gates; try portable --help")
    from profiles import configure_parser
    configure_parser(sub.add_parser("profiles", help="Manage local owner preferences; authorization and balance are unverified"))
    from account_enroll import configure_parser as configure_enroll
    configure_enroll(sub.add_parser("account-enroll", help="Owner terminal: enroll a Colab account or reauthorize its pinned isolated slot"))
    account = sub.add_parser("account-read", help="Owner CLI: read a registered account")
    account_list = sub.add_parser("account-list", help="Owner CLI: verify registered Colab accounts and read their balances")
    for command in (account, account_list):
        command.add_argument("--state-dir", type=Path, required=True)
        command.add_argument("--python", type=Path, required=True, help="Colab CLI Python executable")
    account.add_argument("alias")
    account.add_argument("--pin-first", action="store_true")
    for cmd in ("doctor","capabilities","tools"):
        sub.add_parser(cmd)
    import rig_cli
    import sculta_cli
    sculta_cli.configure(sub.add_parser("sculta", help="Build a validated GLB from Sculta-Pipe (CPU)"))
    rig_cli.configure(sub.add_parser("auto-rig", help="Bind a GLB, retarget an action, or create Rigify controls"))
    sub.add_parser("plan").add_argument("task")
    fixture = sub.add_parser("blender-fixture", help="Bake and verify the fixed Blender QA asset in background")
    fixture.add_argument("output", type=Path, help="New ZIP with scene, texture, LODs and receipt")
    pbr = sub.add_parser("blender-pbr", help="Bake and verify the fixed PBR beacon with its rigid scan animation")
    pbr.add_argument("--input", type=Path, required=True, help="Trusted beacon .blend file")
    pbr.add_argument("--albedo", type=Path, required=True, help="Original beacon albedo PNG")
    pbr.add_argument("output", type=Path, help="New ZIP with the GLB, atlas, preview frames and receipt")
    exchange = sub.add_parser("exchange-file", help="Owner CLI: convert and re-import a trusted GLB using background Blender")
    exchange.add_argument("input", type=Path)
    exchange.add_argument("output", type=Path, help="New ZIP for converted model, associated files and receipt")
    exchange.add_argument("--format", choices=("glb", "fbx", "gltf"), required=True)
    for cmd in ("analyze-file","backup-file","restore-file"):
        p = sub.add_parser(cmd)
        p.add_argument("input")
        if cmd != "analyze-file":
            p.add_argument("output")
    voice = sub.add_parser("kokoro", help="Synthesize phonemes using a staged Kokoro model on CPU")
    for name in ("input", "model-dir", "output"):
        voice.add_argument("--" + name, type=Path, required=True)
    audio = sub.add_parser("game-audio", help="Render a procedural game sound or music loop to WAV on local CPU")
    audio.add_argument("--preset", required=True, metavar="NAME",
                       help="ui-click, pickup, deny, footstep, impact, whoosh, puzzle-loop")
    audio.add_argument("--seed", type=int, default=0, help="Variation seed for noise-based effects")
    audio.add_argument("--output", type=Path, required=True, help="New WAV file")
    upscale = sub.add_parser("upscale", help="Owner CLI: run fixed Real-ESRGAN 4x on a trusted local image using CPU")
    for name in ("input", "weights", "output"):
        upscale.add_argument("--" + name, type=Path, required=True)
    h5 = sub.add_parser("h5-check", help="Run a trusted local H5 project build and test using installed npm dependencies")
    h5.add_argument("--project", type=Path, required=True)
    h5.add_argument("--evidence", type=Path, required=True, help="New folder for logs and artifact hashes")
    h5.add_argument("--timeout", type=int, default=300)
    engine = sub.add_parser("engine-build", help="Owner CLI: build a trusted Godot or LayaAir project ZIP")
    engine.add_argument("input", type=Path)
    engine.add_argument("output", type=Path, help="New archive for exported files")
    wechat = sub.add_parser("wechat-build", help="Compile a trusted WeChat game ZIP offline with miniprogram-ci")
    for flag in ("--sdk", "--input", "--output-dir"):
        wechat.add_argument(flag, type=Path, required=True)
    cocos = sub.add_parser("cocos-web", help="Build a trusted static Web fixture with the Creator 3.8.8 runtime")
    for flag in ("--engine", "--input", "--output"):
        cocos.add_argument(flag, type=Path, required=True)
    tap = sub.add_parser("taptap-convert", help="Convert a trusted WeChat build using an installed TapTap extension")
    for name in ("input", "output", "extension", "product-version"):
        tap.add_argument("--" + name, required=True)
    archive = sub.add_parser("archive-attempt", help="Share an owner-selected completed campaign delivery by job ID")
    archive.add_argument("--state", required=True, type=Path)
    archive.add_argument("--sha256")
    archive.add_argument("attempt_id")
    issuer = sub.add_parser("stage-object", help="Owner-only short-lived object ticket staging")
    issuer.add_argument("source", choices=["private-tools", "private-blender-scene", "registered-blender-scene", "public-sdxl"])
    issuer.add_argument("--resource-registry", type=Path)
    issuer.add_argument("--scene-pin")
    issuer.add_argument("--output", type=Path, required=True)
    sub.add_parser("drive-auth", help="Mac owner-only Drive OAuth").add_argument(
        "action", choices=["status", "authorize", "verify"])
    campaign = sub.add_parser("campaign", help="Use an existing local owner's cumulative Colab ledger")
    campaign.add_argument("--state", required=True, type=Path)
    campaign.add_argument("campaign_action", choices=["status", "run", "resume", "retry-blocked", "extend-budget", "authorize-account-balance",
                          "workspace-plan", "workspace-start", "workspace-status", "workspace-drive-confirm", "workspace-exec", "workspace-fetch",
                          "workspace-stop", "workspace-stage", "workspace-blender", "workspace-ue5", "workspace-benchmark"])
    campaign.add_argument("parameters", nargs=argparse.REMAINDER)
    run = sub.add_parser("run", help="Submit a registered job and return its ID")
    run.add_argument("operation", choices=["fixture", "inspect", "backup", "restore", "cloud"])
    run.add_argument("--profile", help="Owner-registered cloud profile name")
    run.add_argument("--source-job-id", help="Completed input job")
    remote = sub.add_parser("call", help="Call a shared job service tool")
    remote.add_argument("name")
    remote.add_argument("arguments", nargs="?", default="{}", help="JSON object")
    try:
        result=dispatch(parser.parse_args())
        if result is not None:
            output(result)
            if isinstance(result, dict) and result.get("ok") is False:
                return 1
    except (ValueError, OSError, KeyError, TypeError, IndexError, struct.error, zipfile.BadZipFile) as exc:
        print(json.dumps({"error":str(exc)},ensure_ascii=False),file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
