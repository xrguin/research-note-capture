"""Fictional native events passed to the exact installed commands. No live clients or home."""
from contextlib import closing
import json
from pathlib import Path
import shlex
import sqlite3
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_capture_install as fixtures
import conversation_hooks as hooks

ASK, STOP = "UserPromptSubmit", "Stop"
CONFIG = {"claude": ".claude/settings.local.json", "codex": ".codex/hooks.json"}
SOURCE = HERE / "install_capture.py"


class Hooks(unittest.TestCase):
    setUp = fixtures.CaptureInstall.setUp
    command = fixtures.CaptureInstall.command
    python = fixtures.CaptureInstall.python
    snapshot = fixtures.CaptureInstall.snapshot

    @property
    def db(self):
        return self.root / ".project-monitor/conversations.sqlite"

    def helper(self, mode, client=None, *, fail=False, kit=SOURCE):
        options = ["--hook-client", client] if client else []
        return self.python(kit, "--hooks", mode, *options, fail=fail)

    def prepare(self, client=None, kit=SOURCE):
        self.python(kit, "--install")
        self.helper("enable", client, kit=kit)

    def handler(self, client, kind):
        settings = json.loads((self.root / CONFIG[client]).read_bytes())
        return shlex.split(settings["hooks"][kind][-1]["hooks"][0]["command"])

    def emit(self, client, kind, body, session="fictional-chat-id", turn="turn-1", *,
             fail=False, args=None, **extra):
        event = dict(session_id=session, cwd=str(self.root), hook_event_name=kind,
                     transcript_path="/not/a/readable/file", permission_mode="default")
        event["prompt" if kind == ASK else "last_assistant_message"] = body
        if client == "codex":
            event["turn_id"] = turn
        event.update(extra)
        result = subprocess.run(args or self.handler(client, kind), cwd=self.root, env=self.env,
                                text=True, input=json.dumps(event), capture_output=True, timeout=8)
        self.assertEqual(result.returncode, int(fail), result.stderr)
        self.assertEqual(result.stdout, "{}\n" if kind == STOP and not fail else "")
        self.assertEqual(result.stderr, "Local capture skipped. Check project hook status.\n" if fail else "")

    def test_opt_in_roundtrip_zip_and_git_isolation(self):
        kit = fixtures.KIT
        self.command("git", "init", "--template=", "--initial-branch=main", ".")
        self.python(kit, "--install", "--register-sender", "Paper", "--include-discussion")
        before = self.snapshot()
        self.helper("preview", kit=kit)
        self.assertFalse(json.loads(self.helper("status", kit=kit))["codex"]["configured"])
        self.assertEqual(self.snapshot(), before)
        self.helper("enable", kit=kit)
        self.emit("codex", ASK, "How strong is paper?")
        self.emit("codex", STOP, "Try two folds.")
        self.assertEqual(json.loads(self.helper("latest", kit=kit))["reply"], "Try two folds.")
        self.assertEqual(self.db.stat().st_mode & 0o777, 0o600)
        for name in [*CONFIG.values(), self.db.relative_to(self.root)]:
            self.command("git", "check-ignore", "-q", "--", str(name))
        self.assertEqual(json.loads(self.python(kit, "--sender-status"))["Paper"]["pending"], 0)
        self.assertEqual(json.loads(self.python(fixtures.NOTE, "status", "--summary"))["investigations"], 0)
        for name, digest in before.items():
            if str(name).startswith(".project-monitor/"):
                self.assertEqual(self.snapshot()[name], digest)

    def test_parallel_clients_forks_replays_and_labels(self):
        self.prepare()
        for _ in range(2):
            self.emit("codex", ASK, "fold A")
            self.emit("claude", ASK, "fold B")
        self.emit("codex", ASK, "fold C", "another-chat")
        self.emit("codex", STOP, "wrong turn", turn="turn-2")
        self.emit("claude", STOP, "answer B")
        self.emit("codex", STOP, "answer C", "another-chat")
        self.emit("codex", STOP, "answer A")
        self.emit("claude", STOP, "replayed answer")
        self.emit("codex", STOP, "replayed answer")
        self.emit("codex", ASK, "replayed prompt")
        self.emit("claude", ASK, "fold B")
        self.emit("claude", STOP, "second answer")
        with closing(sqlite3.connect(self.db)) as db:
            rows = db.execute("SELECT chat,question,reply FROM turns ORDER BY seq").fetchall()
        self.assertEqual(len({r[0] for r in rows}), 3)
        self.assertEqual([r[1:] for r in rows], [("fold A", "answer A"), ("fold B", "answer B"),
                          ("fold C", "answer C"), ("fold B", "second answer")])
        self.env["CODEX_THREAD_ID"] = "fictional-chat-id"
        self.assertIn(rows[0][0], self.python(fixtures.NOTE, "status", "--auto-chat", "codex"))
        self.assertNotIn(b"fictional-chat-id", self.db.read_bytes())

    def test_disable_reenable_preserves_other_settings_and_history(self):
        cfg = self.root / CONFIG["claude"]
        cfg.parent.mkdir()
        initial = {"hooks": {STOP: [{"hooks": [{"type": "command", "command": "true"}]}]},
                   "permissions": {"deny": ["Read(.env)"]}}
        cfg.write_text(json.dumps(initial))
        self.prepare("claude")
        self.helper("enable", "claude")
        self.assertFalse((self.root / CONFIG["codex"]).exists())
        self.assertEqual(len(json.loads(cfg.read_text())["hooks"][STOP]), 2)
        args = self.handler("claude", ASK)
        self.emit("claude", ASK, "Remember this")
        self.emit("claude", STOP, "Saved")
        self.helper("disable", "claude")
        self.assertEqual(json.loads(cfg.read_text()), initial)
        self.emit("claude", ASK, "Ignore this", args=args)
        status = json.loads(self.helper("status"))["claude"]
        self.assertFalse(status["configured"])
        self.assertEqual(status["prompts"], 1)
        self.assertNotIn(b"Ignore this", self.db.read_bytes())
        self.helper("enable", "claude")
        self.assertEqual(json.loads(self.helper("latest", "claude"))["reply"], "Saved")

    def rows(self, client="claude"):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute("SELECT question,reply FROM turns WHERE client=? ORDER BY seq", (client,)).fetchall()

    def test_task_envelopes_are_never_stored_and_the_reply_after_one_is_kept(self):
        self.prepare()
        self.emit("claude",ASK,"Open question")
        for i,text in enumerate(("<task-notification>noise", "  <task notification>noise",
                                 "<teammate-message id='1'>noise", "<task_board>noise",
                                 "<subagent_notification>noise","&lt;agent-update&gt;noise")):
            client="claude" if i%2==0 else "codex"
            self.emit(client,ASK,text,turn=str(i))
            self.emit(client,STOP,f"After notice {i}",turn=str(i))
        self.emit("claude",STOP,"Replayed stop")
        self.emit("claude",ASK,"Can we discuss <task-notification> in a report?")
        self.emit("claude",STOP,"Human-facing explanation")
        self.assertNotIn(b"noise",self.db.read_bytes())
        # The open question takes the first reply. Later ones stand alone. A stop with no
        # prompt or notice before it is a replay. Codex has no recorded exchange to continue.
        self.assertEqual(self.rows(), [("Open question","After notice 0"), (hooks.NO_QUESTION,"After notice 2"),
                                       (hooks.NO_QUESTION,"After notice 4"),
                                       ("Can we discuss <task-notification> in a report?","Human-facing explanation")])
        self.assertEqual(self.rows("codex"), [])
        self.assertEqual(json.loads(self.helper("status"))["claude"]["prompts"], 2)

    def test_nothing_waits_for_its_other_half(self):
        self.prepare()
        self.emit("claude", ASK, "First")
        self.emit("claude", ASK, "Second, sent before any reply")
        self.emit("claude", STOP, "Answer to both")
        self.emit("claude", ASK, "Third")
        self.emit("claude", STOP, "")
        self.emit("claude", STOP, "   ")
        self.emit("claude", ASK, "<task-notification>noise")
        self.emit("claude", STOP, "Late answer to the third")
        self.emit("claude", ASK, "Fourth")
        self.emit("claude", STOP, "password=fake-pass")
        self.emit("claude", ASK, "<task-notification>noise")
        self.emit("claude", STOP, "After the filtered reply")
        self.emit("codex", ASK, "Codex first")
        self.emit("codex", ASK, "Codex second", turn="turn-2")
        self.emit("codex", STOP, "Codex second answer", turn="turn-2")
        self.emit("codex", STOP, "Codex first answer")
        self.assertEqual(self.rows(), [("First", hooks.NO_REPLY), ("Second, sent before any reply", "Answer to both"),
                                       ("Third", "Late answer to the third"), ("Fourth", hooks.NO_REPLY),
                                       (hooks.NO_QUESTION, "After the filtered reply")])
        # A turn ID pairs each Codex reply with its own prompt, in any order.
        self.assertEqual(self.rows("codex"), [("Codex first", "Codex first answer"),
                                              ("Codex second", "Codex second answer")])
        for value in (b"noise", b"fake-pass"):
            self.assertNotIn(value, self.db.read_bytes())
        status = json.loads(self.helper("status"))
        self.assertEqual((status["claude"]["prompts"], status["claude"]["answers"]), (4, 3))
        for line in (hooks.NO_REPLY, hooks.NO_QUESTION):
            self.assertTrue(hooks.allowed(line))

    def test_private_prompt_withholds_every_reply_until_the_next_prompt(self):
        self.prepare()
        self.emit("claude", ASK, "Public start")
        self.emit("claude", STOP, "Public answer")
        self.emit("claude", ASK, "[private] excluded")
        self.emit("claude", STOP, "protected answer")
        for _ in range(2):
            self.emit("claude", ASK, "<task-notification>noise")
            self.emit("claude", STOP, "protected follow-up")
        self.emit("claude", ASK, "Public again")
        self.emit("claude", ASK, "Do not record this one")
        self.emit("claude", STOP, "protected by the later prompt")
        self.assertEqual(self.rows(), [("Public start", "Public answer"), (None, None),
                                       ("Public again", hooks.NO_REPLY), (None, None)])
        self.assertNotIn(b"protected", self.db.read_bytes())

    def test_reply_after_a_notice_is_dropped_across_a_pause_or_disable(self):
        self.prepare()
        self.emit("claude", ASK, "Before pause")
        self.emit("claude", STOP, "Answered")
        self.emit("claude", ASK, "<task-notification>noise")
        self.python(*fixtures.MANAGE, "pause")
        self.python(*fixtures.MANAGE, "resume")
        self.emit("claude", STOP, "Late after pause")
        self.emit("claude", ASK, "Before disable")
        self.emit("claude", STOP, "Answered again")
        self.emit("claude", ASK, "<task-notification>noise")
        self.helper("disable", "claude")
        self.helper("enable", "claude")
        self.emit("claude", STOP, "Late after disable")
        self.assertNotIn(b"Late after", self.db.read_bytes())
        self.assertEqual(len(self.rows()), 2)

    def test_private_secrets_pauses_and_subagents(self):
        self.prepare()
        self.python(*fixtures.MANAGE, "pause")
        self.emit("claude", ASK, "paused input")
        self.emit("claude", STOP, "paused output")
        self.assertTrue(json.loads(self.helper("status"))["claude"]["blocked"])
        self.python(*fixtures.MANAGE, "resume")
        for message in ("[private] excluded", "Do not record this", "api_key=FAKE_VALUE"):
            self.emit("claude", ASK, message)
            self.emit("claude", STOP, "protected answer")
            self.assertNotIn(message.encode(), self.db.read_bytes())
        self.emit("codex", ASK, "child prompt", agent_id="subagent-1")
        self.emit("codex", STOP, "orphan output")
        self.emit("claude", ASK, "Try a cylinder")
        self.emit("claude", STOP, "password=fake-pass")
        for value in ("paused input", "paused output", "child prompt", "orphan output",
                      "protected answer", "fake-pass"):
            self.assertNotIn(value.encode(), self.db.read_bytes())
        latest = json.loads(self.helper("latest"))
        self.assertEqual((latest["question"], latest["reply"]), ("Try a cylinder", hooks.NO_REPLY))

    def test_late_answers_after_pause_disable_or_config_removal(self):
        self.prepare()
        self.emit("claude", ASK, "Before pause")
        self.python(*fixtures.MANAGE, "pause")
        self.emit("claude", ASK, "During pause")
        self.python(*fixtures.MANAGE, "resume")
        self.emit("claude", STOP, "Late after pause")
        self.emit("claude", ASK, "Before disable")
        self.helper("disable", "claude")
        self.helper("enable", "claude")
        self.emit("claude", STOP, "Late after disable")
        self.emit("codex", ASK, "Before removal")
        args = self.handler("codex", STOP)
        (self.root / CONFIG["codex"]).write_text("{}")
        self.emit("codex", STOP, "Late after removal", args=args)
        self.assertFalse(json.loads(self.helper("status"))["codex"]["configured"])
        self.assertNotIn(b"Late after", self.db.read_bytes())
        self.assertIsNone(json.loads(self.helper("latest")))

    def test_paused_legacy_helper_and_private_store_permissions(self):
        self.prepare()
        self.db.chmod(0o644)
        self.emit("claude", ASK, "Blocked", fail=True)
        self.db.chmod(0o600)
        self.assertEqual(json.loads(self.helper("status"))["claude"]["prompts"], 0)
        engine = self.root / ".project-monitor/labpilot/engine.py"
        engine.write_text("# older test copy")
        self.helper("enable", fail=True)

    def test_invalid_inputs_and_misdirected_hook(self):
        self.prepare()
        args = self.handler("codex", ASK)
        before = self.db.read_bytes()
        for extra in (dict(cwd="/different/project"), dict(session="bad id"), dict(turn=None),
                      dict(hook_event_name="PostToolUse")):
            self.emit("codex", ASK, "ignored", fail=True, **extra)
        self.emit("codex", ASK, "ignored", args=args[:-1]+["0"*64], fail=True)
        self.assertEqual(before, self.db.read_bytes())
        other = self.root.parent / "Second project"
        other.mkdir()
        self.root = other
        self.prepare()
        self.emit("codex", ASK, "wrong project", args=args, fail=True)
        self.assertEqual(json.loads(self.helper("status"))["codex"]["prompts"], 0)

    def test_conflicting_or_linked_config_fails_without_installing(self):
        self.python(SOURCE, "--install")
        path = self.root / CONFIG["claude"]
        path.parent.mkdir()
        path.write_text('{"hooks":{}, "hooks":{}}')
        before = self.snapshot()
        self.helper("enable", fail=True)
        self.assertEqual(before, self.snapshot())
        path.unlink()
        path.symlink_to(self.agents)
        self.helper("enable", fail=True)
        self.assertFalse(self.db.exists())
        self.assertFalse((self.root / CONFIG["codex"]).exists())

    def test_refuse_tracked_config(self):
        self.command("git", "init", "--template=", "--initial-branch=main", ".")
        cfg = self.root / CONFIG["codex"]
        cfg.parent.mkdir()
        cfg.write_text("{}")
        self.command("git", "add", "--", str(cfg))
        self.python(SOURCE, "--install")
        self.helper("enable", fail=True)
        self.assertEqual(cfg.read_text(), "{}")
        self.assertFalse(self.db.exists())


if __name__ == "__main__":
    unittest.main()
