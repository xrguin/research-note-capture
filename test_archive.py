"""Exercise the actual hook commands and timed relay with a fictional in-memory archive."""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent if HERE.name == "member_setup" else HERE))
import test_conversation_hooks as fixtures
import github_sender as sender
import relay_sender as relay


class Terminal(io.StringIO):
    def isatty(self):
        return True


class Archive(unittest.TestCase):
    command = fixtures.Hooks.command
    python = fixtures.Hooks.python
    emit = fixtures.Hooks.emit
    handler = fixtures.Hooks.handler

    def setUp(self):
        fixtures.Hooks.setUp(self)
        self.enterContext(patch.dict(os.environ, HOME=self.env["HOME"]))
        self.python(fixtures.SOURCE, "--install")
        self.python(fixtures.SOURCE, "--hooks", "enable")
        self.pair("Before enrollment")
        self.python(fixtures.SOURCE, "--register-sender", "Bridges", "--include-discussion")
        with sender.registry() as db:
            self.account = sender.sender_id(db)
            workspace, = db.execute("SELECT origin FROM projects").fetchone()
        self.policy = dict(project="Bridges", workspace=workspace, version=1, enabled=1, minutes=5, detail=1)
        self.requests, self.items = [], {}
        self.archive, self.lost = 0, False
        self.enterContext(patch.object(relay, "keyring", return_value="a" * 64))
        self.enterContext(patch.object(relay.secrets, "token_hex", return_value="a" * 64))
        self.enterContext(patch.object(relay, "prompt", return_value="fictional"))
        self.enterContext(patch.object(relay, "request", side_effect=self.endpoint))
        self.clock = self.enterContext(patch.object(relay.time, "time", return_value=1000))
        relay.enroll("https://relay.invalid")

    def pair(self, text="Why repeat?"):
        self.emit("claude", fixtures.ASK, text)
        self.emit("claude", fixtures.STOP, "A support moved. 雪")

    def endpoint(self, url, action, token, data, before=None):
        self.assertEqual(url, "https://relay.invalid")
        self.requests.append(action)
        if action == "enroll":
            return dict(sender=self.account)
        if action == "settings":
            return dict(sender=self.account, routes=[self.policy])
        if action == "ack":
            return dict(version=self.policy["version"])
        if action == "chat-check":
            self.assertEqual(set(data), {"project","workspace","version"})
            return dict(archive=self.archive, version=self.policy["version"])
        self.assertEqual(action, "chat")
        before()
        self.assertEqual(data["question"], "Why repeat?")
        self.assertNotIn("fictional-chat-id", str(data))
        self.assertNotIn("claude-", str(data))
        self.assertNotIn("Before enrollment", str(data))
        text = (f"# {data['client']} · {data['thread']}\n\n## Question · {data['asked']}\n\n    Why repeat?\n\n"
                f"## Answer · {data['answered']}\n\n    A support moved. 雪\n")
        self.assertEqual(self.items.setdefault(data["item"], text), text)
        if self.lost:
            raise relay.DeliveryError("Lost acknowledgment")
        return dict(item=data["item"], digest=hashlib.sha256(text.encode()).hexdigest())

    def review(self, choice="latest", confirmation="SHARE"):
        output = Terminal()
        start = len(self.requests)
        with patch.object(sys, "stdin", Terminal(confirmation+"\n")), patch.object(sys, "stdout", output):
            relay.review_exchange(self.root, choice)
        self.assertEqual(start, len(self.requests))
        return output.getvalue()

    def tick(self, now):
        self.clock.return_value = now
        return relay.send_once()["Bridges"]

    def test_review_before_release_server_off_then_on_retry_and_persistence(self):
        with self.assertRaises(relay.DeliveryError):
            self.review()
        self.pair()
        self.review(confirmation="")
        self.tick(1000)
        self.assertNotIn("chat-check", self.requests)
        self.assertIn("Queued one", self.review())
        self.tick(1299)
        self.assertNotIn("chat-check", self.requests)
        self.assertEqual(self.tick(1300)["archive"], "waiting")
        self.assertNotIn("chat", self.requests)
        self.archive = 1
        self.lost = True
        self.assertTrue(self.tick(1600)["unconfirmed"])
        self.assertTrue(json.loads(self.review("status"))["queued"])
        self.lost = False
        self.assertEqual(self.tick(1900)["archive"], "verified")
        self.tick(2200)
        self.assertEqual(len(self.items), 1)
        self.assertEqual(self.requests.count("chat"), 2)
        self.assertEqual(json.loads(self.review("status")),
                         dict(verified=True, verified_count=1, queued=False, project="Bridges"))
        with self.assertRaises(relay.DeliveryError):
            self.review()

    def test_separate_client_selection_and_receipts(self):
        self.archive = 1
        self.pair()
        with self.assertRaises(relay.DeliveryError):
            self.review("codex")
        self.emit("codex", fixtures.ASK, "Why repeat?")
        self.emit("codex", fixtures.STOP, "A support moved. 雪")
        self.assertIn('"client": "claude"', self.review("claude"))
        with self.assertRaises(relay.DeliveryError):
            self.review("codex")
        self.assertEqual(json.loads(self.review("status"))["verified_count"], 0)
        self.assertEqual(self.tick(1000)["archive"], "verified")
        self.assertEqual(json.loads(self.review("status"))["verified_count"], 1)
        self.assertIn('"client": "codex"', self.review("codex"))
        self.assertEqual(self.tick(1300)["archive"], "verified")
        self.assertEqual(json.loads(self.review("status"))["verified_count"], 2)
        self.assertEqual([text.split()[1] for text in self.items.values()], ["claude", "codex"])

    def test_pause_stop_settings_and_cancel_prevent_retries(self):
        self.archive = 1
        self.pair()
        self.review()
        self.policy["detail"] = 0
        self.tick(1000)
        self.policy["detail"] = 1
        self.python(*fixtures.fixtures.MANAGE, "pause")
        self.assertTrue(self.tick(1300)["unavailable"])
        self.python(*fixtures.fixtures.MANAGE, "resume")
        self.assertTrue(self.tick(1600)["unconfirmed"])
        self.review("cancel")
        self.review()
        self.python(fixtures.SOURCE, "--stop-sharing")
        self.assertTrue(self.tick(1900)["sharing_stopped"])
        self.python(fixtures.SOURCE, "--resume-sharing")
        self.tick(2200)
        self.assertFalse(json.loads(self.review("status"))["queued"])
        self.assertNotIn("chat", self.requests)
        self.assertNotIn("chat-check", self.requests)

    def test_content_change_after_review_or_hook_disable_blocks_delivery(self):
        import sqlite3
        self.archive = 1
        self.pair()
        self.review()
        db = sqlite3.connect(self.root / ".project-monitor/conversations.sqlite")
        with db:
            db.execute("UPDATE turns SET reply='different' WHERE seq=2")
        db.close()
        self.assertTrue(self.tick(1000)["unconfirmed"])
        self.python(fixtures.SOURCE, "--hooks", "disable")
        self.tick(1300)
        self.assertFalse(json.loads(self.review("status"))["queued"])
        self.assertNotIn("chat", self.requests)


if __name__ == "__main__":
    unittest.main()
