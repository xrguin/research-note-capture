"""One chat that cannot be sent never holds back the next. Real queue, fictional chats, fake website."""
from datetime import datetime, timezone
from pathlib import Path
import re
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import conversation_hooks as hooks
import github_sender as sender
import gui_actions as gui
import relay_sender as relay
import test_dual_capture as base


class Queue(base.DualCapture):
    """Shares the fixture of the capture tests, not their cases."""

    def setUp(self):
        super().setUp()
        self.connect_mock()
        self.consent()
        self.passes = 0
        self.site = {}      # question → reason of a refusal, or an exception to raise
        self.received = []  # what the fake website stored
        self.offered = []

    def chats(self, *numbers):
        for n in numbers:
            self.turn("claude", n, f"Question {n}", f"Answer {n}")

    def seal_as_before(self, question, answer="Old reply", client="claude"):
        """A chat that an earlier client sealed, with text the present hooks would clean or refuse."""
        with sender.workspace(self.root / sender.STATE) as (pub, host), hooks.store(self.root) as db, db:
            stamp, now = hooks.automatic_stamp(pub), datetime.now(timezone.utc).isoformat()
            chat = hooks.session_label(hooks.project(self.root), client, "fictional-session-" + client)
            seq = db.execute("INSERT INTO turns(client,chat,asked,question,answered,reply,epoch) VALUES (?,?,?,?,?,?,?)",
                             (client, chat, now, question, now, answer, pub.control("pause-epoch"))).lastrowid
            db.executemany("INSERT INTO controls VALUES (?,?)", [
                (f"registration/{seq}", hooks.enrollment(pub)),
                (f"auto-pending/{stamp}/{seq}", hooks.fingerprint(stamp, seq, client, chat, now, question, now, answer))])
            return seq

    def send(self, new_pass=True):
        """One check of the timer: the real plan and the real queue. Only HTTPS is replaced."""
        self.states, self.reports = [], []
        self.passes += new_pass

        def request(origin, action, token, data, before=None):
            if action == "auto-check":
                return {"version": 1, "since": self.since}
            if action == "chat-status":
                self.states.append((data["state"], data.get("reason"), data["pending"]))
                self.reports.append(data)
                return {"version": 1}
            self.assertEqual(action, "auto-chat")
            before()
            self.offered.append(data["question"])
            refusal = next((r for text, r in self.site.items() if text in data["question"]), None)
            if isinstance(refusal, Exception):
                raise refusal
            if refusal:
                raise relay.ChatRejected(refusal)
            self.received.append((data["item"], data["question"], data["answer"]))
            keys = ("workspace", "project", "thread", "item", "client", "asked", "answered", "question", "answer")
            return {"item": data["item"], "digest": relay.chat_payload(*(data[k] for k in keys))[1]}

        info = {"version": 1, "minutes": 60, "auto_verified": 0}
        drains = []
        with patch.object(relay, "request", side_effect=request), patch.object(relay.ChatDrain, "pinned"):
            with sender.registry() as db:
                db.execute("CREATE TABLE IF NOT EXISTS relay_schedule (workspace TEXT PRIMARY KEY, version INTEGER, last_pass INTEGER)")
                db.execute("INSERT OR IGNORE INTO relay_schedule VALUES (?,1,0)", (self.project[3],))
                if new_pass:
                    db.execute("DROP TABLE IF EXISTS relay_chat_schedule")
                relay.plan_chats(db, drains, self.project, self.account, gui.ORIGIN, "fictional", info)
            relay.drain_chats(drains, None, time.monotonic() + 60)
        self.info = info
        return [question for _, question, _ in self.received]

    def aside(self):
        with sender.workspace(self.root / sender.STATE) as (pub, host), hooks.store(self.root) as db:
            return [(row["seq"], row["reason"]) for row in relay.chats_set_aside(db, hooks.automatic_stamp(pub))]

    def test_ordinary_chats_arrive_in_order(self):
        self.chats(1, 2, 3)
        self.assertEqual(self.send(), ["Question 1", "Question 2", "Question 3"])
        self.assertEqual(self.states[-1], ("waiting", None, 0))
        self.assertEqual(self.aside(), [])

    def test_a_chat_the_website_refuses_is_set_aside_and_the_others_arrive(self):
        for number, reason in enumerate(("invalid_upload", "relay_limit")):
            with self.subTest(reason=reason):
                self.received.clear()
                self.site = {"Question 2": reason}
                self.chats(1, 2, 3)
                self.assertEqual(self.send(), ["Question 1", "Question 3"])
                self.assertEqual(self.states[-1][0], "blocked")
                self.assertEqual(self.states[-1][2], 0)
                self.assertEqual(len(self.aside()), number + 1)
                self.assertEqual(self.aside()[-1][1], reason)
        # The first reason stays on the website until someone decides. The chats are not sent again by themselves.
        for new_pass in (False, True):
            self.assertEqual(self.send(new_pass), ["Question 1", "Question 3"])
            self.assertEqual(self.states[-1], ("blocked", "invalid_upload", 0))

    def test_chats_of_antigravity_wait_for_a_website_that_knows_it(self):
        self.site = {"Fictional": "invalid_upload"}
        for n in range(1, 8):
            self.turn("antigravity", n, f"Fictional {n}", "Answer")
        self.chats(8, 9)
        for check in (1, 2):  # one of them asks, and never the same one twice in a row
            self.assertEqual(self.send(), ["Question 8", "Question 9"])
            self.assertEqual(self.offered.pop(0), f"Fictional {check}")
            self.assertEqual(self.states[-1], ("waiting", None, 7))
            self.assertNotIn("Fictional 3", self.offered)
            self.offered.clear()
        self.assertEqual((self.aside(), gui.list_folders()[0]["waiting"]), ([], 7))
        # Leaving Chat asks as for every chat that waits.
        self.assertEqual(gui.perform("mode", self.root, mode="summary"), {"ask": {"waiting": 7}})
        self.site = {"Fictional 5": "invalid_upload"}
        self.assertEqual(sorted(self.send())[:6], [f"Fictional {n}" for n in (1, 2, 3, 4, 6, 7)])
        # It takes the app now, so the refusal concerns this one chat.
        self.assertEqual([reason for _, reason in self.aside()], ["invalid_upload"])

    def test_an_older_website_that_came_back_holds_nothing_else_back(self):
        self.turn("antigravity", 1, "Fictional 1", "Answer")
        self.assertEqual(self.send(), ["Fictional 1"])
        self.site = {"Fictional": "invalid_upload"}
        for n in range(2, 6):
            self.turn("antigravity", n, f"Fictional {n}", "Answer")
        self.chats(8, 9)
        self.assertEqual(self.send(), ["Fictional 1", "Question 8", "Question 9"])
        self.send()
        self.assertEqual(([reason for _, reason in self.aside()], gui.list_folders()[0]["waiting"]), (["invalid_upload"], 3))
        self.site = {}
        self.assertEqual(sorted(self.send()[3:]), ["Fictional 3", "Fictional 4", "Fictional 5"])
        # A note goes without its link then. That of another app is refused as before.
        offered = []

        def request(origin, action, token, data, before=None):
            offered.append(data.get("source", {}).get("client"))
            if data.get("source"):
                raise relay.LinkRefused("Fictional")
            return dict(sha=relay.blob_id(data["content"].encode()), path=data["path"])
        inbox = relay.Relay(gui.ORIGIN, self.account, "0" * 64, 1)
        path = f"inbox/v1/{self.account}/fictional/2026-12-23/CX-0123456789abcdef0123.md"
        with patch.multiple(relay, request=request, keyring=lambda *_: "fictional", PATH=re.compile(".*")):
            inbox.deliver(path, b"Fictional", lambda: None, None, source=dict(client="antigravity", thread="0" * 32))
            with self.assertRaises(relay.LinkRefused):
                inbox.deliver(path, b"Fictional", lambda: None, None, source=dict(client="claude", thread="0" * 32))
        self.assertEqual(offered, ["antigravity", None, "claude"])

    def test_a_note_of_antigravity_has_no_link_before_the_website_took_a_chat(self):
        """The website refuses a note with a link that it does not know, and every note behind it."""
        self.site = {"Fictional": "invalid_upload"}
        self.turn("antigravity", 1, "Fictional 1", "Answer")
        self.turn("claude", 1, "Question 1", "Answer 1")
        self.send()
        def links():
            found = {}
            with sender.workspace(self.root / sender.STATE) as (pub, host), hooks.store(self.root) as db:
                for client, chat in db.execute("SELECT DISTINCT client,chat FROM turns").fetchall():
                    with patch.object(relay.codex_note, "_assignment", return_value=(chat, None)):
                        found[client] = bool(relay.source_link(pub, self.project, None, None, True))
            return found
        self.assertEqual(links(), {"antigravity": False, "claude": True})
        self.site = {}
        self.send()
        self.assertEqual(links(), {"antigravity": True, "claude": True})

    def test_more_than_one_page_of_refused_chats_holds_nothing_back(self):
        self.site = {"Refused": "invalid_upload"}
        for n in range(1, 8):
            self.turn("claude", n, f"Refused {n}", "Answer")
        self.chats(8, 9)
        self.assertEqual(self.send(), ["Question 8", "Question 9"])
        self.assertEqual(len(self.aside()), 7)

    def test_a_conflict_is_tried_on_three_passes(self):
        self.site = {"Question 1": "upload_conflict"}
        self.chats(1, 2)
        self.assertEqual(self.send(), ["Question 2"])
        self.assertEqual(self.states[-1], ("delayed", "upload_conflict", 1))
        self.assertEqual(self.aside(), [])
        self.send(new_pass=False)   # a check between two passes does not count
        self.chats(3)
        self.assertEqual(self.send(), ["Question 2", "Question 3"])
        self.assertEqual(self.aside(), [])
        self.send()
        self.assertEqual([reason for _, reason in self.aside()], ["upload_conflict"])
        self.assertEqual(self.states[-1], ("blocked", "upload_conflict", 0))

    def test_retry_counts_conflicts_from_the_start(self):
        self.site = {"Question 1": "upload_conflict"}
        self.chats(1)
        for _ in range(3):
            self.send()
        (chat, reason), = self.aside()
        gui.perform("retry_chat", self.root, chat=chat)
        self.send()
        self.assertEqual(self.aside(), [])
        self.assertEqual(self.states[-1], ("delayed", "upload_conflict", 1))

    def test_a_sealed_chat_whose_record_is_gone_can_be_kept_local(self):
        seq = self.seal_as_before("Recorded and sealed")
        self.chats(1)
        with hooks.store(self.root) as db, db:
            db.execute("DELETE FROM turns WHERE seq=?", (seq,))
        self.assertEqual(self.send(), ["Question 1"])
        self.assertEqual(self.aside(), [(seq, "seal_changed")])
        self.assertEqual(self.states[-1], ("blocked", "seal_aside", 0))
        folder, = gui.list_folders()
        self.assertEqual([(c["chat"], c["asked"], c["text"]) for c in folder["aside"]], [(seq, None, "")])
        gui.perform("keep_chat", self.root, chat=seq)
        self.send()
        self.assertEqual(self.aside(), [])
        self.assertEqual(self.states[-1], ("waiting", None, 0))

    def test_a_conflict_that_goes_away_is_delivered(self):
        self.site = {"Question 1": "upload_conflict"}
        self.chats(1)
        self.send()
        self.site = {}
        self.assertEqual(self.send(), ["Question 1"])
        self.assertEqual(self.states[-1], ("waiting", None, 0))

    def test_network_and_permission_problems_still_stop_the_pass(self):
        for refusal, reason in ((relay.DeliveryError("offline"), "upload_unconfirmed"),
                                (relay.ChatRejected("access_denied"), "access_denied"),
                                (relay.ChatRejected("relay_error"), "relay_error")):
            with self.subTest(reason=reason):
                self.received.clear()
                self.site = {"Question 2": refusal}
                self.chats(1, 2, 3)
                self.assertEqual(self.send(), ["Question 1"])
                self.assertEqual(self.states[-1], ("delayed", reason, 2))
                self.assertEqual(self.aside(), [])
                self.site = {}
                self.assertEqual(self.send(), ["Question 1", "Question 2", "Question 3"])

    def test_chats_stuck_in_the_earlier_client_arrive_after_the_update(self):
        self.seal_as_before("Pasted with\r\na Windows line end")
        self.chats(1)
        self.assertEqual(self.send(), ["Pasted with\na Windows line end", "Question 1"])

    def test_prompts_no_person_wrote_leave_the_queue_without_an_upload(self):
        self.seal_as_before(hooks.CODEX_SUGGESTION + " Return only JSON.", '{"suggestion": "Next"}', client="codex")
        self.seal_as_before(base.CROSS_SESSION)
        self.chats(1)
        self.assertEqual(self.send(), ["Question 1"])
        self.assertEqual(self.aside(), [])
        self.assertEqual(self.states[-1], ("waiting", None, 0))

    def test_text_the_new_rule_keeps_local_is_set_aside_without_an_upload(self):
        secret = self.seal_as_before("DB_PASSWORD=fictional1")
        self.chats(1)
        self.assertEqual(self.send(), ["Question 1"])
        self.assertEqual(self.aside(), [(secret, "content_filter")])
        self.assertEqual(self.states[-1], ("blocked", "content_aside", 0))

    def test_changed_and_oversized_chats_are_set_aside(self):
        changed = self.seal_as_before("Sealed text")
        with hooks.store(self.root) as db, db:
            db.execute("UPDATE turns SET reply='Edited later' WHERE seq=?", (changed,))
        large = self.seal_as_before("Long log\n" + "line of a fictional log\n" * 3500)
        self.chats(1)
        self.assertEqual(self.send(), ["Question 1"])
        self.assertEqual(self.aside(), [(changed, "seal_changed"), (large, "markdown_limit")])
        self.assertEqual(self.states[-1], ("blocked", "seal_aside", 0))

    def test_a_clock_that_ran_backwards_does_not_block(self):
        seq = self.seal_as_before("Asked before a clock change")
        with sender.workspace(self.root / sender.STATE) as (pub, host), hooks.store(self.root) as db, db:
            stamp = hooks.automatic_stamp(pub)
            db.execute("UPDATE turns SET answered='2026-01-01T00:00:00+00:00' WHERE seq=?", (seq,))
            row = db.execute("SELECT seq,client,chat,asked,question,answered,reply FROM turns WHERE seq=?", (seq,)).fetchone()
            db.execute("UPDATE controls SET value=? WHERE key=?", (hooks.fingerprint(stamp, *row), f"auto-pending/{stamp}/{seq}"))
        self.assertEqual(self.send(), ["Asked before a clock change"])

    def test_retry_sends_a_chat_once_and_keep_local_never(self):
        self.site = {"Question 1": "invalid_upload", "Question 2": "invalid_upload"}
        self.chats(1, 2, 3)
        self.send()
        (first, _), (second, _) = self.aside()
        self.assertIn("next", gui.perform("retry_chat", self.root, chat=first))
        self.assertIn("this computer", gui.perform("keep_chat", self.root, chat=second))
        self.assertEqual(self.aside(), [])
        self.site = {}
        self.assertEqual(self.send(), ["Question 3", "Question 1"])
        self.send()
        self.assertEqual(len(self.received), 2)
        self.assertEqual(len({item for item, _, _ in self.received}), 2)
        self.assertEqual(self.states[-1], ("waiting", None, 0))
        # Keeping a chat local leaves it in the local history.
        self.assertIn(("claude", "Question 2", "Answer 2"), self.rows())
        for action, chat in (("retry_chat", second), ("keep_chat", 999), ("retry_chat", "1"), ("keep_chat", True)):
            with self.assertRaises(gui.GuiError):
                gui.perform(action, self.root, chat=chat)

    def test_the_local_dashboard_lists_chats_set_aside(self):
        self.site = {"Question 2": "invalid_upload"}
        self.turn("claude", 1, "Question 1", "Answer 1")
        self.turn("codex", 1, "Question 2 " + "with many more words " * 20, "Answer 2")
        self.send()
        folder, = gui.list_folders()
        chat, = folder["aside"]
        self.assertEqual((chat["client"], chat["reason"]), ("codex", "invalid_upload"))
        self.assertTrue(chat["text"].startswith("Question 2 with many") and len(chat["text"]) <= 90)
        self.assertRegex(chat["asked"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$")
        self.assertEqual(set(chat), {"chat", "client", "asked", "reason", "text"})

    def test_the_local_dashboard_does_not_repeat_text_that_the_filter_keeps(self):
        self.seal_as_before("DB_PASSWORD=fictional1")
        self.send()
        folder, = gui.list_folders()
        chat, = folder["aside"]
        self.assertEqual((chat["reason"], chat["text"]), ("content_filter", ""))
        self.assertNotIn("fictional1", str(folder))

    def test_the_local_page_accepts_only_a_listed_chat_after_review(self):
        import dashboard
        self.site = {"Question 1": "invalid_upload"}
        self.chats(1)
        self.send()
        session = dashboard.Session(gui, None)
        row, = session.handle({"action": "list"})["rows"]
        chat = row["aside"][0]["chat"]
        good = dict(action="retry_chat", key=row["key"], chat=chat, confirmed=True)
        for bad in (dict(good, chat=str(chat)), dict(good, chat=True), dict(good, confirmed=False), dict(good, extra=1),
                    dict(good, key="unknown"), {k: v for k, v in good.items() if k != "chat"}):
            with self.subTest(bad=bad), self.assertRaises(dashboard.Problem):
                session.handle(bad)
        self.assertEqual(len(self.aside()), 1)

        def finish(data):
            session.handle(data)
            for _ in range(400):
                state = session.handle({"action": "status"})
                if state["state"] != "busy":
                    return state
                time.sleep(.02)
            self.fail("The action did not finish")
        self.assertIn("next sending", finish(good)["message"])
        self.assertEqual(self.aside(), [])
        self.assertIn("no longer in the list", finish(dict(good, action="keep_chat"))["error"])

    def test_a_question_from_before_the_consent_never_joins_a_sent_chat(self):
        self.emit("claude", base.hooks.PROMPT, 1, "Asked under an earlier consent")
        time.sleep(.01)
        self.consent()
        self.emit("claude", base.hooks.PROMPT, 1, "Asked under the present consent")
        self.emit("claude", base.hooks.STOP, 1, "Reply to both")
        self.assertEqual(self.send(), ["Asked under the present consent"])
        self.emit("claude", base.hooks.PROMPT, 2, "Only under the earlier consent")
        time.sleep(.01)
        self.consent()
        self.emit("claude", base.hooks.STOP, 2, "Reply under the present consent")
        self.assertEqual(self.send(), ["Asked under the present consent"])

    def test_a_website_clock_ahead_of_this_computer_holds_nothing_back(self):
        # Five seconds leave room for a slow first hook, such as on Windows under load.
        self.since = int(datetime.now(timezone.utc).timestamp() * 1000) + 5000
        with patch.object(relay, "auto_policy", return_value=self.since):
            self.assertTrue(relay.sync_automatic(self.project, self.account, gui.ORIGIN, "fictional", 1, True))
        self.chats(1)  # before the moment of the website, by this computer's clock
        with hooks.store(self.root) as db:
            asked, = db.execute("SELECT asked FROM turns WHERE question='Question 1'").fetchone()
        if datetime.fromisoformat(asked).timestamp() * 1000 >= self.since:
            self.skipTest("The first hook took longer than five seconds")
        time.sleep(max(0, self.since / 1000 - time.time() + 0.1))
        # The chat stays local, and the report names no newest chat, which the website would refuse.
        self.assertEqual(self.send(), [])
        self.assertEqual(self.states[-1], ("waiting", None, 0))
        self.assertIsNone(self.reports[-1]["captured"])
        self.chats(2, 3)
        self.assertEqual(self.send(), ["Question 2", "Question 3"])
        self.assertEqual(self.states[-1], ("waiting", None, 0))
        self.assertEqual(self.aside(), [])
        # The website refuses a report whose newest chat lies before its start of sharing.
        self.assertGreaterEqual(self.reports[-1]["captured"], self.since)

    def test_ending_consent_drops_the_list_and_sends_nothing(self):
        self.site = {"Question 1": "invalid_upload"}
        self.chats(1)
        self.send()
        chat, = self.aside()
        gui.perform("unshare", self.root)
        folder, = gui.list_folders()
        self.assertEqual(folder.get("aside", []), [])
        with self.assertRaises(gui.GuiError):
            gui.perform("retry_chat", self.root, chat=chat[0])
        self.assertEqual(self.received, [])


# The fixture class brings its own tests along. They already run in their own file.
for name in [n for n in dir(base.DualCapture) if n.startswith("test_")]:
    if name not in vars(Queue):
        setattr(Queue, name, None)

if __name__ == "__main__":
    base.main()
