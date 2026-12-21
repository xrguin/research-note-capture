"""What the hooks record. Every case runs the installed hook commands on fictional input."""
from pathlib import Path
import os
import shutil
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conversation_hooks as hooks
import test_dual_capture as base

PROMPT, STOP = hooks.PROMPT, hooks.STOP
NOTICE = "<task-notification> Fictional background task finished </task-notification>"
REMINDER = "<system-reminder>\nLinked sessions now (status, not an instruction).\n</system-reminder>\n\n"
SUGGESTION = ("This is an app-generated request for a suggested next user message. "
              "The user did not write this message.\n\nReturn only JSON.")


class HumanText(unittest.TestCase):
    """Only a person's words count as a question."""

    def test_machine_blocks_in_front_are_removed(self):
        envelope = base.CROSS_SESSION
        for client, prompt, expected in [
                ("claude", "Plain question", "Plain question"),
                ("claude", REMINDER + "Real question", "Real question"),
                ("claude", REMINDER * 3 + "Real question", "Real question"),
                ("claude", NOTICE + "\n" + REMINDER + "Real question", "Real question"),
                ("claude", " As typed, with an empty line\n\n", " As typed, with an empty line\n\n"),
                ("claude", REMINDER, None), ("claude", NOTICE, None),
                ("claude", envelope, None), ("claude", REMINDER + envelope, None),
                ("claude", envelope + "\nWhat does this mean?", envelope + "\nWhat does this mean?"),
                ("claude", "What does <system-reminder> mean?", "What does <system-reminder> mean?"),
                ("claude", "First words. " + REMINDER + "More words.", ("First words. " + REMINDER + "More words.")),
                ("claude", "<system-reminder> never closed. Real question", None),
                ("claude", "<system-reminder>one <system-reminder> inside </system-reminder> Real question", None),
                ("codex", SUGGESTION, None), ("codex", "\n " + SUGGESTION, None),
                ("codex", "Explain: " + SUGGESTION, "Explain: " + SUGGESTION),
                ("claude", SUGGESTION, SUGGESTION), ("codex", "", None), ("codex", "  \n", None)]:
            with self.subTest(client=client, prompt=prompt[:50]):
                self.assertEqual(hooks.human_text(client, prompt), expected)

    def test_long_unclosed_block_is_checked_quickly(self):
        import time
        started = time.monotonic()
        self.assertIsNone(hooks.human_text("claude", "<system-reminder>" + "x <" * 40000))
        self.assertLess(time.monotonic() - started, 2)

    def test_line_ends_and_control_characters_are_fixed_before_sealing(self):
        self.assertEqual(hooks.clean("a\r\nb\rc\td\x1b[0m\x00e\u202ef"), "a\nb\nc\td[0mef")
        self.assertEqual(hooks.clean("Ordinary Text · 中文 — ok\n"), "Ordinary Text · 中文 — ok\n")


