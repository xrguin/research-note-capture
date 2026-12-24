"""Integration under a disposable login. No network, real scheduler or vault."""
import os
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch, Mock
sys.path.insert(0,str(Path(__file__).resolve().parent))
import lifecycle as lc
import lifecycle_install as installer
import setup_desktop as setup
import dashboard
import gui_actions as gui
import github_sender as sender
import install_capture
import relay_sender as relay


class Integration(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home=Path(temp.name).resolve()
        e=patch.dict(os.environ,HOME=str(self.home),USERPROFILE=str(self.home))
        e.start()
        self.addCleanup(e.stop)
        (self.home/"Desktop").mkdir()
        self.py=Path(sys.executable)
        self.folder=self.home/"My project"
        self.source=gui.HERE
        self.doc=b"# Original\n\n"+install_capture.BLOCK.encode()+b"\nAdditional directions\n"
        self.make(self.folder)

    def make(self,root):
        root.mkdir()
        if root==self.folder:
            (root/"AGENTS.md").write_bytes(self.doc)
        git,env=gui.desktop.git_command()
        subprocess.run([*git,"init","-q","--template=","."],cwd=root,env=env,check=True)
        gui.perform("add",root,alias=root.name.replace(" ","-"),clients="codex")
        gui.perform("mode",root,mode="summary")

    def review(self):
        return lc.snapshot(gui.list_folders())

    def test_remove_then_restore_and_uninstall(self):
        other=self.home/"Other"
        self.make(other)
        original=(other/".codex/hooks.json").read_bytes()
        with sender.registry(create=True) as db:
            sender.register(db,"My-project",self.folder,True)
            sender.register(db,"Other",other,True)
        with patch("lifecycle_jobs.detach") as jobs, patch("lifecycle_jobs.require_no_job") as checked:
            gui.perform("remove",self.folder,expected=self.review())
            self.assertEqual(jobs.call_args.args[-1],{str(self.folder)})
            self.assertEqual((other/".codex/hooks.json").read_bytes(),original)
            self.assertEqual([r["alias"] for r in gui.list_folders()],["Other"])
            gui.perform("add",self.folder,alias="My-project",clients="codex")
            self.assertEqual(len(self.review()),2)
            with sender.registry() as db:
                sender.register(db,"My-project",self.folder,True)
            # A folder that comes back is off again, the other one goes on.
            self.assertEqual({r["alias"]:r["mode"] for r in gui.list_folders()},{"My-project":"off","Other":"summary"})
            with patch.object(setup,"native_platform",return_value="mac"),patch("lifecycle_install.setup.native_platform",return_value="mac"):
                runtime=installer.install(self.source,self.py)
                app=setup.install_launcher(runtime,self.py,"mac",self.home)
                old=Path.cwd()
                try:
                    with patch.object(gui,"HERE",runtime):
                        gui.perform("uninstall",None,expected=self.review(),purge=True,clear=True,
                                    approval=lc.preview_removal(None,expected=self.review(),whole=True))
                finally: os.chdir(old)
                checked.assert_called_once()
                self.assertFalse(runtime.exists() or app.exists())
                self.assertEqual(gui.list_folders(),[])
                self.assertFalse((self.folder/sender.STATE/"publisher.sqlite").exists())
                self.assertFalse((self.home/".project-monitor-sender").exists())
                self.assertFalse((self.home/".project-monitor-gui").exists())
                installer.install(self.source,self.py)
                setup.install_launcher(runtime,self.py,"mac",self.home)
                self.assertEqual(installer.verify(runtime),app)

    def test_a_figure_queued_by_version_23_does_not_hold_a_folder(self):
        with sender.workspace(self.folder/sender.STATE) as (pub,_):
            pub.set_control(sender.EXTRA_GRANT,"queued")
        gui.perform("remove",self.folder,expected=self.review())
        self.assertEqual(gui.list_folders(),[])
        with sender.workspace(self.folder/sender.STATE,allow_unbound=True) as (pub,_):
            self.assertEqual(pub.control(sender.EXTRA_GRANT),"")

    def test_reuse_prior_rule(self):
        gui.perform("remove",self.folder,expected=self.review())
        gui.perform("add",self.folder,alias="My-project",clients="codex")
        gui.perform("remove",self.folder,expected=self.review())
        self.assertEqual((self.folder/"AGENTS.md").read_bytes(),self.doc)

    def test_preexisting_claude_and_no_final_newline(self):
        fresh=self.home/"Keep"
        fresh.mkdir()
        git,env=gui.desktop.git_command()
        subprocess.run([*git,"init","-q","--template=","."],cwd=fresh,env=env,check=True)
        rule=fresh/".claude/rules/project-monitor.md"
        rule.parent.mkdir(parents=True)
        rule.write_bytes(install_capture.CLAUDE_RULE)
        doc=fresh/"AGENTS.md"
        doc.write_bytes(b"# Heading")
        gui.perform("add",fresh,alias="Keep",clients="codex")
        doc.write_bytes(doc.read_bytes()+b"Next\n")
        gui.perform("remove",fresh,expected=self.review())
        self.assertEqual(rule.read_bytes(),install_capture.CLAUDE_RULE)
        self.assertEqual(doc.read_bytes(),b"# Heading\nNext\n")

    def test_unpinned_job_blocks_whole_removal(self):
        import lifecycle_jobs as jobs
        with patch.object(jobs.timer,"PLATFORM","darwin"), patch.object(jobs.jobs,"mac_paths",return_value=(
                self.home,self.home/"job.plist","gui/1","gui/1/job")), patch.object(jobs.jobs,"launchctl") as status:
            status.return_value.returncode=0
            with self.assertRaises(jobs.SenderRemovalError):jobs.require_no_job()
            (self.home/"job.plist").write_bytes(b"other")
            with self.assertRaises(jobs.SenderRemovalError):jobs.require_no_job()

    def test_purge(self):
        (self.folder/sender.STATE/".gitignore").write_bytes(b"*\r\n")
        gui.perform("remove",self.folder,expected=self.review(),purge=True,
                    approval=lc.preview_removal(self.folder,expected=self.review(),whole=False))
        self.assertFalse((self.folder/".project-monitor").exists())
        self.assertEqual(self.review(),[])

    def test_retained_history_even_without_selected_projects(self):
        gui.perform("remove",self.folder,expected=self.review())
        self.assertEqual(self.review(),[])
        with patch.object(setup,"native_platform",return_value="mac"), patch("lifecycle_jobs.require_no_job"):
            runtime=installer.install(self.source,self.py)
            setup.install_launcher(runtime,self.py,"mac",self.home)
            with patch.object(gui,"HERE",runtime):
                session=dashboard.Session(gui,None)
                review=session.handle({"action":"list"})["review"]
                ask=dict(action="preview_removal",review=review,whole=True,key="")
                preview=session.handle(ask)
                self.assertEqual(preview["history"]["folders"],1)
                self.assertNotIn("stamp",preview["history"])
                data=dict(action="uninstall",review=review,phrase="UNINSTALL",confirmed=True,purge=True,clear=True)
                for extra in ({},{"approval":"fake"},{"purge":False},{"approval":preview["approval"],"clear":False}):
                    with self.assertRaises(dashboard.Problem):
                        session.handle({**data,**extra})
                self.assertTrue((self.folder/".project-monitor").exists())
                with patch("dashboard.threading.Thread") as thread:
                    session.handle(dict(data,approval=preview["approval"]))
                    args=thread.call_args.kwargs["args"]
                old=Path.cwd()
                try: session.run(*args)
                finally: os.chdir(old)
                self.assertTrue(session.task.get("uninstalled"),session.task)
                self.assertEqual((self.folder/"AGENTS.md").read_bytes(),self.doc)
                self.assertFalse((self.home/".project-monitor-gui").exists())
                self.assertFalse((self.folder/".project-monitor").exists())

    def test_late_change_during_final_inventory_stops_deletion(self):
        import lifecycle_folder as folder
        import cleanup_history
        body=dict(title="Fictional test",question="Earlier question?",idea="Example",next="Check")
        subprocess.run([sys.executable,"-I","-B",str(self.folder/".project-monitor/codex_note.py"),
                        "question","--chat","fictional"],cwd=self.folder,input=json.dumps(body).encode(),
                       capture_output=True,check=True)
        draft,=(self.folder/sender.STATE/".lab-notes/outbox").glob("*/*.md")
        expected=self.review()
        approval=lc.preview_removal(self.folder,expected=expected,whole=False)
        original=folder.purge_inventory
        calls=0
        def late(*args):
            nonlocal calls
            calls+=1
            if calls==3:
                draft.write_bytes(draft.read_bytes().replace(b"Earlier",b"Changed"))
            return original(*args)
        with patch.object(folder,"purge_inventory",side_effect=late):
            with self.assertRaises(gui.GuiError):
                gui.perform("remove",self.folder,expected=expected,purge=True,approval=approval)
        self.assertIn(b"Changed question?",draft.read_bytes())
        self.assertEqual(cleanup_history.retained(),[self.folder])

    def test_stale_history_refused(self):
        review=self.review()
        before=lc.preview_removal(self.folder,expected=review,whole=False)
        body=dict(title="Fictional test",question="Changed during review?",idea="Example",next="Check")
        subprocess.run([sys.executable,"-I","-B",str(self.folder/".project-monitor/codex_note.py"),
                        "question","--chat","fictional"],cwd=self.folder,input=json.dumps(body).encode(),
                       capture_output=True,check=True)
        draft,=(self.folder/sender.STATE/".lab-notes/outbox").glob("*/*.md")
        with self.assertRaises(gui.GuiError):
            gui.perform("remove",self.folder,expected=review,purge=True,approval=before)
        self.assertTrue(draft.exists())
        self.assertEqual(self.review(),review)
        self.assertEqual(lc.preview_removal(self.folder,expected=review,whole=False)["history"]["unverified"],1)

    def test_unrecognized_files_block_purge(self):
        review=self.review()
        approval=lc.preview_removal(self.folder,expected=review,whole=False)
        unexpected=self.folder/".project-monitor/notes.txt"
        unexpected.write_text("keep")
        with self.assertRaises(gui.GuiError):gui.perform("remove",self.folder,expected=review,purge=True,approval=approval)
        self.assertEqual(unexpected.read_text(),"keep")
        self.assertEqual(self.review(),review)

    def test_reject_stale_or_unconfirmed(self):
        session=dashboard.Session(gui,None)
        data=session.handle({"action":"list"})
        msg=dict(action="remove",key=data["rows"][0]["key"],review=data['review'],confirmed=True,phrase="REMOVE",purge=False)
        for k,v in [("key","other"),("confirmed",False),("phrase",""),("clear",True),("purge",1),("review","bogus")]:
            with self.assertRaises(dashboard.Problem):session.handle({**msg,k:v})
        old=self.review()
        self.make(self.home/"Other")
        with self.assertRaises(gui.GuiError):gui.perform("remove",self.folder,expected=old)
        self.assertEqual(len(self.review()),2)

    def test_pending_pairing(self):
        store=Mock()
        store.get_password.side_effect=["a"*64,None]
        with sender.registry(create=True) as db,patch("desktop_support.vault",return_value=store),patch.object(sys,"platform","darwin"):
            db.execute("CREATE TABLE relay(id INTEGER PRIMARY KEY,origin,fingerprint,confirmed)")
            db.execute("INSERT INTO relay VALUES (1,?,?,0)",(gui.ORIGIN,relay.digest("a"*64)))
            db.execute("CREATE TABLE destination(id INTEGER PRIMARY KEY,pin)")
            db.execute("INSERT INTO destination VALUES (1,'other')")
            with self.assertRaises(gui.GuiError):lc.clear_pairing(db)
            store.delete_password.assert_not_called()
            db.execute("DELETE FROM destination")
            lc.clear_pairing(db)
            store.delete_password.assert_called_once()
            self.assertEqual(db.execute("SELECT COUNT(*) FROM relay").fetchone(),(0,))

    def test_pairing_only_explicit(self):
        store=Mock()
        store.get_password.side_effect=["a"*64,None]
        with sender.registry(create=True) as db,patch('desktop_support.vault',return_value=store),patch.object(sys,'platform','darwin'):
            account=sender.sender_id(db)
            db.execute("CREATE TABLE relay(id INTEGER PRIMARY KEY,origin,fingerprint,confirmed)")
            db.execute("INSERT INTO relay VALUES (1,?,?,1)",(gui.ORIGIN,relay.digest("a"*64)))
            db.execute("CREATE TABLE destination(id INTEGER PRIMARY KEY,pin)")
            db.execute("INSERT INTO destination VALUES (1,?)",(relay.encode(relay.destination(gui.ORIGIN,account)),))
            lc.clear_pairing(db)
            store.delete_password.assert_called_once()
            self.assertNotEqual(sender.sender_id(db),account)
            self.assertIsNone(gui.pin_for(db))

if __name__=="__main__":
    unittest.main()
