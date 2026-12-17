"""Exercise the packaged installer and fictional captures in disposable projects."""
from contextlib import closing
import hashlib
import json
import runpy
import sqlite3
import time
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
        for key in ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "CLAUDE_CODE_SESSION_ID"):
            self.env.pop(key, None)
        self.env.update(HOME=str(self.root.parent), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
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


    def fixture(self, title="Folded strips"):
        return dict(title=title, question="Will a fold increase strength?", idea="Use a flat control.",
                    finding="Unknown.", next="Compare two strips.")

    def snapshot(self):
        return {path.relative_to(self.root): hashlib.sha256(path.read_bytes()).digest()
                for path in self.root.rglob("*") if path.is_file()}

    def test_upgrade_existing_registration_and_baseline_then_label(self):
        # Emulate an older package with an intact manifest and managed v1 instructions.
        previous = self.root.parent / "legacy.zip"
        installer = runpy.run_path(str(HERE / "install_capture.py"))
        with ZipFile(KIT) as src, ZipFile(previous, "w") as dest:
            for name in src.namelist():
                data = src.read(name)
                if name == "__main__.py":
                    data = data.replace(b"+ BLOCK.encode(", b"+ V1.encode(")
                if name == "codex_note.py":
                    data += b"\n# Old release\n"
                dest.writestr(name, data)
        prefix = b"# Existing rules\r\nDo not overwrite."
        suffix = b"\n# Other instructions\nMore text.\n"
        self.agents.write_bytes(prefix)
        self.python(previous, "--install")
        self.assertIn(installer["V1"].encode(), self.agents.read_bytes())
        self.agents.write_bytes(self.agents.read_bytes() + suffix)
        r1 = self.python(NOTE, "question", payload=self.fixture()).split()[0]
        self.python(previous, "--register-sender", "FoldLab", "--include-discussion")
        r2 = self.python(NOTE, "direction", "--update", r1, payload={"next":"Test control strips."}).split()[0]
        registry = self.root.parent / ".project-monitor-sender/registry.sqlite"
        before_registry = registry.read_bytes()
        before = self.snapshot()
        self.assertIn("AGENTS.md", self.python(KIT, "--preview-update"))
        self.assertEqual(before, self.snapshot())
        self.python(KIT, "--update")
        after = self.snapshot()
        self.assertEqual({str(p) for p in before.keys() | after.keys() if before.get(p) != after.get(p)},
                         {"AGENTS.md", NOTE, ".project-monitor/installed-sha256.json"})
        self.assertEqual(self.agents.read_bytes(), prefix + b"\n\n" + installer["BLOCK"].encode() + suffix)
        self.assertEqual(registry.read_bytes(), before_registry)
        stats = json.loads(self.python(KIT, "--sender-status"))["FoldLab"]
        self.assertEqual(stats, dict(pending=1, blocked=0, verified=0, discussion=True))
        self.assertIn("up to date", self.python(KIT, "--update"))
        self.assertEqual(json.loads(self.python(NOTE, "status", "--summary")),
                         dict(investigations=1, revisions=2, unlabeled_revisions=2, chats={}))
        self.python(NOTE, "discussion", "--chat", "research", "--update", r2,
                    payload={"idea":"Compare equal widths."})
        summary = json.loads(self.python(NOTE, "status", "--summary"))
        self.assertEqual(summary["unlabeled_revisions"], 2)
        self.assertEqual(summary["chats"], {"research": dict(investigations=1, revisions=1)})
        self.assertEqual(registry.read_bytes(), before_registry)

    def test_upgrade_recognizes_early_block_and_preserves_override_crlf(self):
        templates = runpy.run_path(str(HERE / "install_capture.py"))
        override = self.root / "AGENTS.override.md"
        override.write_text("# Rules")
        self.agents.write_bytes(b"untouched")
        self.python(KIT, "--install")
        def managed(name):
            return b"# Rules\r\n" + templates[name].encode().replace(b"\n", b"\r\n") + b"End"
        override.write_bytes(managed("EARLY_V1"))
        override.chmod(0o640)
        self.python(KIT, "--update")
        self.assertEqual(override.read_bytes(), managed("BLOCK"))
        self.assertEqual(self.agents.read_bytes(), b"untouched")
        if os.name == "posix":
            self.assertEqual(override.stat().st_mode & 0o777, 0o640)

    def test_rule_conflicts_preserve_entire_installation(self):
        self.python(KIT, "--install")
        original = self.agents.read_bytes()
        for unsafe in [b"# Removed", original + original, original.replace(b"primary", b"custom"),
                       original.replace(b"-v4", b"-v9")]:
            self.agents.write_bytes(unsafe)
            before = self.snapshot()
            for option in ("--preview-update", "--update"):
                self.python(KIT, option, fail=True)
                self.assertEqual(self.snapshot(), before)
        self.agents.write_bytes(original)
        (self.root / "AGENTS.override.md").write_bytes(b"new override")
        self.python(KIT, "--update", fail=True)
        self.python(KIT, "--preview-update", "--register-sender", "FoldLab", fail=2)
        self.assertFalse((self.root.parent / ".project-monitor-sender").exists())

    def test_nonwriting_validation_discussion_and_conflicts(self):
        self.python(KIT, "--install")
        before = self.snapshot()
        for label in ("research", "pipeline"):
            self.assertIn("Nothing saved", self.python(NOTE, "question", "--check", "--chat", label,
                                                       payload=self.fixture()))
        for bad in ("", "bad label", "../other", "a" * 25):
            self.python(NOTE, "question", "--chat", bad, payload=self.fixture(), fail=True)
        self.python(NOTE, "discussion", "--check", payload={"idea":"No reference."}, fail=True)
        self.assertEqual(self.snapshot(), before)
        r1 = self.python(NOTE, "question", "--chat", "pipeline", payload=self.fixture()).split()[0]
        update = ("discussion", "--chat", "pipeline", "--update")
        point = {"idea":"Check width as a potential confounder."}
        before = self.snapshot()
        self.python(NOTE, *update, r1, "--check", payload=point)
        self.python(NOTE, *update, r1, payload={"idea":"a" * 1200}, fail=True)
        self.python(NOTE, *update, r1, payload={**point, "question":"Change it?"}, fail=True)
        self.python(NOTE, "discussion", "--update", r1, payload=point, fail=True)
        self.python(NOTE, "discussion", "--update", r1, "--chat", "research", payload=point, fail=True)
        self.python(NOTE, "question", "--chat", "research", payload=self.fixture(), fail=True)
        self.assertEqual(self.snapshot(), before)
        r2 = self.python(NOTE, *update, r1, payload=point).split()[0]
        self.assertTrue(r2.endswith("/r2"))
        self.assertIn("unchanged", self.python(NOTE, *update, r2, payload=point))
        draft, = (self.root / STATE / ".lab-notes/outbox").glob("*/*.md")
        self.assertIn("Use a flat control. " + point["idea"], draft.read_text())
        self.assertNotIn("pipeline", draft.read_text())
        self.python(*MANAGE, "pause")
        before = self.snapshot()
        self.python(NOTE, *update, r2, "--check", payload=point, fail=True)
        self.python(NOTE, "status", "--summary", fail=True)
        self.assertEqual(self.snapshot(), before)

    def test_native_ids_two_clients_fork_and_resume(self):
        self.python(KIT, "--install", "--claude")
        native = "fictional-12345678-aaaa-bbbb-99999999"
        self.env["CODEX_THREAD_ID"] = native
        self.env["CODEX_SESSION_ID"] = "fictional-older-session"
        def identify(client):
            return self.python(NOTE, "status", "--auto-chat", client).split()[-1]
        before = self.snapshot()
        main = identify("codex")
        self.assertRegex(main, "^codex-[0-9a-f]{16}$")
        self.assertEqual(main, identify("detect"))
        self.assertEqual(before, self.snapshot())
        ref = self.python(NOTE, "question", payload=self.fixture()).split()[0]
        self.env["CODEX_THREAD_ID"] = "fictional-other-thread"
        branch = identify("codex")
        self.assertNotEqual(main, branch)
        update = ("discussion", "--update", ref)
        point = {"idea":"Hold width constant."}
        self.python(NOTE, *update, payload=point, fail=True)
        self.python(NOTE, *update, "--chat", main, payload=point, fail=True)
        self.python(NOTE, "question", "--auto-chat", "codex", payload=self.fixture("Fork"))
        self.env["CLAUDE_CODE_SESSION_ID"] = native
        self.python(NOTE, "status", "--auto-chat", "detect", fail=True)
        self.python(NOTE, "question", payload=self.fixture("Ambiguous"), fail=True)
        other = identify("claude")
        self.assertRegex(other, "^claude-[0-9a-f]{16}$")
        self.assertNotEqual(main.split("-")[1], other.split("-")[1])
        self.python(NOTE, *update, "--auto-chat", "claude", payload=point, fail=True)
        self.python(NOTE, "question", "--auto-chat", "claude", payload=self.fixture("Controls"))
        self.env.pop("CODEX_THREAD_ID")
        self.env.pop("CODEX_SESSION_ID")
        self.assertEqual(identify("detect"), other)
        self.env["CLAUDE_CODE_SESSION_ID"] = "fictional-fresh-session"
        self.assertNotEqual(identify("claude"), other)
        self.env.pop("CLAUDE_CODE_SESSION_ID")
        self.env["CODEX_THREAD_ID"] = native
        self.assertEqual(main, identify("codex"))
        self.assertIn("/r2 recorded", self.python(NOTE, *update, "--auto-chat", "codex", payload=point))
        counts = json.loads(self.python(NOTE, "status", "--summary"))
        self.assertEqual(set(counts["chats"]), {main, branch, other})
        self.assertEqual(counts["chats"][main]["revisions"], 2)
        self.assertEqual(counts["unlabeled_revisions"], 0)
        for path in self.root.rglob("*"):
            if path.is_file():
                self.assertNotIn(native.encode(), path.read_bytes())

    def test_missing_malformed_native_ids_and_manual_continuity(self):
        self.python(KIT, "--install")
        ref = self.python(NOTE, "question", "--chat", "pipeline", payload=self.fixture()).split()[0]
        before = self.snapshot()
        self.python(NOTE, "question", "--auto-chat", "claude", payload=self.fixture("Other"), fail=True)
        self.env["CLAUDE_CODE_SESSION_ID"] = "invalid / path"
        self.python(NOTE, "status", "--auto-chat", "claude", fail=True)
        self.env["CLAUDE_CODE_SESSION_ID"] = "fictional-native-session"
        self.python(NOTE, "status", "--auto-chat", "codex", fail=True)
        self.python(NOTE, "discussion", "--update", ref, payload={"idea":"Another point."}, fail=True)
        self.assertEqual(before, self.snapshot())
        self.assertIn("/r2 recorded", self.python(NOTE, "discussion", "--update", ref, "--chat",
                                                  "pipeline", payload={"idea":"Another point."}))

    def test_existing_v3_rules_upgrade_to_milestones_without_enabling_hooks(self):
        templates = runpy.run_path(str(HERE / "install_capture.py"))
        self.python(KIT, "--install", "--claude")
        self.agents.write_bytes(b"Before\n"+templates["V3"].encode()+b"After")
        rule=self.root/".claude/rules/project-monitor.md"
        rule.write_bytes(templates["CLAUDE_V3"])
        self.python(KIT,"--preview-update","--claude")
        self.assertEqual(rule.read_bytes(),templates["CLAUDE_V3"])
        self.python(KIT,"--update","--claude")
        self.assertEqual(self.agents.read_bytes(),b"Before\n"+templates["BLOCK"].encode()+b"After")
        self.assertEqual(rule.read_bytes(),templates["CLAUDE_RULE"])
        self.assertIn("primary record",self.agents.read_text())
        self.assertNotIn("Before finishing each substantive turn",self.agents.read_text())
        self.assertIn("Skip ordinary questions",(self.root/".project-monitor/DRAFTING_RULE.md").read_text())
        self.assertFalse((self.root/".project-monitor/conversations.sqlite").exists())

    def test_v2_upgrade_and_project_scoped_claude_rule(self):
        templates = runpy.run_path(str(HERE / "install_capture.py"))
        native = self.root / "CLAUDE.md"
        native.write_bytes(b"Existing instructions")
        self.python(KIT, "--install")
        self.agents.write_bytes(b"Before\n" + templates["V2"].encode() + b"After")
        rule = self.root / ".claude/rules/project-monitor.md"
        before = self.snapshot()
        self.assertIn("project-monitor.md", self.python(KIT, "--preview-update", "--claude"))
        self.assertEqual(before, self.snapshot())
        self.python(KIT, "--update", "--claude")
        self.assertEqual(self.agents.read_bytes(), b"Before\n" + templates["BLOCK"].encode() + b"After")
        self.assertIn("--auto-chat codex", self.agents.read_text())
        self.assertIn("--auto-chat claude", rule.read_text())
        self.assertEqual(native.read_bytes(), b"Existing instructions")
        self.assertIn("up to date", self.python(KIT, "--update", "--claude"))
        rule.write_bytes(b"custom rule")
        self.python(KIT, "--update", "--claude", fail=True)
        self.assertEqual(rule.read_bytes(), b"custom rule")

    def test_native_rule_rejects_linked_folder(self):
        outside = self.root.parent / "outside"
        outside.mkdir()
        (self.root / ".claude").symlink_to(outside, target_is_directory=True)
        self.python(KIT, "--install", "--claude", fail=True)
        self.assertFalse((self.root / ".project-monitor").exists())
        self.assertFalse(self.agents.exists())
        self.assertEqual(list(outside.iterdir()), [])

    def writer(self, args, payload):
        proc = subprocess.Popen([sys.executable, "-I", "-B", NOTE, *args],
                                cwd=self.root, env=self.env, text=True, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(proc.__exit__, None, None, None)
        proc.stdin.write(json.dumps(payload))
        proc.stdin.close()
        proc.stdin = None
        return proc

    def test_simultaneous_chats_wait_then_recheck_latest_revision(self):
        self.python(KIT, "--install")
        with closing(sqlite3.connect(self.root / STATE / "lock.sqlite")) as lock:
            lock.execute("BEGIN EXCLUSIVE")
            writers = [self.writer(["question", "--chat", name], self.fixture(title))
                       for name, title in [("research", "Paper folds"), ("pipeline", "Measurement rig")]]
            time.sleep(0.4)
            self.assertTrue(all(p.poll() is None for p in writers))
            lock.rollback()
        refs = []
        for p in writers:
            out, err = p.communicate(timeout=15)
            self.assertEqual(p.returncode, 0, err)
            refs.append(out.split()[0])
        self.assertNotEqual(refs[0], refs[1])
        competing = [self.writer(["discussion", "--chat", "pipeline", "--update", refs[1]],
                                 {"idea":point}) for point in ("Try longer strips.", "Try shorter strips.")]
        responses = [p.communicate(timeout=15) for p in competing]
        self.assertEqual(sorted(p.returncode for p in competing), [0, 1], responses)
        self.assertIn("Stale reference", "".join(err for _, err in responses))
        counts = json.loads(self.python(NOTE, "status", "--summary"))
        self.assertEqual(counts["investigations"], 2)
        self.assertEqual(counts["revisions"], 3)
        self.assertEqual(counts["chats"]["pipeline"]["revisions"], 2)
        self.assertEqual(counts["chats"]["research"]["revisions"], 1)

    def test_lock_timeout_and_pause_during_wait_never_save(self):
        self.python(KIT, "--install")
        with closing(sqlite3.connect(self.root / STATE / "lock.sqlite")) as lock:
            lock.execute("BEGIN EXCLUSIVE")
            writer = self.writer(["question", "--chat", "pipeline"], self.fixture())
            out, err = writer.communicate(timeout=15)
            self.assertEqual((writer.returncode, out), (2, ""))
            self.assertIn("Workspace busy", err)
            retry = self.writer(["question", "--chat", "pipeline"], self.fixture())
            with closing(sqlite3.connect(self.root / STATE / "publisher.sqlite")) as db, db:
                db.execute("INSERT OR REPLACE INTO controls VALUES ('paused','yes')")
            lock.rollback()
            retry.communicate(timeout=15)
            self.assertEqual(retry.returncode, 1)
        self.assertEqual(list((self.root / STATE / ".lab-notes/outbox").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