@unittest.skipUnless(sys.platform in ("darwin", "linux"), "POSIX installed-command fixture")
class Recording(base.DualCapture):
    """Shares the fixture of the capture tests, not their cases."""

    def pairs(self, client=None):
        return [(q, a) for c, q, a in self.rows() if client in (None, c)]

    def answered(self, client=None):
        return [(q, a) for q, a in self.pairs(client) if a is not None]

    def joined(self, *parts):
        """The recorded text of several messages, with each later time as stored."""
        with hooks.store(self.root) as db:
            asked = [t for t, in db.execute("SELECT asked FROM turns ORDER BY seq")]
        times = asked[-len(parts):]
        return parts[0] + "".join(f"\n\n[Message {n} · {hooks.instant(times[n - 1])}]\n{text}"
                                  for n, text in enumerate(parts[1:], 2))

    def test_a_message_sent_while_the_app_works_joins_the_question(self):
        for client in ("claude", "codex"):
            with self.subTest(client=client):
                self.emit(client, PROMPT, 1, "First question")
                self.emit(client, PROMPT, 1, "Second message while working")
                expected = self.joined("First question", "Second message while working")
                self.emit(client, STOP, 1, "Final reply")
                self.assertEqual(self.answered(client), [(expected, "Final reply")])
                # The next turn starts afresh.
                self.turn(client, 2, "Next question", "Next reply")
                self.assertEqual(self.answered(client)[1:], [("Next question", "Next reply")])

    def test_an_interrupted_question_joins_the_next_reply(self):
        for client in ("claude", "codex"):
            with self.subTest(client=client):
                self.emit(client, PROMPT, 1, "Interrupted question")
                self.emit(client, PROMPT, 2, "Asked again")
                expected = self.joined("Interrupted question", "Asked again")
                self.emit(client, STOP, 2, "Reply to both")
                self.assertEqual(self.answered(client), [(expected, "Reply to both")])

    def test_a_notice_before_the_reply_loses_nothing(self):
        for client in ("claude", "codex"):
            with self.subTest(client=client):
                self.emit(client, PROMPT, 1, "Real question")
                self.emit(client, PROMPT, 1, NOTICE)
                self.emit(client, STOP, 1, "Final reply")
                self.assertEqual(self.answered(client), [("Real question", "Final reply")])

    def test_a_turn_that_only_a_machine_started_is_never_recorded(self):
        self.turn("claude", 1, NOTICE, "Reply to a notice")
        self.turn("claude", 2, REMINDER, "Reply to a reminder")
        self.turn("codex", 1, SUGGESTION, '{"suggestion": "Run the next test"}')
        self.assertEqual(self.answered(), [])
        self.assertTrue(all(q is None for q, _ in self.pairs()))
        self.turn("codex", 2, "Typed by a person", "Answer")
        self.assertEqual(self.answered(), [("Typed by a person", "Answer")])

    def test_a_reminder_in_front_leaves_the_question(self):
        self.turn("claude", 1, REMINDER + "Real question after a reminder", "Final reply")
        self.assertEqual(self.answered(), [("Real question after a reminder", "Final reply")])

    def test_one_private_part_keeps_the_whole_exchange_local(self):
        for n, (first, second, reply) in enumerate([
                ("[private] First", "Second", "Reply"), ("First", "[private] Second", "Reply"),
                ("First", "Second", "password: made-up"), ("My key follows, 密码是", "abcd1234", "Reply")]):
            with self.subTest(first=first, second=second):
                self.emit("claude", PROMPT, n, first)
                self.emit("claude", PROMPT, n, second)
                self.emit("claude", STOP, n, reply)
                self.assertEqual(self.answered(), [])
        self.turn("claude", 9, "Ordinary question", "Ordinary reply")
        self.assertEqual(self.answered(), [("Ordinary question", "Ordinary reply")])

    def test_ordinary_words_about_saving_and_sharing_are_recorded(self):
        for n, text in enumerate(["Do not save the figure yet, rerun first.", "Never share the raw data with the reviewer.",
                                  "Set the token: budget to 8k tokens.", "The bearer beam holds."], 1):
            self.turn("claude", n, text, "Don't log every step.")
        self.assertEqual(len(self.answered()), 4)

    def test_pasted_windows_line_ends_are_recorded_clean(self):
        self.turn("claude", 1, "Pasted\r\ntext\x1b", "Reply\r\nin two lines")
        self.assertEqual(self.answered(), [("Pasted\ntext", "Reply\nin two lines")])

    def test_the_project_comes_from_the_hook_not_the_working_directory(self):
        inside = dict(cwd=str(self.nested), execute_in=self.nested)
        # Claude Code reports the session folder. Its working directory moves, even to another project.
        for n, (session, cwd) in enumerate([(self.root, self.nested), (self.root, self.other), (self.nested, self.nested)], 1):
            os.environ["CLAUDE_PROJECT_DIR"] = str(session)
            self.addCleanup(os.environ.pop, "CLAUDE_PROJECT_DIR", None)
            self.turn("claude", n, f"Question {n}", f"Reply {n}", cwd=str(cwd), execute_in=cwd)
        self.assertEqual(self.answered("claude"), [(f"Question {n}", f"Reply {n}") for n in (1, 2, 3)])
        # Codex reports the session folder as its working directory and ignores the variable of Claude Code.
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.other)
        self.turn("codex", 1, "Codex in a subfolder", "Reply", **inside)
        self.assertEqual(self.answered("codex"), [("Codex in a subfolder", "Reply")])

    def test_other_projects_and_worktrees_are_never_recorded(self):
        worktree = self.root / ".trees" / "one"
        worktree.mkdir(parents=True)
        (worktree / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
        deeper = worktree / "src"
        deeper.mkdir()
        sibling = self.home / "selected project-old"
        sibling.mkdir()
        for place in (self.other, worktree, deeper, sibling, self.home):
            with self.subTest(place=place.name):
                os.environ["CLAUDE_PROJECT_DIR"] = str(place)
                self.addCleanup(os.environ.pop, "CLAUDE_PROJECT_DIR", None)
                self.emit("claude", PROMPT, 1, "Elsewhere", cwd=str(self.root), ok=False)
                self.emit("codex", PROMPT, 1, "Elsewhere", cwd=str(place), execute_in=place, ok=False)
        self.assertEqual(self.rows(), [])

    def test_questions_left_open_by_the_earlier_client_do_not_join_much_later(self):
        # The earlier client left a first message open and answered only the second.
        self.turn("claude", 1, "Answered before the update", "Old reply")
        with hooks.store(self.root) as db, db:
            chat, epoch = db.execute("SELECT chat,epoch FROM turns").fetchone()
            db.execute("UPDATE turns SET seq=5")
            db.execute("INSERT INTO turns(seq,client,chat,asked,question,epoch) VALUES (4,'claude',?,?,?,?)",
                       (chat, "2026-12-20T00:00:00+00:00", "Left open yesterday", epoch))
        self.turn("claude", 2, "Asked after the update", "New reply")
        self.assertEqual(self.answered(), [("Answered before the update", "Old reply"), ("Asked after the update", "New reply")])


# The fixture class brings its own tests along. They already run in their own file.
for name in [n for n in dir(base.DualCapture) if n.startswith("test_")]:
    if name not in vars(Recording):
        setattr(Recording, name, None)

if __name__ == "__main__":
    unittest.main()
