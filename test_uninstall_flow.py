"""Exercise a real disposable interpreter, installer and local control session."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

SOURCE=Path(__file__).resolve().parent
sys.path.insert(0,str(SOURCE))
import dashboard
import gui_actions as gui
import lifecycle
import cleanup_history
import github_sender as sender
import sqlite3


class UninstallFlow(unittest.TestCase):
    @unittest.skipUnless(sys.platform=="darwin","Disposable Mac interpreter")
    def test_registered_environment_last(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp).resolve()
            (home/"Desktop").mkdir()
            env=home/".project-monitor-env"
            py=env/"bin/python"
            subprocess.run([sys.executable,"-I","-B","-m","venv","--without-pip",str(env)],check=True)
            env.chmod(0o700)
            pi=env/"bin/\U0001d70bthon"
            if not pi.is_symlink():
                pi.symlink_to("python")     # as Python 3.14 makes it
            subprocess.run([str(py),"-I","-B","-c",CHILD,str(SOURCE),str(home)],
                           env=dict(os.environ,HOME=str(home)),cwd=home,check=True,timeout=90)
            self.assertEqual(sorted(p.name for p in home.iterdir()),["Desktop","Example"])
            self.assertFalse(list((home/"Desktop").iterdir()))
            self.assertFalse((home/"Example/.project-monitor").exists())
            self.assertTrue((home/"Example/.git").is_dir())

    def test_windows_preview_com(self):
        api=Mock()
        api.list_folders.return_value=[]
        session=dashboard.Session(api,None)
        rev=session.handle({"action":"list"})["review"]
        events=[]
        com=Mock()
        com.CoInitialize.side_effect=lambda:events.append("start")
        com.CoUninitialize.side_effect=lambda:events.append("end")
        def review(*args,**opts):
            events.append("read")
            return dict(paths=[],history={},assets={})
        with patch.dict(sys.modules,pythoncom=com),patch.object(sys,"platform","win32"),patch.object(lifecycle,"preview_removal",side_effect=review):
            session.handle(dict(action="preview_removal",key="",whole=True,review=rev))
        self.assertEqual(events,["start","read","end"])


CHILD=r"""
import json,os,sys,subprocess
from pathlib import Path
from unittest.mock import patch
source,home=map(Path,sys.argv[1:])
assert home==Path.home() and str(sys.executable)==str(home/".project-monitor-env/bin/python")
sys.path.insert(0,str(source))
import setup_desktop as setup
with patch.object(setup,"prerequisites",return_value=([],[])),patch.object(setup,"spawn_dashboard"):
    assert setup.main(["--new-private-env"])==0
runtime=home/".project-monitor-gui/runtime"
sys.path.insert(0,str(runtime))
import gui_actions as gui, dashboard, lifecycle_jobs, cleanup_history, github_sender
assert gui.HERE==runtime
root=home/"Example"
root.mkdir()
cmd,env=gui.desktop.git_command()
subprocess.run([*cmd,"init","-q","--template=","."],cwd=root,env=env,check=True)
gui.perform("add",root,alias="Example",clients="codex")
gui.perform("mode",root,mode="summary")
body=dict(title="Fictional test",question="Progress?",idea="Example",next="Check")
subprocess.run([sys.executable,"-I","-B",str(root/".project-monitor/codex_note.py"),
                "question","--chat","fictional"],cwd=root,input=json.dumps(body).encode(),capture_output=True,check=True)
with github_sender.workspace(root/github_sender.STATE) as (pub,host):
    pub.set_control(github_sender.EXTRA_GRANT,"fixture")
session=dashboard.Session(gui,None)
listing=session.handle({"action":"list"})
approval=session.handle(dict(action="preview_removal",key="",whole=True,review=listing["review"]))
assert approval["assets"]["environment"] and approval["history"]["unverified"]==2
assert approval["history"]["pending"]==1 and approval["history"]["versions"]==1
assert "fixture" not in json.dumps(approval)
request=dict(action="uninstall",review=listing["review"],phrase="UNINSTALL",purge=True,clear=True,
             confirmed=True,approval=approval["approval"])
with patch("dashboard.threading.Thread") as thread:
    session.handle(request)
    args=thread.call_args.kwargs["args"]
with patch.object(lifecycle_jobs,"require_no_job"):
    session.run(*args)
assert session.task.get("uninstalled"),session.task
"""

if __name__=="__main__":
    unittest.main()
