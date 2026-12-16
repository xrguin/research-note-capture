"""Exercise the packaged installer and fictional captures in disposable projects."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile


HERE = Path(__file__).resolve().parent
KIT = HERE / "capture-helper.zip"
if not KIT.is_file() and HERE.name == "member_setup":
    KIT = HERE.parent / KIT.name
NOTE = ".project-monitor/codex_note.py"
STATE = ".project-monitor/.research-notes"
MANAGE = (".project-monitor/single_user.py", "--state", STATE)


class CaptureInstall(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "Fictional project"
        self.root.mkdir()
        self.agents = self.root / "AGENTS.md"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0")

    def command(self, *args, payload=None, fail=False):
        proc = subprocess.run(args, cwd=self.root, env=self.env, text=True,
                              input=json.dumps(payload) if payload else "",
                              capture_output=True, timeout=30)
        self.assertEqual(proc.returncode, int(fail), proc.stdout + proc.stderr)
        return proc.stdout

    def python(self, *args, **options):
        return self.command(sys.executable, "-I", "-B", *args, **options)

    def test_preview_install_and_repeat(self):
        original = b"# Fictional lab instructions\r\nKeep the original text."
        self.agents.write_bytes(original)
        self.python(KIT)
        self.assertEqual(list(self.root.iterdir()), [self.agents])
        self.assertEqual(self.agents.read_bytes(), original)
        self.python(KIT, "--install")
        installed = self.agents.read_bytes()
        self.assertTrue(installed.startswith(original))
        self.assertIn(b".project-monitor/DRAFTING_RULE.md", installed)
        self.assertIn(NOTE, (self.root / ".project-monitor/DRAFTING_RULE.md").read_text())
        self.python(KIT, "--install", fail=True)
        self.assertEqual(self.agents.read_bytes(), installed)
        self.assertIn("Ready for offline notes", self.python(NOTE, "status"))

    def test_git_source_without_archive(self):
        source = self.root.parent / "Helper checkout"
        source.mkdir()
        with ZipFile(KIT) as bundle:
            for name in bundle.namelist():
                if name != "__main__.py":
                    bundle.extract(name, source)
        installer = source / "install_capture.py"
        shutil.copyfile(HERE / "install_capture.py", installer)
        self.assertFalse((source / "capture-helper.zip").exists())
        self.assertIn("Preview only", self.python(installer))
        self.assertEqual(list(self.root.iterdir()), [])
        self.python(installer, "--install", "--project", "Study2")
        self.assertIn("Ready for offline notes", self.python(NOTE, "status"))
        if os.name == "posix":
            rule = (self.root / ".project-monitor/DRAFTING_RULE.md").read_text()
            self.assertIn(shlex.quote(sys.executable) + " -I -B " + NOTE, rule)
        with (source / "codex_note.py").open("a") as script:
            script.write("\n# source update\n")
        self.python(installer, "--update")
        self.assertIn("# source update", (self.root / NOTE).read_text())
        self.assertIn("Ready for offline notes", self.python(NOTE, "status"))
        self.assertFalse((source / ".project-monitor").exists())

    def test_agent_rule_preserves_native_instructions_and_uses_override(self):
        for name in ("CLAUDE.md", "GEMINI.md", "AGENTS.md", "AGENTS.override.md"):
            (self.root / name).write_text("# Keep " + name + "\n")
        self.python(KIT, "--install")
        for name in ("CLAUDE.md", "GEMINI.md", "AGENTS.md"):
            self.assertEqual((self.root / name).read_text(), "# Keep " + name + "\n")
        override = self.root / "AGENTS.override.md"
        rule = override.read_text()
        self.assertTrue(rule.startswith("# Keep AGENTS.override.md\n"))
        self.assertIn("primary research agent", rule)
        self.assertIn(".project-monitor/DRAFTING_RULE.md", rule)
        self.assertNotIn("primary Codex agent", rule)
        self.python(KIT, "--update")
        self.assertEqual(override.read_text(), rule)

    def test_reopen_pause_and_git_isolation(self):
        self.command("git", "init", "--template=", "--initial-branch=main", ".")
        self.python(KIT, "--install", "--project", "FoldStudy")
        data = dict(title="Paper folds", question="Does folding help?",
                    idea="Compare paper strips.", finding="The effect is unknown.",
                    next="Test two strips.")
        ref = self.python(NOTE, "question", payload=data).split()[0]
        day, entry, rev = ref.split("/")
        self.assertEqual(rev, "r1")
        self.assertIn(data["title"], self.python(*MANAGE, "log", day))
        self.python(*MANAGE, "pause")
        change = ("correction", "--update", ref)
        self.python(NOTE, *change, payload={"next": "Test three strips."}, fail=True)
        self.python(*MANAGE, "resume")
        self.assertIn("/r2 recorded", self.python(NOTE, *change, payload={"next": "Test three strips."}))
        self.assertIn("Test three strips.", self.python(*MANAGE, "log", day))
        for path in (NOTE, STATE + "/publisher.sqlite",
                     f"{STATE}/.lab-notes/outbox/{day}/{entry}.md"):
            self.assertTrue((self.root / path).is_file())
            self.command("git", "check-ignore", "-q", "--", path)
        self.assertEqual(self.command("git", "ls-files", "--others", "--exclude-standard").splitlines(),
                         ["AGENTS.md"])

    def test_existing_workspace_untouched(self):
        original = self.root / ".research-notes"
        original.mkdir()
        self.python(KIT, "--install", fail=True)
        self.assertEqual(list(self.root.iterdir()), [original])
        self.assertEqual(list(original.iterdir()), [])

    def test_upgrade_preserves_data_pause_and_project_instructions(self):
        self.python(KIT, "--install", "--project", "Fictional")
        self.python(NOTE, "question", payload=dict(title="Paper", question="Is it strong?",
                    idea="Try a fold.", finding="Unknown.", next="Test two samples."))
        root = self.root / STATE
        draft, = (root / ".lab-notes/outbox").glob("*/*.md")
        before = (draft.read_bytes(), self.agents.read_bytes(), (root / "profile.json").read_bytes())
        self.python(*MANAGE, "pause")
        new = self.root.parent / "upgrade.zip"
        with ZipFile(KIT) as old, ZipFile(new, "w") as output:
            for name in old.namelist():
                output.writestr(name, old.read(name) + (b"\n# version B\n" if name == "codex_note.py" else b""))
        self.python(new, "--update")
        self.assertIn(b"# version B", (self.root / NOTE).read_bytes())
        self.assertEqual((draft.read_bytes(), self.agents.read_bytes(), (root / "profile.json").read_bytes()), before)
        self.python(NOTE, "status", fail=True)
        self.assertIn("up to date", self.python(new, "--update"))
        self.python(*MANAGE, "resume")
        self.assertIn("Ready for offline notes", self.python(NOTE, "status"))

    def test_update_refuses_local_edits(self):
        self.python(KIT, "--install")
        file = self.root / NOTE
        edited = file.read_bytes() + b"\n# local change\n"
        file.write_bytes(edited)
        self.python(KIT, "--update", fail=True)
        self.assertEqual(file.read_bytes(), edited)

    def test_symlinks_rejected(self):
        outside = self.root.parent / "outside"
        outside.write_bytes(b"Unrelated text")
        for name in ("AGENTS.md", "AGENTS.override.md", ".project-monitor"):
            path = self.root / name
            try:
                path.symlink_to(outside)
            except OSError:
                self.skipTest("Symlinks unavailable")
            self.python(KIT, "--install", fail=True)
            self.assertEqual(list(self.root.iterdir()), [path])
            self.assertEqual(outside.read_bytes(), b"Unrelated text")
            path.unlink()


if __name__ == "__main__":
    unittest.main()
