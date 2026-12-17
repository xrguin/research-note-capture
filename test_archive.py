"""Exercise the actual hook commands and timed relay with a fictional in-memory archive."""
import base64
import struct
import zlib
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
import chat_extras as extra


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
        self.since = 1234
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
        if action=="connect-project":
            self.assertEqual(data,dict(project="Bridges",workspace=self.policy["workspace"],discussion=1))
            return dict(data,enabled=0)
        if action=="auto-check":
            self.assertEqual(data,dict(project="Bridges",workspace=self.policy["workspace"],version=self.policy["version"]))
            return dict(version=data["version"],since=self.since)
        if action == "history-check":
            expected = dict(project="Bridges",workspace=self.policy["workspace"],version=self.policy["version"])
            if getattr(self, "admin_history", False):
                expected["admin_history"] = True
            self.assertEqual(data, expected)
            return self.job or {"job": None}
        if action == "history-progress":
            self.assertEqual(data["job"],self.job["job"])
            self.progress = data
            if data["done"]:
                self.job = None
            return dict(job=data["job"],done=data["done"])
        if action == "history-chat":
            self.assertEqual(data["job"],self.job["job"])
            self.assertEqual(data["workspace"],self.policy["workspace"])
            self.assertEqual(data["project"],"Bridges")
            action = "chat"
        if action == "upload":
            before()
            self.summary = data
            return dict(path=data["path"], sha=relay.blob_id(data["content"].encode()))
        if action == "attachment":
            before()
            bundle = {k:v for k,v in data.items() if k not in ("version","project")}
            self.assertEqual(data["workspace"],self.policy["workspace"])
            self.assertEqual(data["project"],"Bridges")
            self.assertEqual(bundle["parent"],hashlib.sha256(self.items[data["item"]].encode()).hexdigest())
            self.assertNotIn("plot.png",str(bundle))
            self.assertEqual(getattr(self,"saved",bundle),bundle)
            self.saved=bundle
            if self.lost:
                raise relay.DeliveryError("Lost acknowledgment")
            return dict(item=bundle["item"], digest=extra.checksum(bundle))
        self.assertIn(action, ("chat","auto-chat"))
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


    def auto(self, mode="status", typed="AUTO"):
        out = Terminal()
        with patch.object(sys, "stdin", Terminal(typed+"\n")), patch.object(sys, "stdout", out):
            relay.automatic_consent(self.root,mode)
        return json.loads(out.getvalue()) if mode=="status" else out.getvalue()

    def note(self, client="claude", title="Fictional bridge"):
        self.env["CLAUDE_CODE_SESSION_ID"]="fictional-chat-id"
        self.python(fixtures.fixtures.NOTE, "question", "--auto-chat", client,
                    payload=dict(title=title, question="Which materials?", idea="Try two.",
                                 finding="Open.", next="Compare.", source="Private memo",
                                 url="https://example.invalid/local"))

    def test_summary_links_only_the_matching_consented_client_outside_github(self):
        self.auto("enable")
        self.tick(1000)
        self.pair()
        self.note()
        result = self.tick(1400)
        self.assertEqual(result["verified"], 1)
        self.assertEqual(result["auto_verified"], 1)
        markdown, = self.items.values()
        thread = markdown.split()[3]
        self.assertEqual(self.summary["source"], dict(client="claude", thread=thread))
        self.assertNotIn(thread, self.summary["content"])
        self.assertNotIn("fictional-chat-id", str(self.summary))
        self.assertNotIn("claude-", str(self.summary))
        self.assertNotIn("Why repeat?", self.summary["content"])

    def test_unshared_session_cannot_create_a_summary_link(self):
        self.auto("enable")
        self.tick(1000)
        self.emit("claude", fixtures.ASK, "Why repeat?", session="other-fictional-id")
        self.note()
        self.assertEqual(self.tick(1400)["verified"], 1)
        self.assertNotIn("source", self.summary)

    def test_manual_receipt_allows_only_its_thread(self):
        self.archive = 1
        self.pair()
        self.review()
        self.tick(1000)
        self.note()
        self.assertEqual(self.tick(1400)["verified"], 1)
        markdown, = self.items.values()
        self.assertEqual(self.summary["source"]["thread"], markdown.split()[3])

    def test_auto_two_clients_no_backfill_and_loss(self):
        self.pair("Before consent")
        self.auto("enable","")
        self.tick(1000)
        self.assertNotIn("auto-check", self.requests)
        self.auto("enable")
        self.pair("Before remote activation")
        self.assertFalse(self.auto()["synchronized"])
        self.tick(1100)
        self.assertTrue(self.auto()["synchronized"])
        self.pair()
        self.emit("codex", fixtures.ASK, "Why repeat?")
        self.emit("codex", fixtures.STOP, "A support moved. 雪")
        self.pair("[private] hidden")
        self.pair("Do not upload this")
        self.assertEqual(self.auto()["pending"],2)
        self.assertNotIn("auto-chat",self.requests)
        self.lost=True
        self.assertTrue(self.tick(1300)["unconfirmed"])
        self.assertEqual(len(self.items),1)
        self.lost=False
        self.assertEqual(self.tick(1600)["auto_verified"],2)
        self.assertEqual(self.tick(1900)["auto_verified"],0)
        self.assertEqual(self.auto()["verified_count"],2)
        self.assertEqual(self.auto()["pending"],0)
        self.assertEqual(self.requests.count("auto-chat"),3)
        self.assertEqual(len(self.items),2)
        self.assertEqual(json.loads(self.python(fixtures.SOURCE,"--auto-archive","status"))["verified_count"],2)

    def test_auto_off_reopened_and_local_disable(self):
        self.auto("enable")
        self.tick(1000)
        self.pair("Never backfill this")
        self.since=2222
        self.policy["version"]+=2
        self.tick(1300)
        self.pair("Offline only")
        self.since=0
        self.tick(1600)
        self.assertFalse(self.auto()["synchronized"])
        self.since=3333
        self.tick(1900)
        self.pair()
        self.auto("disable")
        self.tick(2200)
        self.assertNotIn("auto-chat",self.requests)
        self.assertFalse(self.auto()["consent"])

    def test_auto_pause_stop_hook_disable_and_content_change(self):
        import sqlite3
        self.auto("enable")
        self.tick(1000)
        self.pair()
        db=sqlite3.connect(self.root/".project-monitor/conversations.sqlite")
        with db:
            db.execute("UPDATE turns SET reply='edited' WHERE seq=2")
        db.close()
        self.assertTrue(self.tick(1300)["unconfirmed"])
        self.python(*fixtures.fixtures.MANAGE,"pause")
        self.tick(1600)
        self.python(*fixtures.fixtures.MANAGE,"resume")
        self.assertFalse(self.auto()["consent"])
        self.tick(1900)
        self.auto("enable")
        self.tick(2200)
        self.pair()
        self.python(fixtures.SOURCE,"--stop-sharing")
        self.python(fixtures.SOURCE,"--resume-sharing")
        self.tick(2500)
        self.assertFalse(self.auto()["consent"])
        self.auto("enable")
        self.tick(2800)
        self.pair()
        self.python(fixtures.SOURCE,"--hooks","disable")
        self.tick(3100)
        self.assertNotIn("auto-chat",self.requests)

    def test_pending_notes_block_automatic(self):
        self.auto("enable")
        self.tick(1000)
        self.pair()
        with patch.object(sender,"process",return_value={"pending":1,"blocked":0,"discussion":1}):
            self.tick(1300)
        self.assertNotIn("auto-chat", self.requests)
        self.assertEqual(self.auto()["pending"],1)
        self.assertEqual(self.tick(1600)["auto_verified"],1)

    @staticmethod
    def png():
        return (extra.PNG + extra.chunk(b"IHDR",struct.pack(">IIBBBBB",1,1,8,2,0,0,0)) +
                extra.chunk(b"tEXt",b"Author\x00Private metadata") +
                extra.chunk(b"IDAT",zlib.compress(b"\0\x80\x80\x80")) + extra.chunk(b"IEND",b""))

    def attach(self, choice="latest", lines="\n10.1234/fictional\nATTACH\n"):
        out=Terminal()
        with patch.object(sys,"stdin",Terminal(lines)), patch.object(sys,"stdout",out):
            extra.review(self.root,choice)
        return out.getvalue()

    def test_optional_png_references_immutable_approval_and_lost_reply(self):
        self.archive=1
        self.pair()
        with self.assertRaises(relay.DeliveryError):
            self.attach()
        self.review()
        self.assertEqual(self.tick(1000)["archive"],"verified")
        self.assertNotIn("attachment", self.requests)
        self.assertIn("Cancelled", self.attach(lines="\n10.1234/draft\n\n"))
        path=self.root/"plot.png"
        path.write_bytes(self.png())
        self.assertIn("Queued",self.attach(lines="plot.png\nhttps://example.invalid/a 10.1234/other\nATTACH\n"))
        path.write_bytes(b"changed later")
        self.assertTrue(json.loads(self.python(fixtures.SOURCE,"--attach-to-chat","status"))["queued"])
        self.archive=0
        self.assertEqual(self.tick(1300)["attachment"],"waiting")
        self.assertNotIn("attachment",self.requests)
        self.archive=1
        self.lost=True
        self.assertTrue(self.tick(1600)["unconfirmed"])
        self.lost=False
        self.assertEqual(self.tick(1900)["attachment"],"verified")
        self.assertNotIn("attachment",self.tick(2200))
        self.assertEqual(self.requests.count("attachment"),2)
        self.assertEqual(self.saved["references"],["https://example.invalid/a","10.1234/other"])
        self.assertNotIn(b"Private",base64.b64decode(self.saved["png"]))
        self.assertEqual(self.saved["png"],extra.clean_png(self.png())[0])
        self.assertEqual(json.loads(self.attach("status"))["verified_count"],1)
        with self.assertRaises(relay.DeliveryError):
            self.attach()

    def test_auto_chat_without_note_and_explicit_reference_only(self):
        self.archive=1
        self.auto("enable")
        self.tick(1000)
        self.pair()
        self.assertEqual(self.tick(1300)["auto_verified"],1)
        self.assertEqual(len(self.items),1)
        self.assertNotIn("attachment",self.requests)
        self.attach()
        self.assertEqual(self.tick(1600)["attachment"],"verified")
        self.assertEqual(self.saved["png"],"")
        self.assertEqual(self.saved["references"],["10.1234/fictional"])

    def test_attachment_rechecks_registration_pause_cancel_and_stop(self):
        self.archive=1
        self.pair()
        self.review()
        self.tick(1000)
        self.attach()
        self.assertFalse(json.loads(self.attach("cancel"))["queued"])
        self.attach()
        with sender.workspace(self.root/sender.STATE) as (pub,host):
            pub.pause()
        self.tick(1300)
        with sender.workspace(self.root/sender.STATE) as (pub,host):
            pub.pause(False)
        self.assertTrue(self.tick(1600)["unconfirmed"])
        self.assertNotIn("attachment",self.requests)
        self.attach("cancel")
        self.attach()
        self.python(fixtures.SOURCE,"--stop-sharing")
        self.assertFalse(json.loads(self.attach("status"))["queued"])
        self.assertTrue(self.tick(1900)["sharing_stopped"])
        self.assertNotIn("attachment",self.requests)

    def test_figure_no_links_hidden_paths_traversal_invalid_png_or_private_reference(self):
        path=self.root/"plot.png"
        path.write_bytes(self.png())
        (self.root/"link.png").symlink_to(path)
        (self.root/"redirect").symlink_to(self.root)
        for name in ("link.png","redirect/plot.png","../plot.png",str(path),".hidden/file.png","plot.svg"):
            with self.assertRaises((OSError,relay.DeliveryError)):
                extra.read_figure(self.root,name)
        os.link(path,self.root/"hard.png")
        with self.assertRaises(relay.DeliveryError):
            extra.read_figure(self.root,"plot.png")
        for bad in (b"<svg/>",self.png()[:-1],self.png()+b"hidden",extra.PNG+b"junk"*200000):
            with self.assertRaises(relay.DeliveryError):
                extra.clean_png(bad)
        for url in ("file:///home/example","http://example.invalid","https://example.invalid/?token=private",
                    "https://login@example.invalid","https://example.invalid/#secret","javascript:example"):
            with self.assertRaises(relay.DeliveryError):
                extra.reference(url)

    def history_grant(self):
        self.job = dict(job="a"*32,start=0,cutoff=4102444800000)
        with patch.object(sys,"stdout",Terminal()):
            relay.follow_chat_settings(self.root,"https://relay.invalid","Bridges","claude,codex",allow_history=True)
        self.assertTrue(self.auto()["history_allowed"])

    def test_admin_history_requires_fresh_consent_and_preserves_legacy_owner_grants(self):
        self.pair()
        self.history_grant()
        self.assertFalse(self.auto()["admin_history_allowed"])
        self.job["job"] = "admin-" + "b"*32
        # A mistaken response from the server cannot broaden a desktop grant.
        self.assertTrue(self.tick(1000)["unconfirmed"])
        self.assertNotIn("history-chat", self.requests)
        with patch.object(sys, "stdout", Terminal()):
            relay.follow_chat_settings(self.root,"https://relay.invalid","Bridges","claude,codex")
        self.assertFalse(self.auto()["admin_history_allowed"])
        with patch.object(sys, "stdout", Terminal()):
            relay.follow_chat_settings(self.root,"https://relay.invalid","Bridges","claude,codex",allow_admin_history=True)
        self.admin_history = True
        self.assertTrue(self.auto()["admin_history_allowed"])
        self.assertTrue(self.auto()["history_allowed"])
        self.assertEqual(self.tick(1300)["history"]["verified"], 1)
        self.job = dict(job="a"*32,start=0,cutoff=4102444800000)
        self.assertEqual(self.tick(1600)["history"]["existing"], 1)
        self.history_grant()
        self.assertFalse(self.auto()["admin_history_allowed"])
        self.admin_history = False
        self.assertEqual(self.tick(1900)["history"]["existing"], 1)
        self.auto("disable")
        self.assertFalse(self.auto()["history_allowed"])

    def test_admin_history_rechecks_the_grant_before_sending(self):
        self.pair()
        with patch.object(sys, "stdout", Terminal()):
            relay.follow_chat_settings(self.root,"https://relay.invalid","Bridges","claude,codex",allow_admin_history=True)
        self.admin_history = True
        self.job = dict(job="admin-"+"c"*32,start=0,cutoff=4102444800000)
        def cancel(url,action,token,data,before=None):
            response = self.endpoint(url,action,token,data,before)
            if action == "history-check":
                self.job = None
            return response
        with patch.object(relay,"request",side_effect=cancel):
            self.assertTrue(self.tick(1000)["unconfirmed"])
        self.assertFalse(self.items)
        self.assertNotIn("history-chat",self.requests)
        self.python(fixtures.SOURCE,"--stop-sharing")
        self.assertFalse(self.auto()["admin_history_allowed"])

    def test_history_pages_restart_duplicate_receipts_and_ineligible_pairs(self):
        for _ in range(6):
            self.pair()
        self.pair("[private] never send")
        self.pair("Invalid directional control \u202e")
        self.emit("codex",fixtures.ASK,"Why repeat?")
        self.emit("codex",fixtures.STOP,"A support moved. 雪")
        self.emit("claude",fixtures.ASK,"Incomplete question")
        self.history_grant()
        self.pair()
        first = self.tick(1000)
        self.assertEqual(first["auto_verified"],1)
        self.assertEqual(first["history"],dict(done=False,verified=5,existing=0,skipped=0))
        self.assertNotIn("history",self.tick(1299))
        self.assertEqual(self.tick(1300)["history"],dict(done=True,verified=7,existing=1,skipped=1))
        self.assertEqual(len(self.items),8)
        self.assertEqual(self.requests.count("history-chat"),7)
        self.assertNotIn("history",self.tick(1600))
        self.job = dict(job="b"*32,start=0,cutoff=4102444800000)
        self.assertEqual(self.tick(1900)["history"],dict(done=True,verified=0,existing=8,skipped=1))
        self.assertEqual(self.requests.count("history-chat"),7)

    def test_history_retry_checks_authorization_and_stop(self):
        self.pair()
        self.history_grant()
        self.lost = True
        self.assertTrue(self.tick(1000)["unconfirmed"])
        self.assertEqual(len(self.items),1)
        self.lost = False
        self.since = 0
        self.tick(1300)
        self.assertEqual(self.requests.count("history-chat"),1)
        self.since = 1234
        self.assertEqual(self.tick(1600)["history"],dict(done=True,verified=1,existing=0,skipped=0))
        self.assertEqual(len(self.items),1)
        self.assertEqual(self.requests.count("history-chat"),2)
        self.python(fixtures.SOURCE,"--stop-sharing")
        self.assertTrue(self.tick(1900)["sharing_stopped"])
        self.assertFalse(self.auto()["history_allowed"])

    def test_history_permission_separate_cutoff_pause_and_revocation(self):
        self.pair()
        self.auto("enable")
        self.tick(1000)
        self.assertFalse(self.auto()["history_allowed"])
        self.assertNotIn("history-check",self.requests)
        self.history_grant()
        self.job.update(start=4102444800000-604800000)
        self.assertEqual(self.tick(1300)["history"]["verified"],0)
        self.job = dict(job="b"*32,start=0,cutoff=1)
        self.assertEqual(self.tick(1600)["history"]["verified"],0)
        self.python(*fixtures.fixtures.MANAGE,"pause")
        self.assertTrue(self.tick(1900)["unavailable"])
        self.python(*fixtures.fixtures.MANAGE,"resume")
        self.history_grant()
        self.assertEqual(self.tick(2200)["history"]["verified"],0)
        self.auto("disable")
        self.assertFalse(self.auto()["history_allowed"])
        self.auto("enable")
        self.assertFalse(self.auto()["history_allowed"])
        self.assertFalse(self.items)

    def test_history_check_cancellation_before_send_and_bad_ranges(self):
        self.pair()
        self.history_grant()
        self.job.update(start=1)
        self.assertTrue(self.tick(1000)["unconfirmed"])
        self.job.update(start=0)
        def cancel(url,action,token,data,before=None):
            response = self.endpoint(url,action,token,data,before)
            if action == "history-check":
                self.job = None
            return response
        with patch.object(relay,"request",side_effect=cancel):
            self.assertTrue(self.tick(1300)["unconfirmed"])
        self.assertFalse(self.items)
        self.assertNotIn("history-chat",self.requests)

    def test_dashboard_can_choose_detail_later_without_turning_on_chat_uploads(self):
        self.policy.update(minutes=60, detail=0)
        self.since=0
        out=Terminal()
        with patch.object(sys,"stdout",out):
            relay.follow_chat_settings(self.root,"https://relay.invalid","Bridges","claude,codex",allow_history=True)
        self.assertFalse(json.loads(out.getvalue())["synchronized"])
        self.pair()
        self.note()
        self.assertEqual(self.tick(1000)["verified"],1)
        self.assertEqual(set(json.loads(self.summary["content"])["fields"]),set(sender.FIELDS))
        self.assertNotIn("auto-check",self.requests)
        self.assertFalse(self.items)
        initial_path=self.summary["path"]
        self.policy.update(version=2, detail=1)
        self.note(title="Fictional tower")
        result=self.tick(4600)
        self.assertEqual(result["verified"],1,result)
        self.assertNotEqual(self.summary["path"],initial_path)
        self.assertEqual(self.requests.count("upload"),2)
        fields=json.loads(self.summary["content"])["fields"]
        self.assertEqual(fields["question"],"Which materials?")
        self.assertEqual(fields["idea"],"Try two.")
        self.assertNotIn("source",self.summary)
        self.assertFalse(self.items)
        self.assertFalse(self.auto()["synchronized"])

    def test_setup_grant_syncs_only_the_pinned_folder_and_follows_web_without_backfill(self):
        def setup():
            out=Terminal()
            with patch.object(sys,"stdout",out):
                relay.follow_chat_settings(self.root, "https://relay.invalid","Bridges","claude,codex")
            return json.loads(out.getvalue())
        self.policy["enabled"]=0
        self.assertFalse(setup()["synchronized"])
        self.pair("Before the switch")
        self.policy["enabled"]=1
        self.assertTrue(setup()["synchronized"])
        self.pair()
        self.assertTrue(setup()["synchronized"])
        self.assertEqual(self.auto()["pending"],1)
        self.assertFalse(self.items)
        self.assertEqual(self.tick(1000)["auto_verified"],1)
        self.since=0
        self.tick(1300)
        self.assertFalse(self.auto()["synchronized"])
        self.pair("While the website is off")
        self.since=3333
        self.assertEqual(self.tick(1600)["auto_verified"],0)
        self.assertEqual(self.auto()["pending"],0)

    def test_setup_grant_mismatch_cannot_arm_or_send(self):
        for args in [("https://wrong.invalid","Bridges","claude,codex"),
                     ("https://relay.invalid","Other","claude,codex"),
                     ("https://relay.invalid","Bridges","codex")]:
            with self.assertRaises(relay.DeliveryError):
                relay.follow_chat_settings(self.root,*args)
        self.assertEqual(self.requests,["enroll"])
        self.policy["workspace"]="1"*24
        with self.assertRaises(relay.DeliveryError):
            relay.follow_chat_settings(self.root,"https://relay.invalid","Bridges","claude,codex")
        self.assertFalse(self.auto()["consent"])
        self.assertNotIn("auto-check",self.requests)
        self.python(fixtures.SOURCE,"--stop-sharing")
        with self.assertRaises(relay.DeliveryError):
            relay.follow_chat_settings(self.root,"https://relay.invalid","Bridges","claude,codex")

    def test_connect_existing_computer_sends_only_metadata(self):
        with patch.object(sys,"stdout",Terminal()):
            relay.connect_project(self.root, "https://relay.invalid")
        with self.assertRaises(relay.DeliveryError):
            relay.connect_project(self.root,"https://wrong.invalid")
        self.assertEqual(self.requests,["enroll","connect-project"])
        self.python(fixtures.SOURCE,"--stop-sharing")
        with self.assertRaises(relay.DeliveryError):
            relay.connect_project(self.root, "https://relay.invalid")

    def test_first_pair_waits_for_approval_without_credentials(self):
        with sender.registry() as db:
            db.execute("DELETE FROM relay")
        out=Terminal()
        def exchange(origin,action,token,data):
            self.assertEqual(action,"pair-status")
            self.assertEqual(data,{"sender":self.account})
            self.assertNotIn(token,out.getvalue())
            return {"ready":len(calls)>0}
        calls=[]
        with patch.object(sys,"stdin",Terminal()),patch.object(sys,"stdout",out), \
                patch.object(relay,"request",side_effect=exchange),patch.object(relay,"enroll") as enroll, \
                patch.object(relay.time,"sleep",side_effect=calls.append):
            relay.pair("https://relay.invalid",automatic=True)
        self.assertEqual(calls,[10])
        self.assertIn(self.account+".",out.getvalue())
        enroll.assert_called_once()


if __name__ == "__main__":
    unittest.main()
