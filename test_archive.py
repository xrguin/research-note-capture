"""Exercise the actual hook commands and timed relay with a fictional in-memory archive."""
import base64
import struct
import zlib
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import sys
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent if HERE.name == "member_setup" else HERE))
import test_conversation_hooks as fixtures
import github_sender as sender
import relay_sender as relay
import chat_extras as extra
import project_timer
from test_sender import UserManager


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
        self.requests, self.items, self.status_reports = [], {}, []
        self.archive, self.lost = 0, False
        self.send_request = None
        self.since = 1234
        self.enterContext(patch.object(relay, "keyring", return_value="a" * 64))
        self.enterContext(patch.object(relay.secrets, "token_hex", return_value="a" * 64))
        self.enterContext(patch.object(relay, "prompt", return_value="fictional"))
        self.enterContext(patch.object(relay, "request", side_effect=self.endpoint))
        # Only the sender's clock is fictional. A global sleep patch also
        # intercepts subprocess waits for local Git and can simulate a policy
        # change before the intended HTTP 429 has even happened.
        self.enterContext(patch.object(relay, "time", Mock(wraps=relay.time)))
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
            if "start_hourly" in data:
                self.assertEqual(data.pop("start_hourly"), 1)
                self.assertEqual(data, dict(project="Bridges", workspace=self.policy["workspace"], discussion=1))
                return dict(data, enabled=self.policy["enabled"])
            self.assertEqual(data,dict(project="Bridges",workspace=self.policy["workspace"],discussion=1))
            return dict(data,enabled=0)
        if action=="auto-check":
            self.assertEqual(data,dict(project="Bridges",workspace=self.policy["workspace"],version=self.policy["version"]))
            return dict(version=data["version"],since=self.since)
        if action == "chat-status":
            before()
            self.assertEqual(set(data)-{"request_id","reason"}, {"version","project","workspace","since","captured","oldest","pending","state"})
            if data["since"] != self.since:
                raise ValueError("stale status")
            self.assertEqual((data["workspace"],data["project"],data["since"]),
                             (self.policy["workspace"],self.policy["project"],self.since))
            self.status_reports.append(data)
            if data.get("request_id") == "" and self.send_request:
                return dict(self.send_request)
            if data.get("request_id"):
                self.assertEqual(data["request_id"],self.send_request["request_id"])
                if data["state"] in ("waiting","blocked"):
                    self.send_request=None
            return dict(version=data["version"])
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

    def test_auto_sends_one_sided_rows_without_waiting_for_a_pair(self):
        import conversation_hooks as hooks
        sent = []
        def collect(url, action, token, data, before=None):
            if action != "auto-chat":
                return self.endpoint(url, action, token, data, before)
            before()
            def indent(value):
                return "    " + value.replace("\n", "\n    ")
            text = (f"# {data['client']} · {data['thread']}\n\n## Question · {data['asked']}\n\n"
                    + indent(data["question"]) + f"\n\n## Answer · {data['answered']}\n\n"
                    + indent(data["answer"]) + "\n")
            sent.append((data["question"], data["answer"]))
            return dict(item=data["item"], digest=hashlib.sha256(text.encode()).hexdigest())
        self.auto("enable")
        self.tick(1000)
        with patch.object(relay, "request", side_effect=collect):
            self.emit("claude", fixtures.ASK, "First question")
            self.emit("claude", fixtures.ASK, "Second question, sent before any reply")
            self.emit("claude", fixtures.STOP, "Answer to both")
            self.emit("claude", fixtures.ASK, "<task-notification>machine")
            self.emit("claude", fixtures.STOP, "Result after the background task")
            self.emit("claude", fixtures.STOP, "Replayed stop")
            self.emit("claude", fixtures.ASK, "[private] hidden")
            self.emit("claude", fixtures.STOP, "protected answer")
            self.emit("claude", fixtures.ASK, "<task-notification>machine")
            self.emit("claude", fixtures.STOP, "protected follow-up")
            self.assertEqual(self.auto()["pending"], 3)
            self.assertEqual(self.tick(1300)["auto_verified"], 3)
            self.assertEqual(self.tick(1600)["auto_verified"], 0)
        self.assertEqual(sorted(sent), sorted([
            ("First question", hooks.NO_REPLY),
            ("Second question, sent before any reply", "Answer to both"),
            (hooks.NO_QUESTION, "Result after the background task")]))
        self.assertEqual(self.auto()["pending"], 0)
        stored = (self.root / hooks.DB).read_bytes()
        for value in (b"machine", b"Replayed stop", b"protected"):
            self.assertNotIn(value, stored)

    def queue_pairs(self, count, *, question="Why repeat?"):
        import conversation_hooks as hooks
        with sender.workspace(self.root/sender.STATE) as (pub,_), hooks.store(self.root) as db, db:
            for _ in range(count):
                for event in (dict(hook_event_name=hooks.PROMPT,prompt=question),
                              dict(hook_event_name=hooks.STOP,last_assistant_message="A support moved. 雪")):
                    hooks.record(db,"claude","claude-"+"b"*16,event,pub.control("pause-epoch"),
                                 hooks.enrollment(pub),hooks.automatic_stamp(pub))

    def request_now(self, **changes):
        self.send_request=dict(project="Bridges", workspace=self.policy["workspace"],version=self.policy["version"],
                               since=self.since,request_id="b"*32)
        self.send_request.update(changes)

    def test_now_drains_only_chats_early_and_preserves_normal_deadline(self):
        self.auto("enable")
        self.policy["minutes"]=120
        self.tick(1000)
        self.queue_pairs(12)
        self.request_now()
        relay.send_once(settings_only=True)
        self.assertFalse(self.items)
        self.assertTrue(self.send_request)
        self.clock.return_value=1300
        scope=("https://relay.invalid",self.account,"Bridges",self.policy["workspace"])
        result=relay.send_once(scope=scope)["Bridges"]
        self.assertFalse(result["due"])
        self.assertEqual(result["auto_verified"],12)
        self.assertIsNone(self.send_request)
        self.assertEqual(self.status_reports[-1]["state"],"waiting")
        self.assertFalse(set(self.requests) & {"upload","chat","attachment"})
        self.queue_pairs(1)
        self.assertFalse(self.tick(8199)["due"])
        self.assertEqual(len(self.items),12)
        self.assertEqual(self.tick(8200)["auto_verified"],1)

    def test_now_replay_after_lost_ack_cannot_scoop_up_new_turns(self):
        self.auto("enable")
        self.tick(1000)
        self.queue_pairs(1)
        self.request_now()
        def lose_finish(url,action,token,data,before=None):
            if action=="chat-status" and data.get("request_id") and data["state"]=="waiting":
                raise relay.DeliveryError("lost final report")
            return self.endpoint(url,action,token,data,before)
        with patch.object(relay,"request",side_effect=lose_finish):
            self.assertTrue(self.tick(1010)["chat_status_unconfirmed"])
        self.assertEqual(len(self.items),1)
        self.queue_pairs(1)
        self.assertEqual(self.tick(1020)["auto_verified"],0)
        self.assertEqual(self.auto()["pending"],1)
        self.assertIsNone(self.send_request)
        self.request_now(request_id="c"*32)
        self.assertEqual(self.tick(1030)["auto_verified"],1)
        self.assertEqual(len(self.items),2)

    def test_now_refuses_wrong_folder_version_consent_and_unknown_fields(self):
        self.auto("enable")
        self.tick(1000)
        self.queue_pairs(1)
        for bad in [dict(workspace="9"*24),dict(project="Other"),dict(version=7),dict(since=12),
                    dict(request_id="send-all"),dict(extra="history")]:
            self.request_now(**bad)
            self.assertTrue(self.tick(1050)["chat_status_unconfirmed"])
        self.assertFalse(self.items)
        self.assertEqual(self.auto()["pending"],1)

    def test_now_drains_chats_with_pending_note_and_preserves_summary_deadline(self):
        self.auto("enable")
        self.tick(1000)
        self.queue_pairs(7)
        self.note()
        self.request_now()
        result=self.tick(1010)
        self.assertEqual((result["chat_request"],result["auto_verified"]),("received",7))
        self.assertEqual(self.status_reports[-1]["state"],"waiting")
        self.assertFalse(set(self.requests) & {"upload","chat","attachment"})
        self.assertEqual(self.auto()["pending"],0)
        self.assertIsNone(self.send_request)
        self.assertEqual(self.tick(1300)["verified"],1)
        self.assertEqual(self.requests.count("auto-chat"),7)

    def test_now_empty_request_and_disabled_route_cannot_start_later_sends(self):
        self.auto("enable")
        self.tick(1000)
        self.request_now()
        self.assertEqual(self.tick(1010)["auto_verified"],0)
        self.assertIsNone(self.send_request)
        self.queue_pairs(1)
        self.tick(1020)
        self.request_now(request_id="f"*32)
        self.policy.update(enabled=0)
        self.tick(1030)
        self.assertTrue(self.send_request)
        self.assertFalse(self.items)

    def test_entire_due_queue_goes_once_and_new_arrivals_keep_the_web_interval(self):
        self.policy.update(minutes=120)
        self.auto("enable")
        self.tick(1000)
        self.queue_pairs(13)
        self.assertFalse(self.tick(8199)["due"])
        self.assertFalse(self.items)
        self.assertEqual(self.status_reports[-1]["pending"],13)
        self.assertEqual(self.status_reports[-1]["state"],"waiting")
        def arriving(url,action,token,data,before=None):
            if action=="auto-chat" and not self.items:
                self.queue_pairs(1)  # An active hook can record during HTTPS.
            return self.endpoint(url,action,token,data,before)
        with patch.object(relay,"request",side_effect=arriving):
            result=self.tick(8200)
        self.assertEqual((result["auto_verified"],result["chat_pending"]),(13,1))
        self.assertEqual(len(self.items),13)
        self.assertEqual(self.auto()["pending"],1)
        self.assertEqual(self.status_reports[-1]["pending"],1)
        self.assertTrue(self.status_reports[-1]["captured"])
        self.assertFalse(self.tick(15399)["due"])
        self.assertEqual(self.tick(15400)["auto_verified"],1)
        self.assertEqual(self.status_reports[-1]["pending"],0)
        self.assertIsNone(self.status_reports[-1]["oldest"])
        self.assertEqual(len(self.items),14)
        self.assertEqual(self.auto()["verified_count"],14)

    def test_lost_reply_in_second_page_resumes_only_unfinished_work_on_next_check(self):
        self.policy.update(minutes=300)
        self.auto("enable")
        self.tick(1000)
        self.queue_pairs(8)
        def lost_once(url,action,token,data,before=None):
            if action=="auto-chat":
                self.lost=len(self.items)==6
            return self.endpoint(url,action,token,data,before)
        with patch.object(relay,"request",side_effect=lost_once):
            self.assertTrue(self.tick(19000)["unconfirmed"])
        self.assertEqual(len(self.items),7)
        self.assertEqual(self.status_reports[-1]["state"],"delayed")
        self.assertEqual(self.status_reports[-1]["reason"],"upload_unconfirmed")
        self.lost=False
        self.queue_pairs(1)
        self.assertEqual(self.auto()["pending"],3)
        self.assertNotIn("auto_verified",relay.send_once(settings_only=True)["Bridges"])
        restart=self.tick(19300)
        self.assertFalse(restart["due"])
        self.assertEqual(restart["auto_verified"],2)
        self.assertEqual(self.auto()["pending"],1)
        self.assertEqual(self.requests.count("auto-chat"),9)
        self.assertEqual(self.tick(37000)["auto_verified"],1)
        self.assertEqual(len(self.items),9)

    def test_fair_rounds_continue_across_busy_windows_but_bound_stalls(self):
        order = []
        class Queue:
            def __init__(self, name, length):
                self.name, self.remaining = name, length
                self.info = dict(auto_verified=0)
            def page(self, scope, deadline):
                order.append(self.name)
                if self.remaining == -1:
                    raise relay.ChatThrottled("stalled")
                self.remaining -= 1
                self.info["auto_verified"] += 1
                if self.name == "A" and self.remaining:
                    raise relay.ChatThrottled("busy")
                return self.remaining > 0
            def delay(self, scope, reason):
                self.delayed = reason
        a,b,stuck = Queue("A",5),Queue("B",2),Queue("C",-1)
        with patch.object(relay.time, "sleep") as sleep:
            relay.drain_chats([a,b],None,float("inf"))
            self.assertEqual(order, list("ABABAAA"))
            self.assertEqual(sleep.call_count,4)
            relay.drain_chats([stuck],None,float("inf"))
            self.assertEqual(stuck.delayed,"rate_limit")
            self.assertEqual(sleep.call_count,6)

    def test_429_yields_registry_and_rechecks_scope_and_policy(self):
        self.auto("enable")
        self.tick(1000)
        self.queue_pairs(7)
        limited=[]
        def throttle(url,action,token,data,before=None):
            if action=="auto-chat" and not limited and len(self.items)==5:
                limited.append(True)
                raise relay.ChatThrottled("fictional throttle")
            return self.endpoint(url,action,token,data,before)
        def switch_off(seconds):
            self.assertEqual(limited, [True])
            with sender.registry() as db:
                self.assertEqual(sender.sender_id(db),self.account)
            self.since=0
        with patch.object(relay,"request",side_effect=throttle), patch.object(relay.time,"sleep",side_effect=switch_off):
            self.assertTrue(self.tick(1300)["unconfirmed"])
        self.assertEqual(len(self.items),5)
        self.assertEqual(self.auto()["pending"],2)
        self.tick(1600)
        self.assertFalse(self.auto()["synchronized"])
        self.assertEqual(len(self.items),5)

    def test_timer_continuation_keeps_original_pin_and_handles_throttle(self):
        self.policy.update(minutes=120)
        self.auto("enable")
        self.tick(1000)
        self.queue_pairs(11)
        scope=("https://relay.invalid",self.account,"Bridges",self.policy["workspace"])
        self.clock.return_value=8200
        limited=[]
        def throttle(url,action,token,data,before=None):
            if action=="auto-chat" and not limited:
                limited.append(True)
                raise relay.ChatThrottled("fictional throttle")
            return self.endpoint(url,action,token,data,before)
        with patch.object(relay,"request",side_effect=throttle), patch.object(relay.time,"sleep") as sleep:
            self.assertEqual(relay.send_once(scope=scope)["Bridges"]["auto_verified"],11)
            sleep.assert_called_once()
        self.assertEqual(len(self.items),11)
        self.queue_pairs(6)
        self.clock.return_value=15400
        with patch.object(relay.time,"monotonic",side_effect=lambda: 200 if len(self.items)>=16 else 0):
            self.assertTrue(relay.send_once(scope=scope)["Bridges"]["unconfirmed"])
        self.assertEqual(self.auto()["pending"],1)
        self.assertEqual(self.status_reports[-1]["reason"],"time_budget")
        self.clock.return_value=15700
        self.assertEqual(relay.send_once(scope=scope)["Bridges"]["auto_verified"],1)
        self.assertEqual(len(self.items),17)

    def test_oversized_chat_remains_pending_while_next_eligible_items_are_delivered(self):
        self.auto("enable")
        self.tick(1000)
        self.queue_pairs(1,question="x"*68000)
        self.queue_pairs(6)
        self.note()
        self.request_now()
        result=self.tick(1300)
        self.assertEqual(result["verified"],1)
        self.assertEqual(self.status_reports[-1]["reason"],"markdown_limit")
        self.assertEqual(self.status_reports[-1]["request_id"],"b"*32)
        self.assertTrue(result["unconfirmed"])
        self.assertEqual(result["auto_verified"],6)
        self.assertEqual(self.status_reports[-1]["state"],"blocked")
        self.assertEqual(self.status_reports[-1]["pending"],1)
        self.assertEqual(self.auto()["verified_count"],6)

    def test_status_outage_does_not_change_a_delivery_receipt(self):
        self.auto("enable")
        self.tick(1000)
        self.queue_pairs(2)
        def unavailable(url,action,token,data,before=None):
            if action=="chat-status":
                raise relay.DeliveryError("status unavailable")
            return self.endpoint(url,action,token,data,before)
        with patch.object(relay,"request",side_effect=unavailable):
            result=self.tick(1300)
        self.assertTrue(result["chat_status_unconfirmed"])
        self.assertEqual(result["auto_verified"],2)
        self.assertEqual(self.auto()["pending"],0)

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

    def test_legacy_sealed_task_notice_does_not_block_the_next_real_exchange(self):
        import re
        import conversation_hooks as hooks
        self.auto("enable")
        self.tick(1000)
        with patch.object(hooks,"NOTICE",re.compile("(?!)")):
            # Simulate a pending row from the version before the filter.
            with sender.workspace(self.root/sender.STATE) as (pub,_), hooks.store(self.root) as db, db:
                for event in (dict(hook_event_name=hooks.PROMPT,prompt="<task-notification>machine"),
                              dict(hook_event_name=hooks.STOP,last_assistant_message="agent reply")):
                    hooks.record(db,"claude","claude-"+"a"*16,event,pub.control("pause-epoch"),
                                 hooks.enrollment(pub),hooks.automatic_stamp(pub))
        self.pair()
        self.assertEqual(self.tick(1300)["auto_verified"],1)
        self.assertEqual(self.requests.count("auto-chat"),1)
        self.assertEqual(self.auto()["pending"],0)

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
        self.assertEqual(self.status_reports[-1]["reason"],"seal_changed")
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

    def test_summary_retries_cannot_advance_or_postpone_automatic_chats(self):
        self.policy["minutes"]=120
        self.auto("enable")
        self.tick(1000)
        self.queue_pairs(7)
        self.note()
        with patch.object(sender,"process",side_effect=[
                dict(pending=1,blocked=1,discussion=True),relay.DeliveryError("private error"),
                dict(pending=1,blocked=0,unconfirmed=True,discussion=True)]):
            self.assertEqual(self.tick(8200)["auto_verified"],7)
            self.queue_pairs(1)
            self.assertTrue(self.tick(8500)["unavailable"])
            self.assertTrue(self.tick(8800)["unconfirmed"])
        self.assertEqual(self.tick(9100)["verified"],1)
        self.assertEqual(self.auto()["pending"],1)
        self.assertNotIn("auto_verified",self.tick(15399))
        result=self.tick(15400)
        self.assertFalse(result["due"])
        self.assertEqual(result["auto_verified"],1)
        self.assertEqual(self.requests.count("auto-chat"),8)
        self.assertNotIn("private error",str(self.status_reports))

    def test_chat_failure_does_not_hold_summary_and_retry_does_not_duplicate_it(self):
        self.auto("enable")
        self.tick(1000)
        self.pair()
        self.note()
        self.request_now()
        def reject(url,action,token,data,before=None):
            if action=="auto-chat":
                before()
                raise relay.ChatRejected("upload_conflict")
            return self.endpoint(url,action,token,data,before)
        with patch.object(relay,"request",side_effect=reject), patch.object(
                relay,"source_link",side_effect=OSError("private path")):
            self.assertEqual(self.tick(1300)["verified"],1)
        self.assertNotIn("source",self.summary)
        self.assertEqual(self.status_reports[-1]["reason"],"upload_conflict")
        self.assertEqual(self.auto()["pending"],1)
        self.assertEqual(self.tick(1301)["auto_verified"],1)
        self.assertNotIn("reason",self.status_reports[-1])
        self.assertEqual(self.requests.count("upload"),1)

    def test_upgrade_seeds_chat_clock_and_reviewed_chat_is_independent(self):
        self.pair()
        self.review()
        self.archive=1
        with patch.object(sender,"process",side_effect=relay.DeliveryError("unavailable")):
            self.assertEqual(self.tick(1000)["archive"],"verified")
        self.tick(1010)
        self.auto("enable")
        self.tick(1011)
        self.queue_pairs(1)
        self.assertNotIn("auto_verified",self.tick(1309))
        self.assertEqual(self.tick(1310)["auto_verified"],1)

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

    def test_old_permission_is_inert_and_new_turns_still_sync(self):
        self.pair("Earlier local question")
        self.auto("enable")
        with sender.workspace(self.root/sender.STATE) as (pub, _):
            pub.set_control("archive/history/permission", "admins/"+relay._sha(pub.control(sender.AUTO_GRANT)))
        self.tick(1000)
        self.assertFalse(self.items)
        self.pair()
        self.assertEqual(self.tick(1300)["auto_verified"], 1)
        self.assertEqual(len(self.items), 1)
        self.assertNotIn("Earlier local question", next(iter(self.items.values())))
        self.assertFalse(any(a.startswith(("history-", "native-")) for a in self.requests))
        self.assertNotIn("history_allowed", self.auto())

    def test_dashboard_can_choose_detail_later_without_turning_on_chat_uploads(self):
        self.policy.update(minutes=60, detail=0)
        self.since=0
        out=Terminal()
        with patch.object(sys,"stdout",out):
            relay.follow_chat_settings(self.root,"https://relay.invalid","Bridges","claude,codex")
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

    def test_timer_first_delivery_is_chat_only_after_empty_first_check(self):
        home = Path(self.env["HOME"])
        manager = UserManager(home)
        url = "https://relay.invalid"
        self.policy.update(detail=0, minutes=60)
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(home / ".config")), \
                patch.object(project_timer, "systemctl", side_effect=manager), patch("builtins.print"):
            relay.connect_project(self.root, url, join_timer=True, setup_discussion="Bridges", ensure_sender=True)
            relay.follow_chat_settings(self.root, url, "Bridges", "claude,codex")
        self.assertTrue(manager.active and manager.enabled)
        unit = (manager.folder / "project-monitor-send.service").read_text()
        argv = shlex.split(unit.split("ExecStart=")[1].splitlines()[0])
        self.assertEqual(argv[:4], [sys.executable, "-I", "-B", str(Path(project_timer.__file__).resolve())])
        self.assertEqual(argv[4:], ["--tick", url, self.account, "Bridges", self.policy["workspace"]])
        def tick(at):
            self.clock.return_value = at
            with patch.object(sys, "argv", argv[3:]):
                project_timer.main()
        tick(1000)
        self.assertFalse(self.items)
        self.assertNotIn("upload", self.requests)
        self.policy.update(version=2, detail=1)
        tick(1300)
        self.assertTrue(self.auto()["synchronized"])
        self.pair()
        self.emit("codex", fixtures.ASK, "Why repeat?")
        self.emit("codex", fixtures.STOP, "A support moved. 雪")
        tick(1600)
        self.assertEqual(self.status_reports[-1]["pending"], 2)
        self.assertFalse(self.items)
        tick(4600)
        self.assertEqual(self.auto()["verified_count"], 2)
        self.assertEqual(self.status_reports[-1]["pending"], 0)
        tick(4900)
        self.assertEqual(self.requests.count("auto-chat"), 2)
        self.assertNotIn("upload", self.requests)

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


class TransportDiagnostics(unittest.TestCase):
    def test_http_failure_categories_never_include_response_content(self):
        with patch.object(relay.http.client,"HTTPSConnection") as connection:
            response=connection.return_value.getresponse.return_value
            response.read.return_value=b"private server error"
            for status,code in [(400,"invalid_upload"),(403,"access_denied"),(409,"upload_conflict"),
                                (413,"relay_limit"),(502,"relay_error")]:
                response.status=status
                with self.assertRaises(relay.ChatRejected) as raised:
                    relay.request("https://relay.invalid","auto-chat","a"*64,{})
                self.assertEqual(raised.exception.args,(code,))
            response.status=429
            with self.assertRaises(relay.ChatThrottled):
                relay.request("https://relay.invalid","auto-chat","a"*64,{})
            response.read.assert_not_called()

    def test_encoded_limit_is_distinct_from_rendered_limit(self):
        with self.assertRaises(relay.ChatTooLarge) as raised:
            relay.chat_payload("w","Bridges","thread","item","claude","a","b",'"'*50000,"answer")
        self.assertEqual(raised.exception.args,("payload_limit",))


if __name__ == "__main__":
    unittest.main()
