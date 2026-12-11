"""Exercise the public installer command with two independent fake install roots."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLIENTS = ("antigravity", "codex", "claude", "gemini", "cursor", "opencode", "copilot")


class InstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name) / "game project"
        self.project.mkdir()

    def command(self, action, *clients, scope="--project", source=ROOT):
        args = [sys.executable, "-B", str(ROOT / "install.py"), action,
                scope, str(self.project), "--source", str(source)]
        for client in clients:
            args.extend(["--client", client])
        return args

    def invoke(self, action, *clients, success=True, **kwargs):
        run = subprocess.run(self.command(action, *clients, **kwargs), capture_output=True, text=True)
        self.assertEqual(run.returncode, 0 if success else 1, run.stderr + run.stdout)
        return json.loads(run.stdout) if success else run.stderr

    def test_lifecycle(self):
        for flag, paths in [
            ("--project", [".agents", ".claude", ".gemini", ".cursor", ".opencode", ".github"]),
            ("--home", [".gemini/config", ".agents", ".claude", ".gemini", ".cursor", ".config/opencode", ".copilot"]),
        ]:
            with self.subTest(flag=flag):
                self.assertEqual(self.invoke("install", "all", scope=flag), dict.fromkeys(CLIENTS, "install"))
                self.assertEqual(self.invoke("install", "all", scope=flag), dict.fromkeys(CLIENTS, "unchanged"))
                links = [self.project / path / "skills/ai-game-studio" for path in paths]
                for link in links:
                    self.assertFalse(os.path.isabs(os.readlink(link)))
                    self.assertEqual(link.resolve(), ROOT)
                self.invoke("uninstall", "all", scope=flag)
                self.assertTrue(all(not os.path.lexists(link) for link in links))
                self.assertEqual(self.invoke("uninstall", "all", scope=flag), dict.fromkeys(CLIENTS, "unmanaged"))

    def test_mixed_status_and_upgrade(self):
        self.invoke("install", "claude")
        self.assertEqual(self.invoke("install", "codex", "claude"), {"codex": "install", "claude": "unchanged"})
        source = self.project.parent / "new skill"
        (source / "scripts").mkdir(parents=True)
        for name in ("SKILL.md", "scripts/studio.py", "scripts/mcp_server.py"):
            (source / name).touch()
        self.invoke("install", "claude", source=source, success=False)
        self.invoke("upgrade", "claude", source=source)
        self.assertEqual((self.project / ".claude/skills/ai-game-studio").resolve(), source.resolve())

    def test_batch_conflict_and_foreign_links(self):
        foreign = self.project / ".claude/skills/ai-game-studio"
        foreign.parent.mkdir(parents=True)
        foreign.symlink_to("missing")
        self.invoke("install", "codex", "claude", success=False)
        self.assertFalse((self.project / ".agents").exists())
        self.assertEqual(os.readlink(foreign), "missing")
        self.assertEqual(self.invoke("uninstall", "claude"), {"claude": "unmanaged"})

    def test_replaced_link_and_redirected_directory(self):
        self.invoke("install", "claude")
        link = self.project / ".claude/skills/ai-game-studio"
        link.unlink()
        link.write_text("owner file")
        self.invoke("uninstall", "claude", success=False)
        self.assertEqual(link.read_text(), "owner file")
        (self.project / ".gemini").symlink_to(self.project.parent)
        self.invoke("install", "gemini", success=False)
        self.assertFalse((self.project.parent / "skills").exists())

    def test_other_scope_cannot_claim_missing_link(self):
        self.invoke("install", "codex")
        link = self.project / ".agents/skills/ai-game-studio"
        link.unlink()
        self.invoke("install", "codex", scope="--home", success=False)
        self.invoke("install", "codex")
        self.assertEqual(link.resolve(), ROOT)

    def test_shared_project_link(self):
        self.invoke("install", "codex")
        self.invoke("install", "antigravity")
        self.invoke("uninstall", "codex")
        link = self.project / ".agents/skills/ai-game-studio"
        self.assertEqual(link.resolve(), ROOT)
        self.invoke("uninstall", "antigravity")
        self.assertFalse(link.is_symlink())

    def test_shared_upgrade_is_atomic(self):
        self.invoke("install", "codex", "antigravity")
        source = self.project.parent / "preview"
        (source / "scripts").mkdir(parents=True)
        for name in ("SKILL.md", "scripts/studio.py", "scripts/mcp_server.py"):
            (source / name).touch()
        self.invoke("upgrade", "antigravity", source=source, success=False)
        link = self.project / ".agents/skills/ai-game-studio"
        self.assertEqual(link.resolve(), ROOT)
        self.invoke("upgrade", "antigravity", "codex", source=source)
        self.assertEqual(link.resolve(), source.resolve())

    def test_antigravity_http_template(self):
        url = "https://example.invalid/mcp"
        output = subprocess.check_output(self.command("template", "antigravity") + ["--http-url", url])
        self.assertEqual(json.loads(output), {"mcpServers": {"ai-game-studio": {"serverUrl": url}}})
        self.assertFalse(list(self.project.iterdir()))

    def test_cursor_http_template_uses_project_config_key(self):
        url = "https://example.invalid/mcp"
        output = subprocess.check_output(self.command("template", "cursor") + ["--http-url", url])
        self.assertEqual(json.loads(output), {"mcpServers": {"ai-game-studio": {"url": url}}})
        self.assertFalse(list(self.project.iterdir()))

    def test_gemini_http_template_uses_streamable_http_config_key(self):
        url = "https://example.invalid/mcp"
        output = subprocess.check_output(self.command("template", "gemini") + ["--http-url", url])
        self.assertEqual(json.loads(output), {"mcpServers": {"ai-game-studio": {"httpUrl": url}}})
        self.assertFalse(list(self.project.iterdir()))

    def test_parallel_updates(self):
        processes = [subprocess.Popen(self.command("install", c), stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE) for c in CLIENTS]
        for proc in processes:
            stdout, stderr = proc.communicate(timeout=20)
            self.assertEqual(proc.returncode, 0, stdout + stderr)
        self.assertEqual(self.invoke("install", "all"), dict.fromkeys(CLIENTS, "unchanged"))

    def test_templates_are_stdout_only(self):
        for client in CLIENTS:
            output = subprocess.check_output(self.command("template", client), text=True)
            self.assertIn("<SKILL_ROOT>/scripts/mcp_server.py", output)
            if client == "codex":
                self.assertIn("[mcp_servers.ai-game-studio]", output)
            else:
                key = "mcp" if client == "opencode" else "mcpServers"
                self.assertIn("ai-game-studio", json.loads(output)[key])
        self.assertEqual(list(self.project.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
