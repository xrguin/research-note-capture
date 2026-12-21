"""Upgrade-only cleanup of fictional releases in disposable homes."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cleanup_assets as assets
import gui_actions
import github_sender


class UpgradePruneTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home=Path(temp.name).resolve()
        self.mock(Path,"home",return_value=self.home)
        self.idle=self.mock(assets,"upgrade_idle",return_value=True)
        assets.gui().mkdir(mode=0o700)
        self.source=self.home/"current-install-source"
        self.source.mkdir()
        self.known=set()
        self.mock(assets,"KNOWN",self.known)
        self.previous={}
        self.mock(assets.install,"PREVIOUS",self.previous)
        self.env=dict(os.environ,GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1",
                      GIT_AUTHOR_NAME="Fixture",GIT_COMMITTER_NAME="Fixture",
                      GIT_AUTHOR_EMAIL="fixture@example.invalid",GIT_COMMITTER_EMAIL="fixture@example.invalid")
        self.origin=self.home/"test-origin"
        self.origin.mkdir()
        self.git(self.origin,"init","-q","-b",assets.BRANCH)
        (self.origin/".gitignore").write_text("cache\n")

    def mock(self,target,name,*args,**kwargs):
        mock=patch.object(target,name,*args,**kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def git(self,cwd,*args):
        return subprocess.run(["git",*args],cwd=cwd,env=self.env,capture_output=True,
                              check=True).stdout.decode().strip()

    def clone(self, *, known=True, generic=False):
        file=self.origin/"client.py"
        file.write_text(str(file.stat().st_size if file.exists() else 0)+"pass\n"+os.urandom(4).hex())
        self.git(self.origin,"add",".")
        self.git(self.origin,"commit","-qm","fixture release")
        revision=self.git(self.origin,"rev-parse","HEAD")
        if known:
            self.known.add(revision)
        name=".project-monitor-client" if generic else ".project-monitor-client-"+revision[:12]
        repo=self.home/name
        self.git(self.home,"-c","url."+self.origin.as_uri()+".insteadOf="+assets.REMOTE,
                 "clone","--no-local","--branch",assets.BRANCH,assets.REMOTE,str(repo))
        return repo,revision

    def backup(self, letter, *, known=True):
        root=assets.gui()/("rollback-"+letter*24)
        root.mkdir(mode=0o700)
        old=root/"previous"
        old.mkdir(mode=0o700)
        (old/"labpilot").mkdir(mode=0o700)
        values={}
        for name in ("dashboard.py","labpilot/engine.py"):
            (old/name).write_text("pass\n"+letter)
            values[name]=assets.install.digest(old/name)
        receipt={"python":str(assets.setup.console_python(sys.executable,assets.setup.native_platform())),
                 "instance":"a"*32,"files":values}
        (old/assets.install.RECEIPT).write_text(json.dumps(receipt))
        if known:
            self.previous[assets.install.map_digest(values)]="fixture"
        return root

    def prune(self):
        return assets.prune_upgrades(self.source)

    def test_prunes_verified_old_assets_only(self):
        old,_=self.clone()
        self.source,_=self.clone()
        previous=self.backup("a")
        unrelated=self.home/"project-monitor-client-work"
        unrelated.mkdir()
        not_a_candidate=assets.gui()/"rollback-not-a-release"
        not_a_candidate.mkdir()
        for file in (unrelated/"research.txt",not_a_candidate/"notes",
                     self.source/"current-local-work",assets.gui()/"environment.json"):
            file.write_text("keep")
        with gui_actions.index(create=True) as db:
            db.execute("INSERT INTO selected VALUES (?,?,?)",(str(unrelated),"fixture","identity"))
        environment=self.home/".project-monitor-env"
        environment.mkdir()
        (environment/"pyvenv.cfg").write_text("keep")
        runtime=assets.install.location()
        runtime.mkdir()
        (runtime/"active.txt").write_text("keep")
        self.assertEqual(self.prune(),(sorted([previous.name,old.name]),[not_a_candidate.name]))
        self.assertFalse(previous.exists())
        self.assertFalse(old.exists())
        for path in (self.source,unrelated,not_a_candidate,runtime,environment):
            self.assertTrue(path.is_dir())
        with gui_actions.index() as db:
            self.assertEqual(db.execute("SELECT root FROM selected").fetchall(),[(str(unrelated),)])
        for path in (assets.gui()/"environment.json",self.source/"current-local-work"):
            self.assertEqual(path.read_text(),"keep")

    def test_unknown_and_modified_candidates_are_retained(self):
        unknown,_=self.clone(known=False)
        changed,_=self.clone()
        (changed/"cache").write_text("ignored user data")
        stashed,_=self.clone()
        (stashed/"client.py").write_text("private work")
        self.git(stashed,"stash")
        locked,_=self.clone()
        (locked/".git/index.lock").touch()
        modified=self.backup("a")
        (modified/"previous/dashboard.py").write_text("changed")
        unrecognized=self.backup("b",known=False)
        self.assertEqual(self.prune(),([],sorted(p.name for p in
                         (unknown,changed,stashed,locked,modified,unrecognized))))
        self.assertEqual((changed/"cache").read_text(),"ignored user data")
        self.assertEqual((modified/"previous/dashboard.py").read_text(),"changed")
        # None of the modified, locked or unknown candidates reached deletion probes.
        self.idle.assert_not_called()

    def test_generic_checkout_requires_matching_enrollment(self):
        generic,revision=self.clone(generic=True)
        self.assertEqual(self.prune(),([],[generic.name]))
        receipt=assets.gui()/"sources.json"
        assets.setup.write_exclusive(receipt,json.dumps({generic.name:revision}).encode())
        self.assertEqual(self.prune(),([generic.name],[]))
        self.assertTrue(receipt.is_file())

    def test_known_prefix_directory_is_never_traversed_via_redirection(self):
        repo,revision=self.clone()
        renamed=self.home/"external-fictional-repo"
        repo.rename(renamed)
        # Use a directory symlink only where the test login is allowed to
        # create one. Windows also rejects junctions in ordinary_path.
        try:
            repo.symlink_to(renamed,target_is_directory=True)
        except OSError as error:
            self.skipTest(str(error))
        self.assertEqual(self.prune(),([],[repo.name]))
        self.assertEqual(self.git(renamed,"rev-parse","HEAD"),revision)
        self.idle.assert_not_called()

    def test_changed_after_probe_and_busy_assets_are_retained(self):
        old,_=self.clone()
        blocked=self.backup("a")
        clean=self.backup("b")
        def probe(root,entries):
            if root==old:
                (old/"cache").write_text("arrived during upgrade")
            return root!=blocked
        self.idle.side_effect=probe
        reasons={}
        self.assertEqual(assets.prune_upgrades(self.source,reasons=reasons),([clean.name],sorted([old.name,blocked.name])))
        self.assertIn("access",reasons[blocked.name])
        self.assertIn("changed",reasons[old.name])
        self.assertEqual((old/"cache").read_text(),"arrived during upgrade")
        self.assertTrue(blocked.is_dir())

    def test_selected_registered_and_unreadable_indexes_are_protected(self):
        selected,_=self.clone()
        registered,_=self.clone()
        old,_=self.clone()
        with gui_actions.index(create=True) as db:
            db.execute("INSERT INTO selected VALUES (?,?,?)",(str(selected/"subfolder"),"fixture","identity"))
        with github_sender.registry(create=True) as db:
            db.execute("INSERT INTO projects VALUES (?,?,?,?,?,?)",
                       ("fixture",str(registered),"fixture","origin","baseline",0))
        self.assertEqual(self.prune(),([old.name],sorted([selected.name,registered.name])))
        self.assertTrue(selected.is_dir())
        self.assertTrue(registered.is_dir())
        another=self.backup("a")
        with patch.object(gui_actions,"index",side_effect=OSError("locked index")):
            self.assertEqual(self.prune(),([],sorted([selected.name,registered.name,another.name])))
        self.assertTrue(another.is_dir())

    def test_partial_removal_reports_retained_without_widening_scope(self):
        bad=self.backup("a")
        good=self.backup("b")
        original=assets.remove_verified
        def remove(kind,root,entries):
            if root==bad:
                (bad/"previous/dashboard.py").unlink()
                raise PermissionError("simulated lock after first verified unlink")
            original(kind,root,entries)
        with patch.object(assets,"remove_verified",side_effect=remove):
            self.assertEqual(self.prune(),([good.name],[bad.name]))
        self.assertTrue((bad/"previous/labpilot/engine.py").is_file())
        self.assertEqual(self.prune(),([],[bad.name]))
        self.assertTrue((bad/"previous/labpilot/engine.py").is_file())

    @unittest.skipUnless(os.name=="posix","POSIX probe")
    def test_native_probe_only_inspects_verified_root_and_fails_closed(self):
        root=self.backup("a")
        probe=self._original_idle
        with patch.object(assets,"native_tool",return_value=None):
            self.assertFalse(probe(root,{}))
        with patch.object(assets,"native_tool",return_value="/usr/bin/lsof"), \
                patch.object(assets.subprocess,"run") as run:
            for status,stdout,stderr,expected in ((1,b"",b"",True),(0,b"42",b"",False),
                                                  (1,b"",b"warning",False),(2,b"",b"",False)):
                run.return_value=subprocess.CompletedProcess([],status,stdout,stderr)
                self.assertEqual(probe(root,{}),expected)
                self.assertEqual(run.call_args.args[0],["/usr/bin/lsof","-nP","-t","+D",str(root)])

    def test_windows_probe_exclusively_opens_only_candidate_paths(self):
        root=self.backup("a")
        entries=assets.backup(root)
        handle=Mock()
        open_file=Mock(return_value=handle)
        class Locked(Exception):
            pass
        modules={"win32con":SimpleNamespace(GENERIC_READ=0x80000000,DELETE=0x10000,OPEN_EXISTING=3),
                 "win32file":SimpleNamespace(CreateFile=open_file),
                 "pywintypes":SimpleNamespace(error=Locked)}
        with patch.dict(sys.modules,modules):
            self.assertTrue(assets.windows_idle(entries))
            self.assertEqual(handle.Close.call_count,len(entries))
            self.assertEqual({call.args[0] for call in open_file.call_args_list},{str(p) for p in entries})
            self.assertTrue(all(call.args[2]==0 for call in open_file.call_args_list))
            open_file.side_effect=Locked("in use")
            self.assertFalse(assets.windows_idle(entries))

    # Keep the original native function available when the fixture patches it.
    _original_idle=staticmethod(assets.upgrade_idle)


if __name__=="__main__":
    unittest.main()
