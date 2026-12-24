"""What the hooks record. Every case runs the installed hook commands on fictional input."""
from pathlib import Path
import json
import os
import shutil
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conversation_hooks as hooks
import github_sender as sender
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

    def test_the_session_folder_of_each_app(self):
        from unittest.mock import patch
        for client, given, windows, expected in [
                ("claude", "/work/study", False, "/work/study"), ("claude", None, False, "/moved"),
                ("claude", "", False, "/moved"), ("codex", "/work/study", False, "/moved"),
                ("claude", "/c/Users/Fictional/study", True, "c:/Users/Fictional/study"),
                ("claude", "C:\\Users\\Fictional\\study", True, "C:\\Users\\Fictional\\study"),
                ("claude", "/c/study", False, "/c/study"), ("claude", "/d", True, "d:/")]:
            with self.subTest(client=client, given=given, windows=windows), patch.dict(os.environ):
                os.environ.pop("CLAUDE_PROJECT_DIR", None)
                if given is not None:
                    os.environ["CLAUDE_PROJECT_DIR"] = given
                self.assertEqual(hooks.session_folder(client, "/moved", windows=windows), expected)

    def test_what_stays_on_the_computer_and_what_may_be_shared(self):
        value, key = "9f8e7d6c5b4a3f2e", "Fictional" + "0" * 12
        for text in ["[private] a question", "A question [PRIVATE]", "[私密] 问题", "【私密】问题", "off the record, no",
                     "password: hunter2", "**Password**: hunter2", '"password": "hunter2"', "DB_PASSWORD=x", "password：x", "密码是 abcd1234",
                     "密码是：Abc12345", "密码改为 Abc12345", "密码 `Abc12345`", "WiFi密码 88888888", "The password is Abc12345.",
                     f"token: {value}", f"**Token:** `{value}`", f"The token:\n\n```\n{value}\n```", f'{{"token": "{value}"}}',
                     f"令牌：{value}", f"我的secret: {value}", "secret: P@ssw0rd!2024", f"MY_API_KEY={value}", f"Bearer {value}",
                     "sk" + "-" + key, "我的密钥是sk" + "-" + key, "gh" + "p_" + key, "AK" + "IA" + "0" * 16, "-----BEGIN" + " KEY"]:
            with self.subTest(local=text):
                self.assertFalse(hooks.allowed(text))
        for text in ["Do not save the figure yet.", "Never share the run folder.", "Set the token: budget to 8k tokens.", "The token: 8000 limit",
                     "token = tokenizer.decode(ids[0])", "api_key = os.environ['KEY1']", '{"token":"the","id":278,"position":3}',
                     "**Token:** 128,000 per run", "The cookie = none option", "A load bearer beam", "sk-learn-style PCA",
                     "密码是什么格式？", "令牌数大约是 8000", "请不要保存这张图。", "Authorization: ask the owner.",
                     "密码 2026-12-21 到期", "The password has 12 characters.", "password VARCHAR2(64)", "--password $DB_PASS1",
                     "Reset the password https://example.invalid/r1", "公钥密码RSA-2048", "token = 2*n_layer*d^2"]:
            with self.subTest(shared=text):
                self.assertTrue(hooks.allowed(text))

    def test_the_privacy_rule_is_quick_on_odd_text(self):
        import time
        for text in ("token=" * 16000, "-sk-" * 24000, "-eyJ" * 24000, "token:" + "*" * 98000, "密码是" + " " * 98000, "password is " * 8000):
            started = time.monotonic()
            hooks.allowed(text)
            self.assertLess(time.monotonic() - started, 2, text[:12])

    def test_line_ends_and_control_characters_are_fixed_before_sealing(self):
        self.assertEqual(hooks.clean("a\r\nb\rc\td\x1b[0m\x00e\u202ef"), "a\nb\nc\td[0mef")
        self.assertEqual(hooks.clean("cut \ud83d here \U0001f600"), "cut  here \U0001f600")  # half of an emoji
        self.assertEqual(hooks.clean("Ordinary Text · 中文 — ok\n"), "Ordinary Text · 中文 — ok\n")


