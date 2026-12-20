"""Folder lifecycle tests using disposable local Git projects and private homes."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conversation_hooks as hooks
import desktop_support as desktop
import github_sender as sender
import install_capture as installer
import lifecycle_folder as lifecycle
from single_user import workspace


class FolderLifecycle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="pm-folder-test-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        env = patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.root = self.home / "fictional"
        self.root.mkdir()
        command, env = desktop.git_command()
        subprocess.run([*command, "init", "-q", "--initial-branch=main", "--template=", "."],
                       cwd=self.root, env=env, check=True)
        self.instructions = self.root / "AGENTS.md"
        self.instructions.write_text("# Fictional project\nKeep my instructions.\n", encoding="utf-8")
        self.original_instructions = self.instructions.read_bytes()
        self.source = self.root / "user-code.py"
        self.source.write_text("print('fictional')\n", encoding="utf-8")
        self.state = self.root / sender.STATE
        self.other_hook = {"hooks": [{"type": "command", "command": "other-local-tool", "timeout": 4}]}
        self.codex = self.root / hooks.CONFIG["codex"]
        self.codex.parent.mkdir()
        self.codex.write_text(json.dumps({"hooks": {"Stop": [self.other_hook]}, "custom": True}), encoding="utf-8")
        self.claude = self.root / hooks.CONFIG["claude"]
        self.cli("--install", "--project", "Fictional", "--claude")
        self.cli("--hooks", "enable")
        with hooks.store(self.root) as db, db:
            db.execute("INSERT INTO turns(client,chat,asked,question,reply,answered) VALUES (?,?,?,?,?,?)",
                       ("codex", "fictional-chat", "date", "Fictional question", "Fictional answer", "date"))
        with sender.registry(create=True) as db:
            sender.register(db, "Fictional", self.root, True)
        self.origin = self.control(sender.ORIGIN)

    def cli(self, *args):
        entry = Path(installer.__file__).resolve()
        result = subprocess.run([sys.executable, "-I", "-B", str(entry), *args], cwd=self.root,
                                capture_output=True, check=True)
        return result.stdout

    def control(self, key):
        with workspace(self.state) as (pub, _):
            return pub.control(key)

    def remove(self, purge=False):
        with sender.registry() as db:
            lifecycle.preflight(self.root, purge)
        sender.sharing(self.root, "stop")
        with sender.registry() as db:
            with workspace(self.state) as (pub, _):
                pub.pause(True)
            lifecycle.cleanup(self.root, purge)
        sender.unregister(self.root)

    def test_default_keeps_history_and_unrelated_settings_and_restores(self):
        self.instructions.write_bytes(self.instructions.read_bytes() + b"\n# User addition\n")
        other_rule = self.root / ".claude/rules/unrelated.md"
        other_rule.write_bytes(b"# User rule\n")
        extra = self.root / installer.FOLDER / "user-file.txt"
        extra.write_bytes(b"Unrelated file")
        self.remove()
        self.assertEqual(self.instructions.read_bytes(), self.original_instructions + b"\n# User addition\n")
        self.assertEqual(other_rule.read_bytes(), b"# User rule\n")
        self.assertTrue(extra.exists())
        self.assertTrue(self.source.exists())
        self.assertFalse((self.root / ".claude/rules/project-monitor.md").exists())
        self.assertEqual(json.loads(self.codex.read_bytes()), {"hooks": {"Stop": [self.other_hook]}, "custom": True})
        self.assertEqual(json.loads(self.claude.read_bytes()), {})
        self.assertEqual(self.control(lifecycle.REMOVED), "yes")
        self.assertEqual(self.control(sender.ORIGIN), self.origin)
        with hooks.store(self.root) as db:
            self.assertEqual(db.execute("SELECT question,reply FROM turns").fetchall(),
                             [("Fictional question", "Fictional answer")])
            self.assertIsNone(hooks.configured(db, "codex"))
            self.assertIsNone(hooks.configured(db, "claude"))
        with sender.registry() as db:
            self.assertTrue(lifecycle.restore(self.root, "claude,codex"))
            self.assertFalse(lifecycle.restore(self.root, "claude,codex"))
            self.assertIsNone(self.control(sender.REGISTRATION))
            self.assertEqual(self.control("paused"), "no")
        self.cli("--hooks", "enable")
        with sender.registry() as db:
            sender.register(db, "Fictional", self.root, True)
        self.assertEqual(self.control(sender.ORIGIN), self.origin)
        self.assertEqual(self.instructions.read_bytes().count(b"<!-- project-monitor-capture-v4 -->"), 1)

    def test_purge_leaves_project_source_and_unrelated_settings(self):
        helper = self.root / installer.FOLDER / "codex_note.py"
        result = subprocess.run([sys.executable, "-I", "-B", str(helper), "question", "--chat", "fictional"],
                                cwd=self.root, input=json.dumps({"title": "Fictional study",
                                                                "question": "What is the outcome?",
                                                                "idea": "Run a small synthetic test.", "next": "Check the synthetic result."}).encode(),
                                capture_output=True, check=True)
        self.assertIn(b"recorded", result.stdout)
        self.assertTrue(any((self.state / ".lab-notes/outbox").rglob("*.md")))
        self.remove(purge=True)
        self.assertFalse((self.root / installer.FOLDER).exists())
        self.assertTrue(self.source.exists())
        self.assertTrue((self.root / ".git").is_dir())
        self.assertEqual(self.instructions.read_bytes(), self.original_instructions)
        self.assertEqual(json.loads(self.codex.read_bytes())["hooks"]["Stop"], [self.other_hook])
        self.cli("--install", "--project", "Fresh")
        self.assertTrue(self.state.exists())

    def test_purge_unknown_artifact_refused_before_edits(self):
        extra = self.root / installer.FOLDER / "research.py"
        extra.write_bytes(b"User data")
        original = self.instructions.read_bytes()
        with sender.registry() as db, self.assertRaises(ValueError):
            lifecycle.preflight(self.root, purge=True)
        self.assertEqual(self.instructions.read_bytes(), original)
        self.assertEqual(extra.read_bytes(), b"User data")

    def test_preflight_edited_hook_and_instruction_refused(self):
        original = self.codex.read_bytes()
        cfg = json.loads(original)
        cfg["hooks"]["Stop"][-1]["hooks"][0]["timeout"] = 23
        self.codex.write_text(json.dumps(cfg), encoding="utf-8")
        with sender.registry() as db, self.assertRaises(ValueError):
            lifecycle.preflight(self.root)
        self.codex.write_bytes(original)
        self.instructions.write_bytes(self.instructions.read_bytes().replace(b"Approved hooks", b"Changed hooks"))
        with sender.registry() as db, self.assertRaises(ValueError):
            lifecycle.preflight(self.root)

    @unittest.skipIf(os.name == "nt", "Symlink creation needs explicit Windows permissions")
    def test_preflight_refuses_links(self):
        target = self.home / "outside.txt"
        target.write_bytes(self.codex.read_bytes())
        self.codex.unlink()
        self.codex.symlink_to(target)
        with sender.registry() as db, self.assertRaises(ValueError):
            lifecycle.preflight(self.root)
        self.assertTrue(self.codex.is_symlink())
        self.assertTrue(target.exists())

    def test_reused_rule_retained_and_restorable(self):
        original = self.instructions.read_bytes()
        with workspace(self.state) as (pub, _):
            pub.set_control(lifecycle.PREEXISTING_RULE, "yes")
        self.remove()
        self.assertEqual(self.instructions.read_bytes(), original)
        with sender.registry() as db:
            self.assertTrue(lifecycle.restore(self.root, "codex"))
        self.assertEqual(self.instructions.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
