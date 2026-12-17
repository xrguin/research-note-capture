"""Only disposable registrations, fictional client logs, and a fake relay."""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "capture") if ROOT.name == "member_setup" else str(ROOT))
import test_history_preview as fixture
import history_import as native
import relay_sender as relay

SCRIPT = Path(native.__file__)
ORIGIN = "https://relay.invalid"


class Import(unittest.TestCase):
    command = fixture.Preview.command
    python = fixture.Preview.python
    handler = fixture.Preview.handler
    emit = fixture.Preview.emit
    write = fixture.Preview.write

    def setUp(self):
        fixture.Preview.setUp(self)
        fixture.Preview.prepare(self)
        self.enterContext(patch.dict(os.environ, HOME=str(self.home)))
        with native.sender.registry() as db:
            account = native.sender.sender_id(db)
            workspace, = db.execute("SELECT origin FROM projects").fetchone()
        self.options = SimpleNamespace(origin=ORIGIN, project="Paper-Bridge", workspace=workspace,
                                       job="d"*32, version=3, approve=None)
        self.flags = ["--project","Paper-Bridge","--workspace",workspace,"--origin",ORIGIN,
                      "--job",self.options.job,"--version","3"]
        self.sent, self.pos, self.lose, self.requests = {}, 0, False, []
        self.key = self.enterContext(patch.object(relay,"keyring",side_effect=lambda *_,save=None: save or "c"*64))
        self.enterContext(patch.object(relay,"prompt",return_value="b"*48))
        self.enterContext(patch.object(relay.time,"sleep"))
        def endpoint(origin, action, token, data, before=None):
            self.assertEqual(origin, ORIGIN)
            self.requests.append(action)
            if action == "enroll":
                return dict(sender=account)
            if action == "settings":
                return dict(sender=account, routes=[dict(project="Paper-Bridge", workspace=workspace,
                            enabled=1, minutes=5, detail=1, version=3)])
            if action == "auto-check":
                return dict(version=3, since=1234)
            self.assertEqual(data["job"],self.options.job)
            before()
            if action == "native-begin":
                return dict(job=data["job"],processed=self.pos,existing=0)
            self.assertEqual(action,"native-chat")
            self.assertEqual(self.pos,data["position"])
            self.assertNotIn(fixture.SID,str(data))
            self.assertNotIn(str(self.root),str(data))
            self.assertNotIn("work in progress",str(data))
            self.assertNotIn("fictional thinking",str(data))
            self.assertEqual(data["question"],fixture.PRIVATE)
            self.assertEqual(data["answer"],"Done")
            item = data["item"]
            self.assertEqual(self.sent.setdefault(item,data),data)
            self.pos += 1
            if self.lose:
                raise relay.DeliveryError("Acknowledgment lost")
            markdown = (f"# {data['client']} · {data['thread']}\n\n## Question · {data['asked']}\n\n"
                        f"    {fixture.PRIVATE}\n\n## Answer · {data['answered']}\n\n    Done\n")
            return dict(item=item, digest=hashlib.sha256(markdown.encode()).hexdigest(),
                        processed=self.pos, existing=0)
        self.enterContext(patch.object(relay,"request",side_effect=endpoint))
        with patch.object(sys,"stdout",io.StringIO()):
            relay.enroll(ORIGIN)
            relay.follow_chat_settings(self.root,ORIGIN,"Paper-Bridge","claude,codex")
        self.requests.clear()
        self.key.reset_mock()

    def load(self):
        return native.snapshot(self.root,self.options)

    def approve(self):
        snapshot = self.load()
        self.options.approve = snapshot[0]["snapshot"]
        return snapshot

    def test_group_writable_markers_under_private_root_and_private_sources(self):
        folder = self.root / ".project-monitor"
        repo = folder / ".research-notes/entries.git"
        markers = [folder / ".gitignore", repo / "labpilot-store", repo / "config"]
        for path in markers:
            path.chmod(0o664)
        report = json.loads(self.python(SCRIPT, *self.flags, "--preview"))
        self.assertEqual(report["total"], 2)
        for directory in (self.folder, self.home / ".codex"):
            directory.chmod(0o775)
        for logfile in (self.cl, self.cx, self.index):
            logfile.chmod(0o664)
        with patch.object(native.local, "private_group_write", return_value=True):
            self.assertEqual(self.load()[0]["total"], 2)
            self.cl.chmod(0o666)
            self.assertEqual(self.load()[0]["total"], 1)
            markers[0].chmod(0o666)
            with self.assertRaises(ValueError):
                self.load()
            markers[0].chmod(0o664)
            folder.chmod(0o750)
            with self.assertRaises(ValueError):
                self.load()
            folder.chmod(0o700)
        with patch.object(native.local, "private_group_write", return_value=False):
            result = self.load()[0]
            self.assertEqual(result["total"], 0)
            self.assertEqual({c["status"] for c in result["clients"].values()}, {"source_unavailable"})
        self.assertFalse(self.requests)
        self.key.assert_not_called()

    def test_private_user_groups_exclude_shared_or_unknown_identities(self):
        passwd = "pat:x:1001:1002:Pat:/home/pat:/bin/sh"
        group = "pat:x:1002:"
        nss = "passwd: files systemd\ngroup: files systemd"
        private = native.local.private_group
        self.assertTrue(private(1001, 1002, passwd, group, nss))
        for users, groups, services in [(passwd, group+"someone", nss), (passwd, "staff:x:1002:", nss),
                (passwd+"\nother:x:1003:1002::/:/", group, nss), (passwd, group, nss+" ldap"),
                (passwd, group+"\nother:x:1002:", nss), (passwd, group, ""), ("broken",group,nss)]:
            self.assertFalse(private(1001,1002,users,groups,services))
        with patch.object(native.local.os, "listxattr", return_value=["system.posix_acl_access"]), \
                patch.object(native.local, "private_group", return_value=True) as inspect:
            self.assertFalse(native.local.private_group_write(self.cl,self.cl.stat()))
            inspect.assert_not_called()

    def test_reinstall_bound_only_narrows_selection_and_changes_approval(self):
        initial = self.approve()
        self.options.before = "2099-01-01T00:00:00Z"
        self.assertEqual(self.load()[0], initial[0])
        self.options.before = "2020-03-02T10:12:31Z"
        revised = self.load()
        self.assertEqual(revised[0]["total"], 2)
        self.assertNotEqual(initial[0]["snapshot"], revised[0]["snapshot"])
        with self.assertRaises(relay.DeliveryError):
            native.upload(self.root,self.options,*revised)
        report = json.loads(self.python(SCRIPT,*self.flags,"--before","2020-03-02T10:12:30Z","--preview"))
        self.assertEqual(report["total"], 0)
        self.assertEqual(report["before_utc"], "2020-03-02T10:12:30.000Z")
        self.options.before = "2020-03-02"
        with self.assertRaises(relay.DeliveryError):
            self.load()
        self.assertFalse(self.requests)
        self.key.assert_not_called()

    def test_offline_preview_both_clients_then_exact_approval(self):
        self.cl_answer["message"]["content"].insert(0,dict(type="thinking",thinking="fictional thinking"))
        self.write(self.cl,self.cl_user,self.cl_answer)
        preview = self.python(SCRIPT,*self.flags,"--preview")
        for part in (fixture.PRIVATE,fixture.SID,str(self.root),"Done","fictional thinking"):
            self.assertNotIn(part,preview)
        report = json.loads(preview)
        self.assertEqual(report["total"],2)
        self.assertTrue(all(client["eligible"]==1 for client in report["clients"].values()))
        data = self.load()
        self.assertEqual(data[0],report)
        with self.assertRaises(relay.DeliveryError):
            native.upload(self.root,self.options,*data)
        self.assertFalse(self.requests)
        self.key.assert_not_called()
        self.options.approve=report["snapshot"]
        self.assertEqual(native.upload(self.root,self.options,*data)["verified"],2)
        self.assertEqual({r["client"] for r in self.sent.values()},{"claude","codex"})
        self.assertEqual(self.requests,["native-begin","native-chat","native-chat"])

    def test_approval_tied_to_text_job_project_version_and_folder(self):
        self.approve()
        for key,value in (("job","e"*32),("version",4)):
            old = getattr(self.options,key)
            setattr(self.options,key,value)
            with self.assertRaises(relay.DeliveryError):
                native.upload(self.root,self.options,*self.load())
            setattr(self.options,key,old)
        self.cl_user["message"]["content"]="Changed"
        self.write(self.cl,self.cl_user,self.cl_answer)
        with self.assertRaises(relay.DeliveryError):
            native.upload(self.root,self.options,*self.load())
        self.options.workspace="0"*24
        with self.assertRaises(relay.DeliveryError):
            self.load()
        self.python(SCRIPT,*self.flags,"--approve","0"*64,fail=True)
        self.assertFalse(self.requests)
        self.key.assert_not_called()

    def test_boundary_filter_duplicate_and_mixed_session(self):
        later = "2099-01-01T00:00:00Z"
        self.write(self.cl,self.cl_user,self.cl_answer,self.cl_user,self.cl_answer,
                   dict(self.cl_user,message=dict(role="user",content="[private] classified")),self.cl_answer,
                   self.cl_user,dict(self.cl_answer,timestamp=later))
        self.write(self.cx,self.meta,*self.cx_turn,dict(type="event_msg",payload=dict(cwd="/wrong")))
        report,rows,_=self.load()
        self.assertEqual(len(rows),1)
        self.assertEqual(report["clients"]["claude"]["duplicates"],1)
        self.assertEqual(report["clients"]["claude"]["filtered"],1)
        self.assertEqual(report["clients"]["codex"]["skipped_files"],1)
        (self.root / ".project-monitor/.gitignore").unlink()
        with self.assertRaises(OSError):
            self.load()

    def test_cutoff_is_not_first_hook_and_native_session_links_match_hooks(self):
        data = self.load()
        from datetime import timedelta
        between = native.utc(data[2][3]+timedelta(seconds=1))
        self.write(self.cl, self.cl_user, self.cl_answer,
                   dict(self.cl_user,timestamp=between),dict(self.cl_answer,timestamp=between))
        preview, rows, _ = self.load()
        self.assertEqual(preview["clients"]["claude"]["eligible"],1)
        for pair,_ in rows:
            label = native.session_label(self.root / native.sender.STATE,pair["client"],fixture.SID)
            self.assertEqual(pair["thread"],relay.thread_id(self.options.workspace,label))
        self.write(self.cx,self.meta,*self.cx_turn[:-1],self.cx_turn[1],self.cx_turn[-1])
        self.assertEqual(self.load()[0]["clients"]["codex"]["skipped_files"],1)

    def test_local_only_and_private_filter(self):
        self.write(self.cl,dict(self.cl_user,message=dict(role="user",content="[private] confidential")),self.cl_answer)
        self.write(self.cx,self.meta,*self.cx_turn[:-1],
                   dict(self.cx_turn[-1],payload=dict(self.cx_turn[-1]["payload"],last_agent_message="token=fictional")))
        report, rows, _ = self.load()
        self.assertFalse(rows)
        self.assertEqual(report["total"],0)
        self.assertFalse(self.requests)
        self.key.assert_not_called()

    def test_lost_ack_resume_and_stop(self):
        snapshot = self.approve()
        self.lose=True
        with self.assertRaises(relay.DeliveryError):
            native.upload(self.root,self.options,*snapshot)
        self.lose=False
        self.assertEqual(native.upload(self.root,self.options,*self.load())["verified"],2)
        self.assertEqual(len(self.sent),2)
        self.assertEqual(self.requests.count("native-chat"),2)
        self.python(fixture.SOURCE,"--stop-sharing")
        with self.assertRaises((ValueError,relay.DeliveryError)):
            native.upload(self.root,self.options,*snapshot)
        self.assertEqual(self.requests.count("native-begin"),2)

    def test_pause_and_replaced_registration_cannot_release_preview(self):
        data=self.approve()
        self.python(".project-monitor/single_user.py","--state",".project-monitor/.research-notes","pause")
        with self.assertRaises((ValueError,relay.DeliveryError)):
            native.upload(self.root,self.options,*data)
        self.python(SCRIPT,*self.flags,"--preview",fail=True)
        self.assertFalse(self.requests)

if __name__ == "__main__":
    unittest.main()