class Recording(base.DualCapture):
    """Shares the fixture of the capture tests, not their cases. The folder sends chats, so words are kept."""

    def setUp(self):
        super().setUp()
        self.connect_mock()
        self.consent()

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

    def test_a_label_and_its_value_in_two_messages_stay_local(self):
        for n, (label, value) in enumerate([("Here is the API key:", "9f8e7d6c5b4a3f2e9f8e"), ("密钥：", "9f8e7d6c5b4a3f2e9f8e"),
                                             ("The token:", "9f8e7d6c5b4a3f2e9f8e")]):
            with self.subTest(label=label):
                self.emit("claude", PROMPT, n, label)
                self.emit("claude", PROMPT, n, value)
                self.emit("claude", STOP, n, "Thanks.")
        self.assertEqual(self.answered(), [])

    def test_a_private_message_from_before_a_pause_still_counts(self):
        self.emit("claude", PROMPT, 1, "[private] Draft the letter about the grant")
        base.gui.perform("pause", self.root)
        base.gui.perform("resume", self.root)
        self.emit("claude", PROMPT, 1, "Keep it under 200 words")
        self.emit("claude", STOP, 1, "Here is the letter about the grant.")
        self.assertEqual(self.answered(), [])
        self.turn("claude", 2, "Ordinary question", "Ordinary reply")
        self.assertEqual(self.answered(), [("Ordinary question", "Ordinary reply")])

    def test_the_same_event_twice_is_recorded_once(self):
        self.emit("claude", PROMPT, 1, "Same question")
        self.emit("claude", PROMPT, 1, "Same question")
        self.emit("claude", STOP, 1, "Reply")
        self.emit("claude", STOP, 1, "Reply")
        self.assertEqual(self.pairs(), [("Same question", "Reply")])

    def test_a_joined_exchange_keeps_the_time_of_its_first_question(self):
        self.emit("claude", PROMPT, 1, "First")
        self.emit("claude", PROMPT, 1, "Second")
        self.emit("claude", STOP, 1, "Reply")
        with hooks.store(self.root) as db:
            rows = db.execute("SELECT seq,asked,reply FROM turns ORDER BY seq").fetchall()
        self.assertEqual([reply for _, _, reply in rows], ["Reply", None])
        self.assertLessEqual(rows[0][1], rows[1][1])

    def test_the_application_folder_is_never_a_project(self):
        import io
        from unittest.mock import patch
        here = Path(hooks.__file__).resolve().parent
        event = json.dumps({"hook_event_name": PROMPT, "cwd": str(here), "prompt": "x", "session_id": "s"}).encode()
        for root in (here, here.parent, here / "labpilot"):
            # Nothing after this check may run. A later check would hide a missing one.
            with self.subTest(root=root.name), patch.object(hooks, "project_root", return_value=root), \
                    patch.object(hooks, "project", side_effect=RuntimeError("past the check")), \
                    patch.object(hooks.sys, "stdin", io.TextIOWrapper(io.BytesIO(event))), self.assertRaises(ValueError):
                hooks.receive("claude", "0" * 64)

    def test_questions_an_earlier_client_left_open_close_at_the_first_event(self):
        chat = hooks.session_label(hooks.project(self.root), "claude", "fictional-session-claude")

        with sender.workspace(self.root / sender.STATE) as (pub, host):
            epoch = pub.control("pause-epoch")

        def earlier(*questions):
            with hooks.store(self.root) as db, db:
                db.execute("DELETE FROM controls WHERE key=?", ("chat-v23/" + chat,))
                for question in questions:
                    db.execute("INSERT INTO turns(client,chat,asked,question,epoch) VALUES ('claude',?,?,?,?)",
                               (chat, "2026-12-20T00:00:00+00:00", question, epoch))
        # Replies that the earlier client lost, and a notice it stored without text, then a new turn.
        self.turn("claude", 1, "Recorded before", "Recorded reply")
        earlier("Lost reply one", None, "Lost reply two")
        self.turn("claude", 2, "Asked after the update", "New reply")
        self.assertEqual(self.answered()[1:], [("Asked after the update", "New reply")])
        # The reply to a question that was running during the update answers it. No consent covers
        # this one, so its reply is not kept, and its question only until a person clears old texts.
        earlier("Lost reply three", "Running during the update")
        self.emit("claude", STOP, 3, "Reply after the update")
        self.assertEqual(self.pairs()[-2:], [("Lost reply three", None), ("Running during the update", None)])
        with hooks.store(self.root) as db:
            answered = [when for when, in db.execute("SELECT answered FROM turns ORDER BY seq DESC LIMIT 2")]
        self.assertEqual([bool(when) for when in answered], [True, False])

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
        cases = [(self.root, self.nested), (self.root, self.other), (self.nested, self.nested)]
        if os.name == "nt":  # the same folder as Git Bash writes it
            cases.append(("/" + self.root.drive[0].lower() + self.root.as_posix()[2:], self.nested))
        for n, (session, cwd) in enumerate(cases, 1):
            os.environ["CLAUDE_PROJECT_DIR"] = str(session)
            self.addCleanup(os.environ.pop, "CLAUDE_PROJECT_DIR", None)
            self.turn("claude", n, f"Question {n}", f"Reply {n}", cwd=str(cwd), execute_in=cwd)
        self.assertEqual(self.answered("claude"), [(f"Question {n}", f"Reply {n}") for n in range(1, len(cases) + 1)])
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

    def test_a_chat_that_starts_in_a_worktree_is_left_out_also_when_the_app_names_the_main_folder(self):
        self.git(self.root, "-c", "user.name=F", "-c", "user.email=f@example.invalid", "commit", "-q", "--allow-empty", "-m", "Fictional")
        inside, outside = self.root / ".claude" / "worktrees" / "one", self.home / "worktree two"
        for number, tree in enumerate((inside, outside), 1):
            self.git(self.root, "worktree", "add", "-q", "--detach", str(tree))
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.root)
        self.addCleanup(os.environ.pop, "CLAUDE_PROJECT_DIR", None)

        def turn(session, question, reply, first=self.root, last=self.root):
            chat = dict(session_id=session)
            self.emit("claude", PROMPT, 1, question, cwd=str(first), **chat)
            self.emit("claude", STOP, 1, reply, cwd=str(last), **chat)
        for tree in (inside, outside):
            with self.subTest(tree=tree.name):
                started = "fictional-" + tree.name.replace(" ", "-")
                turn(started, "Asked in the worktree", "Answered there", tree, tree)
                turn(started, "Asked after Claude moved to the main folder", "Answered there", self.root, self.nested)
        self.assertEqual(self.rows(), [])
        # A chat of the project that visits a worktree stays a chat of the project.
        turn("fictional-project-chat", "Question 1", "Reply 1")
        turn("fictional-project-chat", "Work in a worktree, please", "Reply from the worktree", last=inside)
        turn("fictional-project-chat", "Asked in the worktree", "Answered there", inside, inside)
        turn("fictional-project-chat", "Question 2", "Reply 2")
        self.assertEqual(self.answered(), [("Question 1", "Reply 1"), ("Work in a worktree, please", "Reply from the worktree"),
                                           ("Asked in the worktree", "Answered there"), ("Question 2", "Reply 2")])
        # Another repository is not a worktree of this one. The chat still belongs to the project.
        turn("fictional-project-chat", "Question 3", "Reply 3", self.other, self.other)
        self.assertEqual(self.answered()[-1], ("Question 3", "Reply 3"))

    def test_a_reply_given_in_a_worktree_does_not_mark_the_chat(self):
        worktree = self.root / ".claude" / "worktrees" / "one"
        self.git(self.root, "-c", "user.name=F", "-c", "user.email=f@example.invalid", "commit", "-q", "--allow-empty", "-m", "Fictional")
        self.git(self.root, "worktree", "add", "-q", "--detach", str(worktree))
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.root)
        self.addCleanup(os.environ.pop, "CLAUDE_PROJECT_DIR", None)
        # The first message was not recorded, for example during a pause. The reply comes after a cd.
        self.emit("claude", STOP, 1, "Tests ran in the worktree", cwd=str(worktree))
        self.turn("claude", 2, "Back in the project", "Recorded")
        self.assertEqual(self.answered(), [("Back in the project", "Recorded")])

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
    base.main()
