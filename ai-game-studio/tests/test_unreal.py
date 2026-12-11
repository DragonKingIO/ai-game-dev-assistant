"""Offline contract tests. No UE installation, cloud, display, or listening socket."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

spec = importlib.util.spec_from_file_location("studio_unreal", Path(__file__).resolve().parents[1] / "unreal/job.py")
job = importlib.util.module_from_spec(spec)
spec.loader.exec_module(job)


def bundle(entries):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        for name, content in entries.items():
            z.writestr(name, content)
    data.seek(0)
    return data


class UnrealJobTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "state"
        self.engine = self.root / "ue"
        editor = self.engine / "Engine/Binaries/Linux/UnrealEditor"
        editor.parent.mkdir(parents=True)
        editor.touch(mode=0o755)
        version = self.engine / "Engine/Build/Build.version"
        version.parent.mkdir(parents=True)
        version.write_text('{"MajorVersion":5,"MinorVersion":8,"PatchVersion":4}')
        self.cfg = {"action": "restore", "uproject": "Car/Car.uproject"}
        self.payload = {"Car/Car.uproject": b'{"FileVersion":3}', "Car/Content/Garage.umap": b"example"}
        env = patch.dict(os.environ, STUDIO_UE_ENGINE=str(self.engine))
        env.start()
        self.addCleanup(env.stop)

    def execute(self, cfg, archive=None, inline=False):
        src = bundle({"job.json": json.dumps(cfg), **{"project/" + k: v for k, v in self.payload.items()}}) if inline else io.BytesIO(json.dumps(cfg).encode())
        out = io.BytesIO()
        job.perform(job.read_job(src), src, archive, None, out, self.state)
        out.seek(0)
        return zipfile.ZipFile(out)

    def test_restore_and_reuse_with_integrity(self):
        with self.execute(self.cfg, inline=True) as z:
            receipt = json.loads(z.read("report.json"))
            self.assertEqual(z.read("project/Car/Car.uproject"), self.payload["Car/Car.uproject"])
            self.assertEqual(receipt["artifacts"]["project/Car/Car.uproject"]["sha256"],
                             hashlib.sha256(self.payload["Car/Car.uproject"]).hexdigest())
        cfg = dict(self.cfg, snapshot=receipt["snapshot"])
        with self.execute(cfg) as z:
            self.assertEqual(receipt, json.loads(z.read("report.json")))
        (self.state / "snapshots" / receipt["snapshot"] / "Car/Car.uproject").write_text("{}")
        with self.assertRaisesRegex(ValueError, "Snapshot content"):
            self.execute(cfg)

    def test_round4_tar_manifest_and_wrong_hash(self):
        manifest = {"engine_zip_sha256": job.ENGINE_SHA, "files": {k: hashlib.sha256(v).hexdigest()
                                                                  for k, v in self.payload.items()}}
        def tar():
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode="w:gz") as archive:
                for name, data in (self.payload | {"manifest.json": json.dumps(manifest).encode()}).items():
                    item = tarfile.TarInfo(name)
                    item.size = len(data)
                    archive.addfile(item, io.BytesIO(data))
            return stream
        src = tar()
        cfg = dict(self.cfg, project_archive="vault/project.tgz", project_sha256=job.digest(src))
        with self.execute(cfg, src) as z:
            self.assertIn("project/manifest.json", z.namelist())
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            self.execute(dict(cfg, project_sha256="0"*64), src)
        manifest["files"].pop("Car/Content/Garage.umap")
        src = tar()
        with self.assertRaisesRegex(ValueError, "manifest mismatch"):
            self.execute(dict(cfg, project_sha256=job.digest(src)), src)

    def test_input_and_zip_boundaries(self):
        for name in ("../file", "/elsewhere", "a//b", "x/../file", "a\\b"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                job.relative(name)
        link = zipfile.ZipInfo("project/symlink")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        with self.assertRaisesRegex(ValueError, "member type"):
            job.unpack(bundle({link: "/outside"}), self.root, bundle=True)
        for cfg in (dict(self.cfg, action="other"), dict(self.cfg, project_archive="backup.tgz"),
                    dict(self.cfg, action="render", map="/Game/Map -NullRHI"),
                    {"action": "mcp", "url": "http://example.invalid"}, {"action": "mcp", "tool": "arbitrary"}):
            with self.subTest(cfg=cfg), self.assertRaises(ValueError):
                job.read_job(io.BytesIO(json.dumps(cfg).encode()))

    def test_native_build_and_package_commands_and_payload(self):
        commands = []
        def simulate(args, env, cwd, log, timeout):
            commands.append([str(a) for a in args])
            with log.open("a") as stream:
                stream.write(args[0].name + " fixture\n")
            self.assertIn("<bAllowUBAExecutor>false", (Path(env["HOME"]) /
                          ".config/Unreal Engine/UnrealBuildTool/BuildConfiguration.xml").read_text())
            if args[0].name == "Build.sh":
                folder = cwd / "Binaries/Linux"
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "libUnrealEditor-Car.so").write_bytes(b"\x7fELFexample")
            if args[0].name == "RunUAT.sh":
                package = Path(next(s.split("=", 1)[1] for s in args[1:] if s.startswith("-archivedirectory=")))
                package.mkdir()
                (package / "Car").write_bytes(b"\x7fELFgame")
                (package / "content.pak").write_bytes(b"cooked")
        self.payload["Car/Source/Car.Target.cs"] = b"// fixture"
        with patch.object(job, "run", side_effect=simulate):
            with self.execute(dict(self.cfg, action="compile"), inline=True) as z:
                self.assertIn("Binaries/Linux/libUnrealEditor-Car.so", z.namelist())
            with self.execute(dict(self.cfg, action="package", map="/Game/Garage"), inline=True) as z:
                self.assertIn("package/content.pak", z.namelist())
                self.assertIn(b"RunUAT.sh fixture", z.read("logs/package.log"))
        ubt = [c for c in commands if c[0].endswith("Build.sh")]
        self.assertEqual([c[1] for c in ubt], ["CarEditor", "CarEditor", "Car"])
        self.assertTrue(all("-NoUBA" in c and "-MaxParallelActions=3" in c for c in ubt))
        self.assertIn("-skipbuild", commands[-1])
        self.assertIn("-cook", commands[-1])

    def test_incremental_compile_reuses_intermediate_and_checks_ubt_evidence(self):
        source_name = "Source/Car/Car.cpp"
        original = b"int fixture = 1;\n"
        self.payload["Car/" + source_name] = original
        cfg = dict(self.cfg, action="compile", incremental_source=source_name)
        calls = []
        force_rebuild = False

        def simulate(args, env, cwd, log, timeout):
            source = cwd / source_name
            intermediate = cwd / "Intermediate/marker"
            product = cwd / "Binaries/Linux/libUnrealEditor-Car.so"
            if log.name == "cold.log":
                self.assertFalse(intermediate.exists())
                intermediate.parent.mkdir()
                intermediate.write_text("cold")
                product.parent.mkdir(parents=True)
                product.write_bytes(b"\x7fELFfixture")
                log.write_text("[1/3] Compile [Linux] SharedPCH.h\n[2/3] Compile [Linux] Car.cpp\n[3/3] Link Car.so\n")
            else:
                self.assertEqual(intermediate.read_text(), "cold")
                if log.name == "unchanged.log" and not force_rebuild:
                    log.write_text("Target is up to date\n")
                else:
                    log.write_text("[1/2] Compile Car.cpp [NoUba]\n[2/2] Link Car.so\n")
            self.assertEqual(source.read_bytes() == original, log.name != "edited.log")
            calls.append((args, cwd))

        # Use a real immutable restore snapshot as the source of the disposable build.
        with self.execute(self.cfg, inline=True) as z:
            snapshot = json.loads(z.read("report.json"))["snapshot"]
        cfg["snapshot"] = snapshot
        with patch.object(job, "check_sdk"), patch.object(job, "run", side_effect=simulate):
            with self.execute(cfg) as z:
                report = json.loads(z.read("report.json"))
                stages = report["incremental"]["stages"]
                self.assertEqual([stages[k]["compile_actions"] for k in ("cold", "unchanged", "edited")], [2, 0, 1])
                self.assertEqual(stages["edited"]["link_actions"], 1)
                for phase in ("cold", "unchanged", "edited"):
                    name = f"logs/{phase}.log"
                    self.assertEqual(report["artifacts"][name]["sha256"], hashlib.sha256(z.read(name)).hexdigest())
            self.assertEqual(len(calls), 3)
            self.assertTrue(all(item == calls[0] for item in calls))
            self.assertEqual((self.state / "snapshots" / snapshot / "Car" / source_name).read_bytes(), original)
            force_rebuild = True
            with self.assertRaisesRegex(RuntimeError, "incremental recompile"):
                self.execute(cfg)
        with self.assertRaisesRegex(ValueError, "source under Source"):
            self.execute(dict(cfg, incremental_source="Content/Car.cpp"))

    def test_render_evidence_gate(self):
        import struct
        import zlib
        def chunk(typ, data):
            return struct.pack(">I", len(data)) + typ + data + struct.pack(">I", zlib.crc32(typ+data))
        header = chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0))
        png = b"\x89PNG\r\n\x1a\n" + header + chunk(b"IDAT", zlib.compress(bytes(64*(1+64*3)))) + chunk(b"IEND", b"")
        device = "NVIDIA fixture"
        verify_mcp = False
        def simulate(args, env, cwd, log, timeout, ready):
            self.assertIn("-RenderOffScreen", args)
            self.assertIn("-vulkan", args)
            self.assertEqual("-ModelContextProtocolStartServer" in args, verify_mcp)
            hook = (cwd / "Content/Python/init_unreal.py").read_text()
            compile(hook, "<init>", "exec")
            self.assertIn("take_high_res_screenshot", hook)
            path = log.parent / "frame.png"
            path.write_bytes(png[:-1])
            self.assertFalse(ready())
            path.write_bytes(png)
            log.write_text("LogVulkanRHI: Creating Vulkan Device using VkPhysicalDevice 0\n"
                           "LogVulkanRHI: Display: - DeviceName: " + device + "\n")
            if verify_mcp:
                self.assertFalse(ready())
                with log.open("a") as stream:
                    stream.write("LogHttpListener: Created new HttpListener on 127.0.0.1:8000\n")
            self.assertTrue(ready())
        cfg = dict(self.cfg, action="render", map="/Game/Garage", width=64, height=64)
        with patch.object(job, "graphics_env"), patch.object(job, "run", side_effect=simulate):
            with self.execute(cfg, inline=True) as z:
                self.assertEqual(z.read("frame.png"), png)
                report = json.loads(z.read("report.json"))
                self.assertGreaterEqual(report["engine_prepare_s"], 0)
                self.assertGreaterEqual(report["launch_to_frame_s"], 0)
                log = z.read("logs/render.log")
                self.assertIn(device.encode(), log)
                self.assertEqual(report["artifacts"]["logs/render.log"]["sha256"], hashlib.sha256(log).hexdigest())
            device = "llvmpipe fixture"
            with self.assertRaisesRegex(RuntimeError, "NVIDIA Vulkan"):
                self.execute(cfg, inline=True)
            device = "NVIDIA fixture"
            verify_mcp = True
            response = {"tool": "list_toolsets", "result": {"content": [{"type": "text", "text": "toolsets"}]}}
            with patch.object(job, "mcp_call", return_value=response) as mcp:
                with self.execute(dict(cfg, verify_mcp=True), inline=True) as z:
                    self.assertEqual(json.loads(z.read("report.json"))["mcp"], response)
                mcp.assert_called_once_with({"tool": "list_toolsets"})

    def test_mcp_loopback_session_and_sse(self):
        seen = []
        class Reply(io.BytesIO):
            status = 200
            def getheader(self, name, default=None):
                return {"Mcp-Session-Id": "fixture", "Content-Type": "text/event-stream"}.get(name, default)
        class Connection:
            def __init__(own, host, port, timeout):
                self.assertEqual((host, port), ("127.0.0.1", 8000))
            def request(own, method, path, body=None, headers=None):
                self.assertEqual(path, "/mcp")
                payload = json.loads(body) if body else {}
                rpc = payload.get("method", method)
                if seen:
                    self.assertEqual(headers["Mcp-Session-Id"], "fixture")
                seen.append(rpc)
                result = {"initialize": {"protocolVersion": "2025-11-25"},
                          "tools/list": {"tools": [{"name": "list_toolsets"}]},
                          "tools/call": {"content": []}}.get(rpc, {})
                own.reply = Reply(b"event: message\ndata: " + json.dumps(
                    {"id": payload.get("id"), "result": result}).encode() + b"\n\n")
            def getresponse(own):
                return own.reply
            def close(own):
                pass
        with patch.object(job.http.client, "HTTPConnection", Connection), self.execute({"action": "mcp"}) as z:
            self.assertEqual(json.loads(z.read("report.json"))["result"], {"content": []})
        self.assertEqual(seen, ["initialize", "notifications/initialized", "tools/list", "tools/call", "DELETE"])

    def test_output_failure_is_a_single_zip(self):
        src, dst = self.root / "input", self.root / "output"
        src.write_text('{"action":"typo"}')
        with patch.dict(os.environ, STUDIO_INPUT=str(src), STUDIO_OUTPUT=str(dst)):
            self.assertNotEqual(job.main(), 0)
        with zipfile.ZipFile(dst) as z:
            self.assertEqual(z.namelist(), ["report.json"])
            self.assertFalse(json.loads(z.read("report.json"))["ok"])


if __name__ == "__main__":
    unittest.main()
