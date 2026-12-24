import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cleanup_assets as assets


class CleanupTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home=Path(temp.name).resolve()
        self.patch(patch.object(Path,"home",return_value=self.home))
        assets.gui().mkdir(mode=0o700)

    def patch(self,p):
        self.addCleanup(p.stop)
        return p.start()

    def clone(self):
        self.source=self.home/"origin"
        self.source.mkdir()
        self.env=dict(os.environ,GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1",
                      GIT_AUTHOR_NAME="Test",GIT_COMMITTER_NAME="Test",
                      GIT_AUTHOR_EMAIL="test@example.invalid",GIT_COMMITTER_EMAIL="test@example.invalid")
        def run(cwd,*args):
            return subprocess.run(["git",*args],cwd=cwd,env=self.env,capture_output=True,
                                  check=True).stdout.decode().strip()
        self.run_git=run
        run(self.source,"init","-q","-b",assets.BRANCH)
        (self.source/"client.py").write_text("pass\n")
        (self.source/".gitignore").write_text("cache\n")
        run(self.source,"add",".")
        run(self.source,"commit","-qm","fixture")
        self.revision=run(self.source,"rev-parse","HEAD")
        self.repo=self.home/(".project-monitor-client-"+self.revision[:12])
        run(self.home,"-c","url."+self.source.as_uri()+".insteadOf="+assets.REMOTE,
            "clone","--no-local","--branch",assets.BRANCH,assets.REMOTE,str(self.repo))
        self.patch(patch.object(assets,"KNOWN",{self.revision}))
        return self.repo

    def test_known_source_and_development_repo(self):
        repo=self.clone()
        plan=assets.inventory()
        self.assertEqual(assets.describe(plan)["checkouts"],1)
        assets.remove(plan)
        self.assertFalse(repo.exists())
        self.assertTrue((self.source/"client.py").exists())

    def test_ledger_and_current_checkout(self):
        self.clone()
        self.patch(patch.object(assets,"KNOWN",set()))
        self.assertEqual(assets.describe(assets.inventory())["checkouts"],0)
        assets.record(self.repo,sys.executable)
        plan=assets.inventory()
        self.assertEqual(assets.describe(plan)["checkouts"],1)
        assets.remove(plan)
        self.assertFalse((assets.gui()/"sources.json").exists())

    def test_changes_after_preview(self):
        repo=self.clone()
        plan=assets.inventory()
        (repo/"cache").write_text("ignored local work")
        with self.assertRaises(ValueError):
            assets.remove(plan)
        self.assertTrue((repo/"cache").exists())
        self.assertIn(repo.name,assets.describe(assets.inventory())["retained"])

    def test_unknown_git_data_and_replaced_source(self):
        repo=self.clone()
        extra=repo/".git/private"
        extra.write_text("user note")
        self.assertIn(repo.name,assets.describe(assets.inventory())["retained"])
        extra.unlink()
        if os.name=="nt":       # a link needs a right of its own there
            return
        file=repo/"client.py"
        file.unlink()
        file.symlink_to(self.source/"client.py")
        self.assertIn(repo.name,assets.describe(assets.inventory())["retained"])

    def test_changed_remote_and_stash(self):
        repo=self.clone()
        self.run_git(repo,"remote","set-url","origin","https://example.invalid/private")
        self.assertIn(repo.name,assets.describe(assets.inventory())["retained"])
        self.run_git(repo,"remote","set-url","origin",assets.REMOTE)
        (repo/"client.py").write_text("private change")
        self.run_git(repo,"stash")
        self.assertIn(repo.name,assets.describe(assets.inventory())["retained"])

    def test_backup_and_extra(self):
        parent=assets.gui() / ("rollback-"+"a"*24)
        parent.mkdir(mode=0o700)
        # The first installation made its app without an icon.
        for name,(content,mode) in assets.setup.mac_files(assets.legacy(),assets.install.DIRECT_PYTHON,icon=False).items():
            path=parent/"previous.app"/name
            path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
            assets.setup.write_exclusive(path,content,mode)
        with patch.object(assets.setup,"native_platform",return_value="mac"):
            plan=assets.inventory()
            self.assertEqual(assets.describe(plan)["backups"],1)
            note=parent/"previous.app"/"notes"
            note.touch()
            with self.assertRaises(ValueError):
                assets.remove(plan)
            note.unlink()
            assets.remove(assets.inventory())
            self.assertFalse(parent.exists())

    def test_managed_backup_receipt(self):
        root=assets.gui()/("rollback-"+"b"*24)
        root.mkdir(mode=0o700)
        previous=root/"previous"
        previous.mkdir(mode=0o700)
        (previous/"labpilot").mkdir(mode=0o700)
        # Fixture set replaces the published file-map allowlist.
        values={}
        for name in ("dashboard.py","labpilot/engine.py"):
            (previous/name).write_text("pass\n")
            values[name]=assets.install.digest(previous/name)
        receipt={"python":sys.executable,"instance":"a"*32,"files":values}
        (previous/assets.install.RECEIPT).write_text(json.dumps(receipt))
        self.assertIn(root.name,assets.describe(assets.inventory())["retained"])
        with patch.dict(assets.install.PREVIOUS,{assets.install.map_digest(values):"fixture"}):
            plan=assets.inventory()
            self.assertEqual(assets.describe(plan)["backups"],1)
            (previous/"dashboard.py").write_text("local edit")
            with self.assertRaises(ValueError):
                assets.remove(plan)
            self.assertEqual((previous/"dashboard.py").read_text(),"local edit")

    @unittest.skipIf(os.name=="nt","Links need a right of their own on Windows")
    def test_bad_receipt_and_redirected_ancestor(self):
        bad=assets.gui()/"sources.json"
        bad.write_text('{"../private":"abc"}')
        outside=self.home/"outside"
        outside.mkdir()
        (outside/"research-note-capture").mkdir()
        (self.home/"Applications").symlink_to(outside,target_is_directory=True)
        plan=assets.inventory()
        self.assertIn("sources.json",assets.describe(plan)["retained"])
        self.assertIn("Applications/research-note-capture",assets.describe(plan)["retained"])
        assets.remove(plan)
        self.assertTrue(bad.exists())

    @unittest.skipIf(os.name=="nt","The environment of macOS and Ubuntu")
    def test_env_receipt_and_extra(self):
        root=self.home/".project-monitor-env"
        root.mkdir(mode=0o700)
        (root/"bin").mkdir(mode=0o700)
        (root/"bin/python").symlink_to(sys._base_executable)
        (root/"pyvenv.cfg").write_text("home = /test\n")
        self.assertIn(root.name,assets.describe(assets.inventory())["retained"])
        with patch.object(sys,"prefix",str(root)), patch.object(sys,"executable",str(root/"bin/python")):
            assets.record_env()
        plan=assets.inventory()
        self.assertTrue(assets.describe(plan)["environment"])
        with patch.object(assets.setup,"native_platform",return_value="windows"):
            self.assertFalse(assets.describe(assets.inventory())["environment"])
        extra=root/"notes"
        extra.touch()
        with self.assertRaises(ValueError):
            assets.remove(plan)
        extra.unlink()
        assets.remove(assets.inventory())
        self.assertFalse(root.exists())
        self.assertTrue(Path(sys._base_executable).is_file())


if __name__=="__main__":
    unittest.main()
