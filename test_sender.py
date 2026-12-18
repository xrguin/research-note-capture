"""Fictional workspaces, temporary HOME, local Git and an in-memory GitHub API."""
import base64
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent if HERE.name == "member_setup" else HERE
sys.path.insert(0, str(ROOT))
import github_sender as sender
import relay_sender as relay
import project_timer as timer
from labpilot.note_transport import Inbox, blob_id
from single_user import workspace

INSTALL = HERE / "install_capture.py"
ZIP = ROOT / "capture-helper.zip"
QUESTION = dict(title="Fictional strips", question="How many coins fit?", idea="Try folding.",
                finding="The limit is unknown.", next="Test two strips.", source="Private memo",
                url="https://example.invalid/local")


FICTIONAL = ("example-owner/fictional-inbox", 101, 202)


class UserManager:
    """Model only the two user units. Never contact the real user manager."""
    def __init__(self, home):
        self.folder = home / ".config/systemd/user"
        self.actions = []
        self.active = self.enabled = False
        self.override = ""
        self.external = ""

    def __call__(self, cmd, *args):
        self.actions.append(cmd)
        if cmd == "list-unit-files":
            assert "timers.target" in args
            return "timers.target static -\n" + self.external
        if cmd == "is-active":
            return "active" if self.active or args == ("timers.target",) else "inactive"
        if cmd == "is-enabled":
            return "enabled" if self.enabled else "disabled"
        if cmd == "daemon-reload":
            return ""
        if cmd == "show":
            if "ActiveState" in args:
                return "active" if self.active else "inactive"
            assert (self.folder / args[0]).is_file()
            return (f"FragmentPath={self.folder / args[0]}\nLoadState=loaded\n"
                    f"DropInPaths={self.override}\nNeedDaemonReload=no")
        assert (cmd, *args) == ("enable", "--now", "project-monitor-send.timer")
        self.active = self.enabled = True
        return ""


class FakeGitHub:
    def __init__(self, destination=FICTIONAL):
        name, repo_id, owner_id = destination
        self.base = "/repos/" + name
        self.files = {}
        self.calls = []
        self.puts = 0
        self.drop = self.corrupt = self.truncated = False
        self.metadata = dict(id=repo_id, full_name=name, private=True, visibility="private",
                             default_branch="main", archived=False, disabled=False, fork=False,
                             owner=dict(login=name.split("/")[0], id=owner_id, type="User"))
        self.provider = Mock(return_value="fictional")
        self.client = Inbox(self.provider, lambda: self, destination=destination)

    def close(self):
        pass

    def request(self, method, url, body, headers):
        if not url.startswith(self.base):
            raise AssertionError("Unexpected route")
        path = url.removeprefix(self.base)
        self.calls.append((method, path))
        self.status = 200
        if method == "GET" and path == "":
            self.result = self.metadata
        elif method == "GET" and path == "/git/trees/main?recursive=1":
            self.result = dict(truncated=self.truncated, tree=[
                dict(path=name, sha=blob_id(raw), type="blob", mode="100644")
                for name, raw in self.files.items()])
        elif method == "GET" and path.startswith("/git/blobs/"):
            sha = path.split("/")[-1]
            raw = next(raw for raw in self.files.values() if blob_id(raw) == sha)
            data = b"wrong" if self.corrupt else raw
            self.result = dict(sha=sha, encoding="base64", content=base64.b64encode(data).decode())
        elif method == "PUT" and path.startswith("/contents/incoming/v1/"):
            data = json.loads(body)
            name = path.removeprefix("/contents/")
            if name in self.files or "sha" in data or data["branch"] != "main":
                raise AssertionError("Overwrite or wrong branch")
            self.puts += 1
            raw = self.files[name] = base64.b64decode(data["content"])
            if self.drop:
                raise TimeoutError("lost reply")
            self.status = 201
            self.result = dict(content=dict(type="file", path=name, sha=blob_id(raw)))
        else:
            raise AssertionError("Unexpected request")

    def getresponse(self):
        return self

    def read(self, limit):
        return json.dumps(self.result).encode()[:limit]


class SenderTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        home = patch.dict(os.environ, HOME=str(self.home))
        home.start()
        self.addCleanup(home.stop)
        for key in ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "CLAUDE_CODE_SESSION_ID"):
            os.environ.pop(key, None)
        self.a, self.b = self.home / "Project A", self.home / "Project B"
        self.a.mkdir()
        self.b.mkdir()
        self.remote = FakeGitHub()

    def command(self, folder, *args, payload=None, fail=False):
        p = subprocess.run([sys.executable, "-I", "-B", *args], cwd=folder, text=True,
                           input=json.dumps(payload) if payload else "", capture_output=True, timeout=30)
        self.assertEqual(p.returncode, int(fail), p.stdout + p.stderr)
        self.assertNotRegex(p.stdout + p.stderr, "Private memo|Fictional strips|Traceback|example.invalid")
        return p.stdout

    def note(self, folder, ref=None, data=None):
        args = ["correction", "--update", ref] if ref else ["question"]
        return self.command(folder, ".project-monitor/codex_note.py", *args,
                            payload=data or QUESTION).split()[0]

    def start(self):
        self.command(self.a, INSTALL, "--install", "--register-sender", "Alpha")
        return self.note(self.a)

    def send(self):
        return sender.run(self.remote.client)

    def test_two_folders_one_sender_and_private_projection(self):
        first = self.start()
        self.command(self.b, ZIP, "--install", "--register-sender", "alpha", fail=True)
        self.assertFalse((self.b / ".project-monitor").exists())
        self.command(self.b, ZIP, "--install", "--register-sender", "Beta")
        self.assertEqual(first, self.note(self.b))
        self.command(self.a, INSTALL, "--register-sender", "Alpha")
        self.command(self.b, ZIP, "--register-sender", "alpha", fail=True)
        counts = json.loads(self.command(self.b, ZIP, "--sender-status"))
        self.assertEqual([counts[x]["pending"] for x in ("Alpha", "Beta")], [1, 1])
        self.assertEqual(sum(r["verified"] for r in self.send().values()), 2)
        self.assertEqual(self.remote.puts, 2)
        for name, raw in self.remote.files.items():
            obj = json.loads(raw)
            self.assertEqual(name.split("/")[3], obj["project"])
            self.assertRegex(name.split("/")[4], r"^[0-9a-f]{24}$")
            self.assertTrue(name.endswith(f"/{first}.json"))
            self.assertEqual(set(obj["fields"]), set(sender.FIELDS))
            self.assertNotRegex(raw.decode(), r"Fictional strips|example.invalid|Private memo|coins|/tmp/")
        self.remote.provider.reset_mock()
        self.note(self.a, first, {"question": "How much weight fits?"})
        self.assertEqual(self.send()["Alpha"]["pending"], 0)
        self.assertEqual(self.send()["Beta"]["pending"], 0)
        self.remote.provider.assert_not_called()
        self.command(self.b, ZIP, "--unregister-sender")
        self.assertEqual(list(sender.run()), ["Alpha"])

    def test_three_senders_three_projects_each_and_discussion_changes(self):
        groups = set()
        for i in range(3):
            login = self.home / f"fictional-user-{i}"
            with patch.dict(os.environ, HOME=str(login)):
                for alias in ("StudyA", "StudyB", "StudyC"):
                    folder = login / alias
                    folder.mkdir(parents=True)
                    self.command(folder, INSTALL, "--install", "--register-sender", alias,
                                 "--include-discussion")
                    ref = self.note(folder)
                with sender.registry() as db:
                    account = sender.sender_id(db)
                groups.add(account)
                self.assertEqual(sum(r["verified"] for r in self.send().values()), 3)
                self.assertTrue(all(r["discussion"] for r in sender.run().values()))
                paths = [p for p in self.remote.files if p.startswith(f"incoming/v1/{account}/")]
                self.assertEqual({p.split("/")[3] for p in paths}, {"StudyA", "StudyB", "StudyC"})
                for p in paths:
                    fields = json.loads(self.remote.files[p])["fields"]
                    self.assertEqual(fields["question"], QUESTION["question"])
                    self.assertEqual(fields["idea"], QUESTION["idea"])
                    self.assertNotRegex(self.remote.files[p].decode(), "Private memo|example.invalid|fictional-user")
                self.assertEqual(sum(r["pending"] for r in self.send().values()), 0)
        self.assertEqual((len(groups), self.remote.puts), (3, 9))
        with patch.dict(os.environ, HOME=str(login)):
            ref = self.note(folder, ref, {"question": "How many coins before buckling?"})
            self.assertEqual(self.send()["StudyC"]["verified"], 1)
            self.note(folder, ref, {"idea": "Discussed fold direction. No tests yet."})
            self.assertEqual(self.send()["StudyC"]["verified"], 1)
            latest = json.loads(list(self.remote.files.values())[-1])["fields"]
            self.assertIn("buckling", latest["question"])
            self.assertIn("direction", latest["idea"])

    def test_opt_in_does_not_export_old_questions(self):
        self.command(self.a, INSTALL, "--install")
        ref = self.note(self.a)
        self.command(self.a, ZIP, "--register-sender", "Alpha", "--include-discussion")
        self.command(self.a, ZIP, "--register-sender", "Alpha", fail=True)
        self.assertEqual(self.send()["Alpha"]["pending"], 0)
        self.note(self.a, ref, {"evidence": "Two strips."})
        self.assertEqual(self.send()["Alpha"]["verified"], 1)
        self.assertEqual(set(json.loads(next(iter(self.remote.files.values())))["fields"]), set(sender.FIELDS))
        with sender.registry() as db:
            db.execute("UPDATE projects SET discussion=0")
        self.assertTrue(self.send()["Alpha"]["unavailable"])

    def test_unconfigured_or_changed_inbox_fails_before_http(self):
        self.start()
        with self.assertRaises(RuntimeError):
            sender.send_once()
        self.assertFalse(self.remote.calls)
        for target in (("example-owner/../test", 1, 2), ("owner/name", True, 2), ("owner/name", 0, 2)):
            with self.assertRaises(RuntimeError):
                Inbox(self.remote.provider, destination=target)
        self.assertEqual(self.send()["Alpha"]["verified"], 1)
        self.remote.calls.clear()
        other = Inbox(self.remote.provider, lambda: self.remote, destination=("other/inbox", 1, 2))
        with self.assertRaises(RuntimeError):
            sender.run(other)
        self.assertFalse(self.remote.calls)

    def test_first_pairing_only_shows_fingerprint_and_never_sends_notes(self):
        self.start()
        origin = "https://example.invalid"
        invitation, token = "d" * 48, "a" * 64
        with sender.registry() as db:
            sender_id = sender.sender_id(db)
        output = io.StringIO()
        with patch.object(sys, "stdout", output), patch.object(output, "isatty", return_value=True), \
                patch.object(sys.stdin, "isatty", return_value=True), \
                patch.object(relay.secrets, "token_hex", side_effect=lambda n: {24:invitation, 32:token}[n]), \
                patch.object(relay, "keyring", return_value=token) as vault, \
                patch.object(relay, "request", return_value={"sender":sender_id}) as http, \
                patch("builtins.input", side_effect=["no", "PAIR"]), \
                patch.object(sys, "argv", [str(INSTALL), "--pair-relay", origin]):
            with self.assertRaises(RuntimeError):
                relay.pair(origin)
            vault.assert_not_called()
            http.assert_not_called()
            runpy.run_path(str(INSTALL), run_name="__main__")
            with self.assertRaises(RuntimeError):
                relay.pair(origin)
            http.assert_called_once_with(origin, "enroll", invitation,
                                         {"sender":sender_id,"token_hash":relay.digest(token)})
        self.assertIn(hashlib.sha256(invitation.encode()).hexdigest(), output.getvalue())
        self.assertIn("No notes sent", output.getvalue())
        dbbytes = (self.home / ".project-monitor-sender/registry.sqlite").read_bytes()
        for secret in (invitation, token):
            self.assertNotIn(secret, output.getvalue())
            self.assertNotIn(secret.encode(), dbbytes)
        self.assertEqual(sender.run()["Alpha"]["pending"], 1)

    def test_pairing_refuses_noninteractive_or_changed_sender(self):
        self.start()
        origin = "https://example.invalid"
        self.command(self.a, INSTALL, "--pair-relay", origin, fail=True)
        def changed_sender(_):
            with sender.registry() as db:
                db.execute("UPDATE sender SET id=?", ("d" * 24,))
            return "PAIR"
        with patch.object(sys.stdin, "isatty", return_value=True), \
                patch.object(sys.stdout, "isatty", return_value=True), patch("builtins.print"), \
                patch("builtins.input", side_effect=changed_sender), \
                patch.object(relay, "request") as http, patch.object(relay, "keyring") as vault:
            with self.assertRaises(RuntimeError):
                relay.pair(origin)
            vault.assert_not_called()
            http.assert_not_called()

    def test_relay_mock_checks_label_privacy_baseline_pause_and_interval(self):
        self.command(self.a, ZIP, "--install")
        ref = self.note(self.a)
        self.command(self.a, INSTALL, "--register-sender", "Alpha", "--include-discussion")
        helper = ".project-monitor/codex_note.py"
        self.command(self.a, helper, "correction", "--update", ref, "--chat", "research-local",
                     payload={"finding": "We need a second control."})
        os.environ["CLAUDE_CODE_SESSION_ID"] = "fictional-native-id"
        new = self.command(self.a, helper, "question", "--auto-chat", "claude",
                           payload={**QUESTION, "title": "Fictional controls"}).split()[0]
        self.command(self.a, helper, "discussion", "--auto-chat", "claude", "--update", new,
                     payload={"idea": "Hold width constant."})
        with sender.registry() as db:
            account = sender.sender_id(db)
            origin, = db.execute("SELECT origin FROM projects").fetchone()
        policy = dict(project="Alpha", workspace=origin, enabled=0, detail=1, minutes=5, version=1)
        calls, uploads = [], {}
        server = "https://example.invalid"
        device = "a" * 64
        def respond(method, route, body, headers):
            self.assertEqual(method, "POST")
            self.assertNotRegex(body.decode(), "research-local|claude-|fictional-native-id|Private memo")
            self.assertEqual(headers["Authorization"], "Bearer " +
                             ("b" * 48 if route == "/v1/enroll" else device))
            calls.append(route)
            data = json.loads(body)
            if route == "/v1/enroll":
                self.assertEqual(data, dict(sender=account, token_hash=relay.digest(device)))
                reply = dict(sender=account)
            elif route == "/v1/settings":
                self.assertEqual(data, {})
                reply = dict(sender=account, routes=[policy])
            elif route == "/v1/ack":
                self.assertEqual(data, dict(project="Alpha", workspace=origin,
                                            version=policy["version"], effective=1))
                reply = dict(version=policy["version"])
            elif route == "/v1/upload":
                self.assertTrue(policy["enabled"])
                self.assertEqual(data["version"], policy["version"])
                self.assertNotIn(data["path"], uploads)
                uploads[data["path"]] = json.loads(data["content"])
                reply = dict(path=data["path"], sha=blob_id(data["content"].encode()))
            else:
                self.fail("Unexpected request")
            response = Mock(status=200)
            response.read.return_value = json.dumps(reply).encode()
            connection.getresponse.return_value = response

        def invoke(*args, unavailable=False):
            with patch.object(sys, "argv", [str(INSTALL), *args]), \
                    patch.object(sys, "stdout", io.StringIO()) as output:
                if unavailable:
                    with self.assertRaises(SystemExit) as stopped:
                        runpy.run_path(str(INSTALL), run_name="__main__")
                    self.assertEqual(stopped.exception.code, 1)
                else:
                    runpy.run_path(str(INSTALL), run_name="__main__")
                self.assertNotIn(device, output.getvalue())
                if args[0] != "--enroll-relay":
                    return json.loads(output.getvalue())["Alpha"]

        connection = Mock()
        connection.request.side_effect = respond
        with patch.object(relay.http.client, "HTTPSConnection", return_value=connection), \
                patch.object(relay, "keyring", return_value=device), \
                patch.object(relay, "prompt", return_value="b" * 48), \
                patch.object(relay.secrets, "token_hex", return_value=device), \
                patch.object(relay.time, "time", return_value=1000) as clock:
            invoke("--enroll-relay", server)
            self.assertFalse(invoke("--send-relay")["enabled"])
            policy.update(enabled=1, version=2)
            self.assertTrue(invoke("--relay-settings")["enabled"])
            self.assertEqual(calls, ["/v1/enroll", "/v1/settings", "/v1/ack", "/v1/settings", "/v1/ack"])
            with workspace(self.a / sender.STATE) as (pub, _):
                pub.pause()
            self.assertTrue(invoke("--send-relay", unavailable=True)["unavailable"])
            self.assertFalse(uploads)
            with workspace(self.a / sender.STATE) as (pub, _):
                pub.pause(False)
            self.assertEqual(invoke("--send-relay")["verified"], 2)
            self.assertEqual(len(uploads), 2)
            fields = {item["reference"].split("/")[1]: item["fields"] for item in uploads.values()}
            self.assertEqual(set(fields[ref.split("/")[1]]), set(sender.FIELDS))
            self.assertEqual(fields[new.split("/")[1]]["idea"], "Try folding. Hold width constant.")
            clock.return_value = 1299
            self.assertFalse(invoke("--send-relay")["due"])
            clock.return_value = 1300
            self.assertEqual(invoke("--send-relay")["pending"], 0)
            # The next settings check acknowledges an hours-long interval immediately.
            # Delivery is timed from the previous pass, not from the acknowledgment.
            policy.update(version=3, minutes=120)
            clock.return_value = 1600
            before = len(calls)
            changed = invoke("--send-relay")
            self.assertEqual((changed["minutes"], changed["version"], changed["due"]), (120, 3, False))
            self.assertEqual(calls[before:], ["/v1/settings", "/v1/ack"])
            clock.return_value = 8499
            self.assertFalse(invoke("--send-relay")["due"])
            clock.return_value = 8500
            self.assertTrue(invoke("--send-relay")["due"])
            self.assertEqual(calls.count("/v1/upload"), 2)

    def test_stop_sharing_preserves_capture_pending_and_other_projects(self):
        first = self.start()
        self.command(self.b, INSTALL, "--install", "--register-sender", "Beta")
        self.note(self.b)
        for kit in (INSTALL, ZIP):
            stopped = json.loads(self.command(self.a, kit, "--stop-sharing"))
            self.assertEqual(stopped, dict(project="Alpha", sharing_stopped=True, recording_paused=False))
        self.note(self.a, first, {"finding": "New local finding."})
        self.command(self.a, INSTALL, "--register-sender", "Alpha")
        self.assertTrue(json.loads(self.command(self.a, ZIP, "--sharing-status"))["sharing_stopped"])
        state = json.loads(self.command(self.a, INSTALL, "--sender-status"))
        self.assertEqual(state["Alpha"]["pending"], 1)
        self.assertTrue(state["Alpha"]["sharing_stopped"])
        result = self.send()
        self.assertTrue(result["Alpha"]["sharing_stopped"])
        self.assertEqual(result["Beta"]["verified"], 1)
        self.assertTrue(all("/Beta/" in path for path in self.remote.files))
        self.remote.provider.reset_mock()
        refused = json.loads(self.command(self.a, INSTALL, "--resume-sharing", fail=True))
        self.assertTrue(refused["approval_required"])
        self.assertEqual(refused["pending"], 1)
        self.send()
        self.remote.provider.assert_not_called()
        self.assertFalse(json.loads(self.command(self.a, INSTALL, "--resume-sharing",
                                                "--include-pending"))["sharing_stopped"])
        self.assertEqual(self.send()["Alpha"]["verified"], 1)
        self.assertEqual(self.remote.puts, 2)
        self.command(self.a, ZIP, "--stop-sharing")
        self.command(self.a, INSTALL, "--resume-sharing")
        self.assertEqual(self.send()["Alpha"]["verified"], 0)

    def test_stop_sharing_fails_closed_on_conflicts_and_survives_rename(self):
        self.start()
        self.command(self.b, INSTALL, "--stop-sharing", fail=True)
        for extra in (["--project", "Beta"], ["--send-relay"], ["--include-pending"],
                      ["--register-sender", "Beta"], ["--claude"]):
            self.command(self.a, INSTALL, "--stop-sharing", *extra, fail=2)
        with sender.registry():
            self.command(self.a, INSTALL, "--stop-sharing", fail=True)
        with workspace(self.a / sender.STATE) as (pub, _):
            pub.pause()
        self.assertTrue(json.loads(self.command(self.a, INSTALL, "--stop-sharing"))["recording_paused"])
        self.command(self.a, INSTALL, "--resume-sharing", "--include-pending", fail=True)
        with workspace(self.a / sender.STATE) as (pub, _):
            pub.pause(False)
        self.command(self.a, INSTALL, "--unregister-sender")
        self.command(self.a, INSTALL, "--register-sender", "Renamed")
        self.assertTrue(json.loads(self.command(self.a, INSTALL, "--sharing-status"))["sharing_stopped"])
        with workspace(self.a / sender.STATE) as (pub, _):
            pub.set_control(sender.REGISTRATION, "invalid")
        self.command(self.a, INSTALL, "--resume-sharing", "--include-pending", fail=True)
        self.assertTrue(self.send()["Renamed"]["unavailable"])
        self.remote.provider.assert_not_called()

    def test_timer_scope_first_delivery_pause_and_lost_response(self):
        # A legacy registration without an explicit join still requires a verified delivery.
        self.command(self.a, INSTALL, "--install", "--register-sender", "Alpha")
        with sender.registry() as db:
            account = sender.sender_id(db)
            origin, = db.execute("SELECT origin FROM projects").fetchone()
        url = "https://relay.invalid"
        scope = (url, account, "Alpha", origin)
        policy = dict(project="Alpha", workspace=origin, version=1, enabled=1, minutes=5, detail=0)
        routes = [policy]
        uploads = {}
        lose_ack = False

        def response(endpoint, action, token, data, before=None):
            self.assertEqual(endpoint, url)
            if action == "enroll":
                return {"sender": account}
            if action == "settings":
                return {"sender": account, "routes": routes}
            if action == "ack":
                self.assertEqual(data["project"], "Alpha")
                return {"version": policy["version"]}
            self.assertEqual(action, "upload")
            self.assertEqual(data["path"].split("/")[3], "Alpha")
            before()
            raw = data["content"].encode()
            self.assertEqual(uploads.setdefault(data["path"], raw), raw)
            if lose_ack:
                raise relay.DeliveryError("simulated reply loss")
            return dict(path=data["path"], sha=blob_id(raw))

        with patch.object(relay, "request", side_effect=response) as network, \
                patch.object(relay, "keyring", return_value="0" * 64) as vault, \
                patch.object(relay.secrets, "token_hex", return_value="0" * 64), \
                patch.object(relay, "prompt", return_value="fake"), \
                patch.object(relay.time, "time", return_value=1000) as clock:
            relay.enroll(url)
            self.assertEqual(relay.send_once()["Alpha"]["verified"], 0)
            with self.assertRaises(RuntimeError):
                timer.check_timer_ready(scope)
            ref = self.note(self.a)
            clock.return_value = 1300
            self.assertEqual(relay.send_once()["Alpha"]["verified"], 1)
            network.reset_mock()
            vault.reset_mock()
            self.assertEqual(timer.single_route(), scope)
            timer.check_timer_ready(scope)
            self.command(self.a, INSTALL, "--stop-sharing")
            with self.assertRaises(RuntimeError):
                timer.check_timer_ready(scope)
            self.assertTrue(relay.send_once(settings_only=True)["Alpha"]["sharing_stopped"])
            self.assertTrue(relay.send_once()["Alpha"]["sharing_stopped"])
            timer.tick(scope)
            self.command(self.a, INSTALL, "--resume-sharing")
            for i, wrong in enumerate(("https://other.invalid", "b"*24, "alpha", "c"*24)):
                with self.assertRaises(RuntimeError):
                    timer.tick(scope[:i] + (wrong,) + scope[i+1:])
            vault.assert_not_called()
            network.assert_not_called()
            self.command(self.b, INSTALL, "--install", "--register-sender", "Beta")
            with patch.object(timer, "systemctl") as manager, self.assertRaises(RuntimeError):
                timer.enable()
            manager.assert_not_called()
            self.note(self.b)
            with sender.registry() as db:
                other, = db.execute("SELECT origin FROM projects WHERE alias='Beta'").fetchone()
            routes.append(dict(policy, project="Beta", workspace=other))
            self.note(self.a, ref, {"finding": "We need another strip."})
            clock.return_value = 1599
            timer.tick(scope)
            clock.return_value = 1600
            policy.update(enabled=0, version=2)
            timer.tick(scope)
            self.assertEqual(len(uploads), 1)
            policy.update(enabled=1, version=3)
            lose_ack = True
            with self.assertRaises(RuntimeError):
                timer.tick(scope)
            self.assertEqual(len(uploads), 2)
            lose_ack = False
            self.command(self.a, INSTALL, "--stop-sharing")
            network.reset_mock()
            vault.reset_mock()
            timer.tick(scope)
            self.command(self.a, INSTALL, "--resume-sharing", fail=True)
            timer.tick(scope)
            network.assert_not_called()
            vault.assert_not_called()
            self.command(self.a, INSTALL, "--resume-sharing", "--include-pending")
            with workspace(self.a / sender.STATE) as (pub, _):
                pub.pause()
            network.reset_mock()
            with self.assertRaises(RuntimeError):
                timer.tick(scope)
            self.assertEqual([c.args[1] for c in network.call_args_list], ["settings", "ack"])
            with workspace(self.a / sender.STATE) as (pub, _):
                pub.pause(False)
            timer.tick(scope)
            self.assertEqual(len(uploads), 2)
            self.assertEqual(sender.run()["Beta"]["pending"], 1)
            self.assertEqual(sender.run()["Alpha"]["pending"], 0)

    @contextmanager
    def basic_relay(self):
        """Two basic registrations. Only Alpha joined the existing sender."""
        self.first = self.start()
        self.command(self.b, INSTALL, "--install", "--register-sender", "Beta")
        self.url = "https://relay.invalid"
        with sender.registry() as db:
            self.account = sender.sender_id(db)
            ids = dict(db.execute("SELECT alias,origin FROM projects"))
        self.scope = self.url, self.account, "Beta", ids["Beta"]
        self.route = dict(project="Alpha", workspace=ids["Alpha"], version=3)
        self.policy = dict(self.route, detail=0, enabled=1, minutes=5)
        self.web_discussion = 0
        beta = dict(self.policy, project="Beta", workspace=ids["Beta"])
        self.approval = Mock(return_value=dict(self.route, version=4, discussion=1))
        self.actions, self.uploads = [], {}
        token, invite = "a" * 64, "b" * 48
        connection = Mock()

        def respond(method, path, body, headers):
            self.actions.append(path)
            self.assertEqual(method, "POST")
            self.assertEqual(headers["Authorization"], "Bearer " + (invite if path == "/v1/enroll" else token))
            data = json.loads(body)
            if path == "/v1/enroll":
                reply = dict(sender=self.account)
            elif path == "/v1/connect-project":
                self.assertEqual(data, dict(project="Alpha", workspace=ids["Alpha"],
                                            discussion=self.web_discussion, start_hourly=1))
                reply = dict(project="Alpha", workspace=ids["Alpha"], discussion=self.web_discussion,
                             enabled=self.policy["enabled"])
            elif path == "/v1/settings":
                self.assertEqual(data, {})
                reply = dict(sender=self.account, routes=[beta, self.policy])
            elif path == "/v1/ack":
                reply = dict(version=data["version"])
            elif path == "/v1/allow-future-discussion":
                reply = self.approval(data)
            elif path == "/v1/upload":
                record = json.loads(data["content"])
                self.assertNotIn(record["reference"], self.uploads)
                self.uploads[record["reference"]] = record["fields"]
                reply = dict(path=data["path"], sha=blob_id(data["content"].encode()))
            else:
                self.fail("Unexpected relay action")
            response = Mock(status=200)
            response.read.return_value = json.dumps(reply).encode()
            connection.getresponse.return_value = response

        connection.request.side_effect = respond
        with patch.object(relay.http.client, "HTTPSConnection", return_value=connection), \
                patch.object(relay, "keyring", return_value=token) as vault, \
                patch.object(relay.time, "time", return_value=1000) as clock:
            with patch.object(relay.secrets, "token_hex", return_value=token), \
                    patch.object(relay, "prompt", return_value=invite), patch("builtins.print"):
                relay.enroll(self.url)
                relay.connect_project(self.a, self.url, join_timer=True)
            self.assertEqual(relay.send_once()["Alpha"]["verified"], 1)
            self.actions.clear()
            vault.reset_mock()
            yield vault, clock

    def consent(self, answer="ALLOW", *, origin=None, interactive=True, cli=False):
        with patch.object(sys, "stdout", io.StringIO()) as out, \
                patch.object(out, "isatty", return_value=interactive), \
                patch.object(sys.stdin, "isatty", return_value=interactive), \
                patch("builtins.input", return_value=answer):
            if cli:
                with patch.object(Path, "cwd", return_value=self.a), patch.object(sys, "path", sys.path[:]), \
                        patch.object(sys, "argv", [str(INSTALL), "--allow-future-discussion", self.url]):
                    runpy.run_path(str(INSTALL), run_name="__main__")
            else:
                relay.allow_future_discussion(self.a, origin or self.url)
            self.assertNotRegex(out.getvalue(), "a{64}|Private memo|Fictional strips|coins")
            return out.getvalue()

    def test_future_discussion_preserves_timer_receipts_and_pending_basic_notes(self):
        with self.basic_relay() as (_, clock):
            waiting = self.note(self.a, data=dict(QUESTION, title="Pending work"))
            receipt = f"{sender.ORIGIN}/{self.account}/Alpha/{self.first.rsplit('/', 1)[0]}"
            with workspace(self.a / sender.STATE) as (pub, _):
                original = pub.control(receipt)
                self.assertEqual(json.loads(original)[-1], "verified")
            with sender.registry() as db:
                projects = relay.timer_projects(db, self.scope)
                self.assertEqual([p[0] for p in projects], ["Beta", "Alpha"])
                pairing = db.execute("SELECT * FROM relay").fetchall()
            self.assertIn("No notes or chats sent", self.consent(cli=True))
            self.assertEqual(self.actions, ["/v1/settings", "/v1/allow-future-discussion"])
            self.approval.assert_called_once_with(self.route)
            with sender.registry() as db:
                after = relay.timer_projects(db, self.scope)
                self.assertEqual(after[0], projects[0])
                self.assertEqual(after[1][:4], projects[1][:4])
                self.assertEqual(after[1][-1], 1)
                self.assertEqual(sender.sender_id(db), self.account)
                self.assertEqual(db.execute("SELECT * FROM relay").fetchall(), pairing)
            with workspace(self.a / sender.STATE) as (pub, _):
                self.assertEqual(pub.control(receipt), original)
                for key in (sender.AUTO_GRANT, sender.AUTO_WINDOW, sender.CHAT_GRANT, sender.EXTRA_GRANT):
                    self.assertFalse(pub.control(key))
            self.assertEqual(sender.run()["Alpha"]["pending"], 1)
            correction = self.note(self.a, self.first, {"finding": "Old work corrected."})
            future = self.note(self.a, data=dict(QUESTION, title="New work"))
            self.actions.clear()
            self.consent()
            self.assertEqual(self.actions, [])
            self.approval.assert_called_once()
            self.policy.update(detail=1, version=5)
            clock.return_value = 1299
            self.assertFalse(relay.send_once(scope=self.scope)["Alpha"]["due"])
            clock.return_value = 1300
            self.assertEqual(relay.send_once(scope=self.scope)["Alpha"]["verified"], 3)
            for ref in (self.first, correction, waiting):
                self.assertEqual(set(self.uploads[ref]), set(sender.FIELDS))
            self.assertEqual(self.uploads[future]["question"], QUESTION["question"])
            self.assertEqual(self.uploads[future]["idea"], QUESTION["idea"])

    def test_future_discussion_decline_wrong_origin_and_ordinary_registration_never_opt_in(self):
        with self.basic_relay() as (vault, _):
            self.assertIn("Cancelled", self.consent(""))
            self.consent("YES")
            with self.assertRaises(relay.DeliveryError):
                self.consent(interactive=False)
            with self.assertRaises(relay.DeliveryError):
                self.consent(origin="https://other.invalid")
            self.command(self.a, INSTALL, "--register-sender", "Alpha", "--include-discussion", fail=True)
            self.command(self.a, INSTALL, "--allow-future-discussion", self.url, "--register-sender", "Alpha", fail=2)
            self.command(self.a, INSTALL, "--stop-sharing")
            with self.assertRaises(relay.DeliveryError):
                self.consent()
            vault.assert_not_called()
            self.assertEqual(self.actions, [])
            self.assertFalse(sender.run()["Alpha"]["discussion"])

    def setup_cli(self, alias="Alpha"):
        args = [str(INSTALL), "--connect-project", self.url, "--join-timer",
                "--setup-future-discussion", alias]
        with patch.object(Path, "cwd", return_value=self.a), patch.object(sys, "path", sys.path[:]), \
                patch.object(sys, "argv", args), patch.object(sys, "stdout", io.StringIO()) as out, \
                patch.object(sys.stdin, "isatty", return_value=False), \
                patch("builtins.input", side_effect=AssertionError("Unexpected terminal approval")):
            runpy.run_path(str(INSTALL), run_name="__main__")
            self.assertNotRegex(out.getvalue(), "a{64}|Private memo|Fictional strips|coins|Type ALLOW")
            return out.getvalue()

    def test_setup_upgrades_only_selected_basic_folder_and_repeats_safely(self):
        with self.basic_relay():
            waiting = self.note(self.a, data=dict(QUESTION, title="Before setup"))
            receipt = f"{sender.ORIGIN}/{self.account}/Alpha/{self.first.rsplit('/', 1)[0]}"
            with workspace(self.a / sender.STATE) as (pub, _):
                verified = pub.control(receipt)
                self.assertEqual(json.loads(verified)[-1], "verified")
            self.policy.update(enabled=0, minutes=180)
            def approve(data):
                self.assertEqual(data, self.route)
                self.web_discussion = 1
                self.policy.update(version=4)
                return dict(data, discussion=1, version=4)
            self.approval.side_effect = approve
            with sender.registry() as db:
                original = relay.timer_projects(db, self.scope)
            self.assertIn("180 minutes. Sharing off.", self.setup_cli())
            self.assertEqual(self.actions, ["/v1/settings", "/v1/allow-future-discussion",
                                            "/v1/connect-project", "/v1/settings", "/v1/ack"])
            self.actions.clear()
            self.setup_cli()
            self.assertEqual(self.actions, ["/v1/connect-project", "/v1/settings", "/v1/ack"])
            self.approval.assert_called_once()
            with sender.registry() as db:
                self.assertEqual(relay.timer_projects(db, self.scope), [original[0], (*original[1][:5], 1)])
            with workspace(self.a / sender.STATE) as (pub, _):
                self.assertEqual(pub.control(receipt), verified)
                for ref in (self.first, waiting):
                    self.assertEqual(pub.control(f"{sender.ORIGIN}/{self.account}/Alpha/{ref.rsplit('/', 1)[0]}/standard"), "1")
                self.assertFalse(pub.control(sender.AUTO_GRANT))
                self.assertFalse(pub.control(sender.AUTO_WINDOW))
            self.assertEqual(sender.run()["Alpha"]["pending"], 1)

    def test_setup_first_connection_new_and_previously_local_only(self):
        self.url = "https://relay.invalid"
        routes, transitions = {}, []
        def respond(origin, action, token, data):
            self.assertEqual(origin, self.url)
            if action == "enroll":
                return {"sender": account}
            if action == "settings":
                return dict(sender=account, routes=list(routes.values()))
            name = data["project"]
            if action == "connect-project":
                self.assertEqual(data["start_hourly"], 1)
                transitions.append((name, data["discussion"]))
                routes.setdefault(name, dict(project=name, workspace=data["workspace"],
                                             version=1, enabled=1, minutes=60, detail=0))
                return dict(project=name, workspace=data["workspace"], discussion=data["discussion"], enabled=1)
            if action == "allow-future-discussion":
                self.assertEqual(name, "Alpha")
                routes[name]["version"] += 1
                return dict(data, discussion=1, version=2)
            self.assertEqual(action, "ack")
            self.assertEqual(data["effective"], 0)
            return dict(version=routes[name]["version"])
        self.start()
        self.command(self.b, INSTALL, "--install", "--register-sender", "Beta", "--include-discussion")
        with sender.registry() as db:
            account = sender.sender_id(db)
        with patch.object(relay, "request", side_effect=respond), patch.object(relay, "prompt", return_value="fake"), \
                patch.object(relay, "keyring", return_value="0" * 64), patch("builtins.print"):
            with patch.object(relay.secrets, "token_hex", return_value="0" * 64):
                relay.enroll(self.url)
            for root, alias in ((self.a, "Alpha"), (self.b, "Beta")):
                relay.connect_project(root, self.url, join_timer=True, setup_discussion=alias)
        self.assertEqual(transitions, [("Alpha", 0), ("Alpha", 1), ("Beta", 1)])
        self.assertTrue(all(row["discussion"] for row in sender.run().values()))

    def test_setup_discussion_rejects_wrong_project_origin_pause_stop_and_missing_route(self):
        with self.basic_relay() as (vault, _):
            self.command(self.a, INSTALL, "--setup-future-discussion", "Alpha", fail=2)
            self.command(self.a, INSTALL, "--setup-future-discussion", "Alpha", "--send-relay", fail=2)
            for root, project, origin in [(self.a, "Beta", self.url), (self.b, "Alpha", self.url),
                                          (self.a, "Alpha", "https://other.invalid")]:
                with self.assertRaises(relay.DeliveryError):
                    relay.connect_project(root, origin, setup_discussion=project)
            vault.assert_not_called()
            with patch.object(relay, "policies", return_value={}), self.assertRaises(relay.DeliveryError):
                relay.connect_project(self.a, self.url, setup_discussion="Alpha")
            with workspace(self.a / sender.STATE) as (pub, _):
                pub.set_control("paused", "yes")
            with self.assertRaises((ValueError, RuntimeError)):
                relay.connect_project(self.a, self.url, setup_discussion="Alpha")
            with workspace(self.a / sender.STATE) as (pub, _):
                pub.set_control("paused", "no")
            self.command(self.a, INSTALL, "--stop-sharing")
            with self.assertRaises(relay.DeliveryError):
                relay.connect_project(self.a, self.url, setup_discussion="Alpha")
            self.assertEqual(self.actions, ["/v1/settings"])
            self.approval.assert_not_called()

    def test_setup_recovers_remote_permission_before_reconnecting(self):
        with self.basic_relay():
            self.approval.side_effect = TimeoutError("Lost reply")
            with self.assertRaises(relay.DeliveryError):
                relay.connect_project(self.a, self.url, setup_discussion="Alpha")
            self.assertFalse(sender.run()["Alpha"]["discussion"])
            self.web_discussion = 1
            self.policy.update(version=4)
            self.approval.side_effect = None
            self.approval.return_value = dict(self.route, discussion=1, version=4)
            self.setup_cli()
            self.assertEqual(self.actions.count("/v1/connect-project"), 1)
            self.assertTrue(sender.run()["Alpha"]["discussion"])

    def test_future_discussion_refuses_conflicts_and_recovers_after_lost_reply(self):
        with self.basic_relay():
            for change in (dict(workspace=self.scope[-1]), dict(version=2)):
                with patch.dict(self.policy, change), self.assertRaises(relay.DeliveryError):
                    self.consent()
            self.approval.assert_not_called()
            for invalid in (dict(project="Other"), dict(workspace=self.scope[-1]), dict(version=5),
                            dict(discussion=0), dict(discussion=True), dict(extra=1)):
                self.approval.return_value = dict(self.route, discussion=1)
                self.approval.return_value.update(invalid)
                with self.assertRaises(relay.DeliveryError):
                    self.consent()
                self.assertFalse(sender.run()["Alpha"]["discussion"])
            self.approval.side_effect = TimeoutError("Lost reply")
            with self.assertRaises(relay.DeliveryError):
                self.consent()
            self.assertFalse(sender.run()["Alpha"]["discussion"])
            self.policy["version"] = 4
            self.approval.side_effect = None
            self.approval.return_value = dict(self.route, discussion=1, version=4)
            self.consent()
            self.approval.assert_called_with(dict(self.route, version=4))
            self.assertTrue(sender.run()["Alpha"]["discussion"])
            self.assertFalse(sender.run()["Beta"]["discussion"])
            self.assertEqual(set(self.actions), {"/v1/settings", "/v1/allow-future-discussion"})

    def test_future_discussion_rolls_back_both_databases_and_limits_new_work_during_retry(self):
        with self.basic_relay() as (_, clock):
            waiting = self.note(self.a, data=dict(QUESTION, title="Waiting before consent"))
            limit = f"{sender.ORIGIN}/{self.account}/Alpha/{waiting.rsplit('/', 1)[0]}/standard"
            with workspace(self.a / sender.STATE) as (pub, _):
                epoch = pub.control(sender.CHAT_EPOCH)
                self.assertIsNone(pub.control(limit))
            with sender.registry() as db:
                before = relay.timer_projects(db, self.scope)
                db.execute("CREATE TRIGGER fail_change BEFORE UPDATE OF discussion ON projects "
                           "BEGIN SELECT RAISE(ABORT, 'simulated failure'); END")
            with self.assertRaises(sqlite3.IntegrityError):
                self.consent()
            with workspace(self.a / sender.STATE) as (pub, _):
                self.assertEqual(pub.control(sender.CHAT_EPOCH), epoch)
                self.assertIsNone(pub.control(limit))
            self.assertFalse(sender.run()["Alpha"]["discussion"])
            with sender.registry() as db:
                self.assertEqual(relay.timer_projects(db, self.scope), before)
                db.execute("DROP TRIGGER fail_change")

            # The server saved the permission before local rollback. New notes created
            # while reconciling that reply still predate the committed local decision.
            arriving = []
            def finish(data):
                arriving.append(self.note(self.a, data=dict(QUESTION, title="During retry")))
                return dict(data, discussion=1)
            self.policy.update(version=4)
            self.approval.side_effect = finish
            self.consent()
            with workspace(self.a / sender.STATE) as (pub, _):
                self.assertNotEqual(pub.control(sender.CHAT_EPOCH), epoch)
            self.policy.update(detail=1, version=5)
            clock.return_value = 1300
            self.assertEqual(relay.send_once(scope=self.scope)["Alpha"]["verified"], 2)
            for ref in (waiting, *arriving):
                self.assertEqual(set(self.uploads[ref]), set(sender.FIELDS))

    def test_match_github_reads_one_local_origin_only(self):
        self.assertIsNone(relay.github_fingerprint(self.a))
        def git(*args):
            subprocess.run(["git", *args], cwd=self.a, capture_output=True, check=True)
        git("init", "-q")
        self.assertIsNone(relay.github_fingerprint(self.a))
        expected = hashlib.sha256(b"project-monitor:github:v1:alpha-lab/bridge.study").hexdigest()
        for url in ("https://GitHub.com/Alpha-Lab/BRIDGE.study.git/", "git@github.com:alpha-lab/Bridge.Study.git",
                    "ssh://git@github.com:22/alpha-lab/bridge.study", "https://github.com/alpha-lab/bridge.study"):
            git("config", "remote.origin.url", url)
            self.assertEqual(relay.github_fingerprint(self.a), expected)
        sub = self.a / "sub"
        sub.mkdir()
        self.assertIsNone(relay.github_fingerprint(sub))
        self.assertIsNone(relay.github_fingerprint(self.b))
        git("config", "--add", "remote.origin.url", "https://github.com/unrelated/bridge.study")
        self.assertIsNone(relay.github_fingerprint(self.a))
        git("config", "--replace-all", "remote.origin.url", "https://github.com/fork/bridge.study")
        self.assertNotEqual(relay.github_fingerprint(self.a), expected)
        for url in ("https://github.com.attacker.invalid/a/b", "https://name:secret@github.com/a/b",
                    "https://github.com/a/b?q=secret", "git@github.com:a/b#tip", "https://github.com/a/b/c",
                    "http://github.com/a/b", "https://github.com/a/../", "file:///path", "ext::echo bad",
                    "https://github.com/a/b\n", "https://github.com/a/é", "ssh://other@github.com/a/b"):
            git("config", "remote.origin.url", url)
            self.assertIsNone(relay.github_fingerprint(self.a))
        with patch.object(relay.subprocess, "run", side_effect=FileNotFoundError):
            self.assertIsNone(relay.github_fingerprint(self.a))
        failed = subprocess.run([sys.executable, "-I", "-B", INSTALL, "--match-github", "--sender-status"],
                                cwd=self.a, capture_output=True, text=True)
        self.assertIn("--match-github requires --connect-project", failed.stderr)

    def test_matching_registration_opt_in_and_scope(self):
        self.start()
        origin = "https://relay.invalid"
        with sender.registry() as db:
            account = sender.sender_id(db)
            workspace, = db.execute("SELECT origin FROM projects WHERE alias='Alpha'").fetchone()
        expected = dict(project="Alpha", workspace=workspace, discussion=0)
        bodies = []
        def respond(url, action, token, data, before=None):
            if action == "enroll":
                return {"sender": account}
            self.assertEqual(action, "connect-project")
            bodies.append(data)
            return dict(expected, enabled=0)
        with patch.object(relay, "request", side_effect=respond), patch.object(relay, "prompt", return_value="fake"), \
                patch.object(relay, "keyring", return_value="0" * 64), patch.object(sys, "stdout", io.StringIO()) as out, \
                patch.object(relay, "github_fingerprint", side_effect=["a" * 64, None]) as detect:
            with patch.object(relay.secrets, "token_hex", return_value="0" * 64):
                relay.enroll(origin)
            relay.connect_project(self.a, origin)
            detect.assert_not_called()
            relay.connect_project(self.a, origin, match_github=True)
            relay.connect_project(self.a, origin, match_github=True)
            detect.assert_called_with(self.a)
            self.assertEqual(bodies, [expected, dict(expected, github_fingerprint="a" * 64),
                                      dict(expected, github_fingerprint=None)])
            self.assertNotIn("a" * 64, out.getvalue())
            self.command(self.a, INSTALL, "--stop-sharing")
            with self.assertRaises(relay.DeliveryError):
                relay.connect_project(self.a, origin, match_github=True)
            self.assertEqual(detect.call_count, 2)

    def test_setup_joins_only_selected_folders_with_independent_intervals(self):
        self.start()
        third = self.home / "Unselected"
        third.mkdir()
        for root, alias in ((self.b, "Beta"), (third, "Other")):
            self.command(root, INSTALL, "--install", "--register-sender", alias)
        invalid = subprocess.run([sys.executable, "-I", "-B", INSTALL, "--join-timer"],
                                 cwd=self.b, capture_output=True, text=True, timeout=15)
        self.assertEqual(invalid.returncode, 2)
        self.assertIn("requires --connect-project", invalid.stderr)
        with sender.registry() as db:
            account = sender.sender_id(db)
            ids = dict(db.execute("SELECT alias,origin FROM projects"))
        origin = "https://relay.invalid"
        scope = (origin, account, "Alpha", ids["Alpha"])
        routes = {name:dict(project=name, workspace=workspace, enabled=1, minutes=60, version=1, detail=0)
                  for name, workspace in ids.items()}
        routes["Alpha"]["minutes"] = 5
        checks, sent = [], []
        fail_ack = set()

        def respond(url, action, token, data, before=None):
            self.assertEqual(url, origin)
            if action == "enroll":
                return {"sender": account}
            if action == "settings":
                return {"sender": account, "routes": list(routes.values())}
            if action == "connect-project":
                self.assertEqual(data, dict(project="Beta", workspace=ids["Beta"], discussion=0, start_hourly=1))
                return dict(project="Beta", workspace=ids["Beta"], discussion=0, enabled=routes["Beta"]["enabled"])
            if action == "ack":
                name = data["project"]
                checks.append(name)
                if name in fail_ack:
                    raise relay.DeliveryError("Unconfirmed settings")
                self.assertEqual(data["workspace"], ids[name])
                return dict(version=routes[name]["version"])
            self.assertEqual(action, "upload")
            before()
            sent.append(json.loads(data["content"])["project"])
            return dict(path=data["path"], sha=blob_id(data["content"].encode()))

        def join():
            with patch.object(sys, "stdout", io.StringIO()):
                relay.connect_project(self.b, origin, join_timer=True)

        with patch.object(relay, "request", side_effect=respond), \
                patch.object(relay, "keyring", return_value="0" * 64), \
                patch.object(relay, "prompt", return_value="fake"), \
                patch.object(relay.time, "time", return_value=1000) as clock:
            with patch.object(relay.secrets, "token_hex", return_value="0" * 64):
                relay.enroll(origin)
            routes.pop("Other")
            beta = routes.pop("Beta")
            relay.send_once()
            timer.check_timer_ready(scope)
            routes.update(Beta=beta, Other=dict(beta, project="Other", workspace=ids["Other"]))
            self.note(third)
            checks.clear()
            fail_ack.add("Beta")
            with self.assertRaises(relay.DeliveryError):
                join()
            fail_ack.clear()
            timer.tick(scope)
            self.assertEqual(checks, ["Beta", "Alpha"])
            join()
            join()
            self.assertEqual(sent, ["Alpha"])
            beta_ref = self.note(self.b)
            checks.clear()
            clock.return_value = 1300
            timer.tick(scope)
            self.assertEqual(checks, ["Alpha", "Beta"])
            self.assertEqual(sent, ["Alpha", "Beta"])
            self.note(self.b, beta_ref, {"finding": "The strips folded differently."})
            self.assertEqual(sender.run()["Beta"]["pending"], 1)
            join()
            clock.return_value = 4899
            timer.tick(scope)
            self.assertEqual(sent, ["Alpha", "Beta"])
            clock.return_value = 4900
            beta.update(enabled=0, version=2)
            join()
            timer.tick(scope)
            self.assertEqual(sent, ["Alpha", "Beta"])
            beta.update(enabled=1, version=3)
            self.command(self.b, INSTALL, "--stop-sharing")
            checks.clear()
            timer.tick(scope)
            self.assertEqual(checks, ["Alpha"])
            self.command(self.b, INSTALL, "--resume-sharing", "--include-pending")
            beta["workspace"] = ids["Other"]
            with self.assertRaises(relay.DeliveryError):
                timer.tick(scope)
            beta["workspace"] = ids["Beta"]
            fail_ack.add("Alpha")
            with self.assertRaises(relay.DeliveryError):
                timer.tick(scope)
            self.assertEqual(sent, ["Alpha", "Beta", "Beta"])
            fail_ack.clear()
            sender.unregister(self.b)
            self.command(self.b, INSTALL, "--register-sender", "Beta")
            checks.clear()
            timer.tick(scope)
            self.assertEqual(checks, ["Alpha"])

    def test_setup_fresh_login_adds_only_joined_folders_without_a_prior_send(self):
        self.url = "https://relay.invalid"
        self.command(self.a, INSTALL, "--install", "--register-sender", "Alpha", "--include-discussion")
        self.command(self.b, INSTALL, "--install", "--register-sender", "Beta", "--include-discussion")
        with sender.registry() as db:
            account = sender.sender_id(db)
            ids = dict(db.execute("SELECT alias,origin FROM projects"))
        scope = (self.url, account, "Alpha", ids["Alpha"])
        routes = {alias: dict(project=alias, workspace=ws, enabled=1, detail=0, version=1, minutes=60)
                  for alias, ws in ids.items()}
        manager = UserManager(self.home)
        sent, checks = [], []
        def response(url, action, token, data, before=None):
            self.assertEqual(url, self.url)
            if action == "pair-status":
                return dict(ready=True)
            if action == "enroll":
                return dict(sender=account)
            if action == "settings":
                return dict(sender=account, routes=list(routes.values()))
            if action == "connect-project":
                self.assertEqual(data["start_hourly"], 1)
                return dict(project=data["project"], workspace=data["workspace"], discussion=1, enabled=1)
            if action == "ack":
                checks.append(data["project"])
                return dict(version=1)
            self.assertEqual(action, "upload")
            before()
            sent.append(json.loads(data["content"])["project"])
            return dict(path=data["path"], sha=blob_id(data["content"].encode()))

        def setup(root, alias):
            args = [str(INSTALL), "--connect-project", self.url, "--join-timer",
                    "--setup-future-discussion", alias, "--ensure-sender"]
            with patch.object(Path, "cwd", return_value=root), patch.object(sys, "path", sys.path[:]), \
                    patch.object(sys, "argv", args), patch.object(sys, "stdout", io.StringIO()) as output, \
                    patch.object(output, "isatty", return_value=True), patch.object(sys.stdin, "isatty", return_value=True):
                runpy.run_path(str(INSTALL), run_name="__main__")
            return output.getvalue()

        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.home / ".config")), \
                patch.object(timer, "systemctl", side_effect=manager), \
                patch.object(relay, "request", side_effect=response), \
                patch.object(relay, "keyring", return_value="0" * 64), \
                patch.object(relay.secrets, "token_hex", side_effect=lambda n: "0" * (2*n)), \
                patch.object(relay.time, "time", return_value=1000) as clock:
            self.command(self.a, INSTALL, "--ensure-sender", fail=2)
            self.assertIn("Sender enabled.", setup(self.a, "Alpha"))
            self.assertTrue(manager.enabled and manager.active)
            self.assertEqual(sent, [])
            timer.check_timer_ready(scope)
            service = manager.folder / "project-monitor-send.service"
            original = service.read_bytes()
            self.assertIn(b'"--tick"', original)
            self.assertNotIn(b"0"*64, original)
            self.assertNotIn(b'--send-relay', original)
            self.assertIn("Existing sender verified.", setup(self.a, "Alpha"))
            self.note(self.a)
            self.note(self.b)
            checks.clear()
            timer.tick(scope)
            self.assertEqual((checks, sent), (["Alpha"], ["Alpha"]))
            self.assertIn("Existing sender verified.", setup(self.b, "Beta"))
            self.assertEqual(service.read_bytes(), original)
            self.assertEqual(manager.actions.count("enable"), 1)
            self.assertEqual(manager.actions.count("daemon-reload"), 1)
            self.assertEqual(sent, ["Alpha"])
            clock.return_value += 300
            timer.tick(scope)
            self.assertEqual(sent, ["Alpha", "Beta"])
            self.command(self.a, INSTALL, "--stop-sharing")
            with self.assertRaises(SystemExit), patch.object(sys, "stderr", io.StringIO()):
                setup(self.a, "Alpha")
            manager.active = False
            with self.assertRaises(SystemExit):
                setup(self.b, "Beta")
            self.assertEqual(manager.actions.count("enable"), 1)

    def test_setup_rejects_unit_conflicts_unchanged_and_forged_first_tick(self):
        self.command(self.a, INSTALL, "--install", "--register-sender", "Alpha", "--include-discussion")
        manager = UserManager(self.home)
        url = "https://relay.invalid"
        with sender.registry() as db:
            account = sender.sender_id(db)
            ws, = db.execute("SELECT origin FROM projects").fetchone()
        scope = (url, account, "Alpha", ws)
        policy = dict(project="Alpha", workspace=ws, version=2, enabled=0, detail=0, minutes=120)
        def response(origin, action, token, data):
            return {"enroll":dict(sender=account), "settings":dict(sender=account, routes=[policy]),
                    "connect-project":dict(project="Alpha", workspace=ws, enabled=0, discussion=1),
                    "ack":dict(version=2)}[action]
        def setup():
            relay.connect_project(self.a, url, join_timer=True, setup_discussion="Alpha", ensure_sender=True)
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.home / ".config")), \
                patch.object(timer, "systemctl", side_effect=manager), patch("builtins.print"), \
                patch.object(relay, "request", side_effect=response) as api, \
                patch.object(relay, "keyring", return_value="0"*64), \
                patch.object(relay.secrets, "token_hex", return_value="0"*64), \
                patch.object(relay, "prompt", return_value="fake"):
            relay.enroll(url)
            relay.send_once(settings_only=True)
            api.reset_mock()
            with self.assertRaises(relay.DeliveryError):
                timer.tick(scope)
            api.assert_not_called()
            manager.external = "project-monitor-send.service masked -"
            with self.assertRaises(SystemExit):
                setup()
            self.assertFalse(manager.folder.exists())
            manager.external = ""
            manager.override = "unexpected.conf"
            with self.assertRaises(SystemExit):
                setup()
            self.assertNotIn("enable", manager.actions)
            manager.override = ""
            setup()
            timer.tick(scope)
            self.assertNotIn("upload", [c.args[1] for c in api.call_args_list])
            with sender.registry() as db:
                db.execute("UPDATE timer_projects SET identity='mismatch'")
            with self.assertRaises(relay.DeliveryError):
                timer.tick(scope)
            service = manager.folder / "project-monitor-send.service"
            service.write_text("local customization")
            with self.assertRaises(SystemExit):
                setup()
            self.assertEqual(service.read_text(), "local customization")
            self.assertEqual(manager.actions.count("enable"), 1)

    def test_one_step_enable_checks_units_and_aborts_on_overrides(self):
        scope = ("https://relay.invalid", "a"*24, "Alpha", "b"*24)
        folder = self.home / ".config/systemd/user"
        override = ""
        def systemctl(*args):
            if args[0] == "show":
                return f"FragmentPath={folder / args[1]}\nLoadState=loaded\nDropInPaths={override}\nNeedDaemonReload=no"
            return {"is-enabled": "enabled", "is-active": "active"}.get(args[0], "")
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.home / ".config")), \
                patch.object(timer, "single_route", return_value=scope) as selected, \
                patch.object(timer, "check_timer_ready") as verify, \
                patch.object(timer, "systemctl", side_effect=systemctl) as manager:
            self.assertEqual(timer.enable(), "Alpha")
            verify.assert_called_once_with(scope)
            manager.assert_any_call("enable", "--now", "project-monitor-send.timer")
            manager.reset_mock()
            override = "unexpected.conf"
            with self.assertRaises(RuntimeError):
                timer.enable()
            override = ""
            selected.side_effect = [scope, (*scope[:2], "Beta", "c"*24)]
            with self.assertRaises(RuntimeError):
                timer.enable()
            self.assertNotIn("enable", [c.args[0] for c in manager.call_args_list])

    def test_timer_definitions_no_overwrite_or_auto_start(self):
        with patch.dict(os.environ, XDG_CONFIG_HOME=str(self.home / ".config")):
            files = timer.units("project-monitor-send", self.a / "project_timer.py", ("Alpha",))
            service, interval = files.values()
            self.assertIn("--tick", service)
            self.assertIn("StandardOutput=null", service)
            self.assertIn("OnUnitInactiveSec=5min", interval)
            self.assertNotIn("--send-relay", service)
            with patch.object(subprocess, "run") as run:
                timer.stage(files)
                timer.stage(files)
                run.assert_not_called()
            folder = self.home / ".config/systemd/user"
            self.assertEqual(set(p.name for p in folder.iterdir()), set(files))
            for name in files:
                self.assertEqual((folder / name).stat().st_mode & 0o777, 0o600)
            edited = folder / "project-monitor-send.timer"
            edited.write_text("local edits")
            with self.assertRaises(RuntimeError):
                timer.stage(files)
            self.assertEqual(edited.read_text(), "local edits")
            for bad in ("a\nExecStart=/other", "%h", "$HOME", 'a"b'):
                with self.assertRaises(RuntimeError):
                    timer.units("project-monitor-send", self.a, (bad,))

    def test_send_entry_point_requires_pipe_and_does_not_print_token(self):
        self.start()
        config = self.home / ".project-monitor-sender/inbox.json"
        config.write_text(json.dumps(dict(repository=FICTIONAL[0], repository_id=101, owner_id=202)))
        config.chmod(0o600)
        def invoke(stream):
            with patch.object(sys, "stdin", stream), patch.object(sys, "argv", [str(INSTALL), "--send"]), \
                    patch.object(sys, "stdout", io.StringIO()) as output, \
                    patch.object(sender, "Inbox", lambda provider, **kw: Inbox(provider, lambda: self.remote, **kw)):
                try:
                    runpy.run_path(str(INSTALL), run_name="__main__")
                except SystemExit as exc:
                    self.assertEqual(exc.code, 1)
                self.assertNotIn("fictional-token", output.getvalue())
                return json.loads(output.getvalue())["Alpha"]
        with open(os.devnull, "r") as stream:
            self.assertTrue(invoke(stream)["unconfirmed"])
        self.assertFalse(self.remote.calls)
        reader, writer = os.pipe()
        with os.fdopen(writer, "w") as stream:
            stream.write("fictional-token\n")
        with os.fdopen(reader) as stream:
            self.assertEqual(invoke(stream)["verified"], 1)
        self.assertEqual(self.remote.puts, 1)

    def test_offline_default_baseline_edits_and_withdrawal(self):
        self.command(self.a, ZIP, "--install")
        ref = self.note(self.a)
        self.assertEqual(self.send(), {})
        self.assertFalse((self.home / ".project-monitor-sender").exists())
        self.command(self.a, INSTALL, "--register-sender", "Alpha")
        self.assertEqual(self.send()["Alpha"]["pending"], 0)
        ref = self.note(self.a, ref, {"source": "Another memo"})
        self.assertEqual(self.send()["Alpha"]["pending"], 0)
        self.remote.provider.assert_not_called()
        ref = self.note(self.a, ref, {"evidence": "Three observations."})
        ref = self.note(self.a, ref, {"evidence": "Four observations."})
        self.assertEqual(self.send()["Alpha"]["verified"], 1)
        self.assertIn("Four observations", next(iter(self.remote.files.values())).decode())
        day, entry, rev = ref.split("/")
        self.command(self.a, ".project-monitor/single_user.py", "--state", str(sender.STATE),
                     "withdraw", day, entry, "--revision", rev[1:])
        self.assertEqual(self.send()["Alpha"]["verified"], 1)
        withdrawal = json.loads(list(self.remote.files.values())[-1])
        self.assertEqual(withdrawal["operation"], "withdraw")
        self.assertNotIn("fields", withdrawal)

    def test_lost_reply_pause_retry_and_readback(self):
        self.start()
        self.remote.drop = True
        self.assertTrue(self.send()["Alpha"]["unconfirmed"])
        with workspace(self.a / sender.STATE) as (pub, _):
            pub.pause()
        prior = len(self.remote.calls)
        self.assertTrue(self.send()["Alpha"]["unavailable"])
        self.assertEqual(len(self.remote.calls), prior)
        with workspace(self.a / sender.STATE) as (pub, _):
            pub.pause(False)
        self.remote.corrupt = True
        self.assertTrue(self.send()["Alpha"]["unconfirmed"])
        self.remote.corrupt = False
        self.assertEqual(self.send()["Alpha"]["verified"], 1)
        self.assertEqual(self.remote.puts, 1)

    def test_one_blocked_project_does_not_starve_another(self):
        ref = self.start()
        self.command(self.b, ZIP, "--install", "--register-sender", "Beta")
        self.note(self.b)
        with workspace(self.a / sender.STATE) as (pub, _):
            pub.set_control(ref.rsplit("/", 1)[0], "held")
        results = self.send()
        self.assertEqual((results["Alpha"]["blocked"], results["Beta"]["verified"]), (1, 1))
        with workspace(self.a / sender.STATE) as (pub, _):
            day, key, _ = ref.split("/")
            pub.set_control(day + "/" + key, "")
            draft = pub.root / ".lab-notes/outbox" / day / (key + ".md")
            draft.write_text(draft.read_text().replace("Test two strips.", "Test three strips."))
            self.assertEqual(pub.capture(day, key, day + "T23:59:59-05:00"), "queued")
        self.assertTrue(self.send()["Alpha"]["unavailable"])
        self.assertEqual(self.remote.puts, 1)

    def test_repository_pin_and_path_conflict(self):
        ref = self.start()
        for field, value in (("private", False), ("id", 123), ("default_branch", "dev"),
                             ("full_name", "example-owner/wrong-repository"), ("owner", {})):
            with patch.dict(self.remote.metadata, {field: value}):
                self.assertTrue(self.send()["Alpha"]["unconfirmed"])
        self.remote.truncated = True
        self.assertTrue(self.send()["Alpha"]["unconfirmed"])
        self.remote.truncated = False
        with workspace(self.a / sender.STATE) as (pub, _):
            origin = pub.control(sender.ORIGIN)
        with sender.registry() as db:
            account = sender.sender_id(db)
        self.remote.files[f"incoming/v1/{account}/Alpha/{origin}/{ref}.json"] = b"conflict"
        self.assertTrue(self.send()["Alpha"]["unconfirmed"])
        self.assertEqual(self.remote.puts, 0)

    def test_lost_lock_changed_draft_and_no_duplicate_worker(self):
        ref = self.start()
        with sender.registry(), self.assertRaises(sqlite3.OperationalError):
            self.send()
        day, key, _ = ref.split("/")
        draft = self.a / sender.STATE / ".lab-notes/outbox" / day / (key + ".md")
        def mutate():
            if len(self.remote.calls) == 3:
                draft.write_text(draft.read_text().replace("Test two strips.", "Edited outside helper."))
            return "fictional"
        self.remote.provider.side_effect = mutate
        self.assertTrue(self.send()["Alpha"]["unconfirmed"])
        self.assertEqual(self.remote.puts, 0)
        self.assertEqual(self.send()["Alpha"]["blocked"], 1)


if __name__ == "__main__":
    unittest.main()
