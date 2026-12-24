"""Installer acceptance gates. Use temporary login folders only."""
import contextlib
import io
import shutil
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import setup_release as release
import setup_desktop as setup
import lifecycle_install as install
import cleanup_assets as assets


class CloneVerification(unittest.TestCase):
    def test_exact_single_branch_clone_and_ignored_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp).resolve()/"Temporary Login"
            home.mkdir(mode=0o700)
            with patch.object(Path,"home",return_value=home), patch.dict(os.environ, HOME=str(home),
                    USERPROFILE=str(home), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                    GIT_AUTHOR_NAME="Ficción",GIT_COMMITTER_NAME="Ficción",
                    GIT_AUTHOR_EMAIL="fixture@example.invalid",GIT_COMMITTER_EMAIL="fixture@example.invalid"):
                def git(cwd, *args):
                    return subprocess.check_output(["git",*args], cwd=cwd).decode().strip()
                repo = home/"fixture"
                repo.mkdir(mode=0o700)
                git(repo,"init","-q","--template=","-b",assets.BRANCH)
                for name in (".gitignore", ".gitattributes", "setup_release.py", "window.py", "dashboard.py"):
                    shutil.copyfile(HERE/name, repo/name)
                git(repo,"add",".")
                git(repo,"commit","-qm","sample")
                revision=git(repo,"rev-parse","HEAD")
                source=home/(".project-monitor-client-"+revision[:12])
                git(home,"-c","url."+repo.as_uri()+".insteadOf="+assets.REMOTE,
                    "clone","--quiet","--single-branch","--branch",assets.BRANCH,"--no-tags","--template=",
                    assets.REMOTE,str(source))
                release.verify_source(source,revision)
                with self.assertRaisesRegex(setup.SetupError,"PM-SOURCE"):
                    release.verify_source(source,"0"*40)
                config=source/".git/config"
                original=config.read_bytes()
                config.write_bytes(original.replace(b"[core]",b"[core] # preserve local note"))
                with self.assertRaisesRegex(setup.SetupError,"PM-SOURCE"):
                    release.verify_source(source,revision)
                config.write_bytes(original)
                (source/".env").write_text("private work")
                with self.assertRaisesRegex(setup.SetupError,"PM-SOURCE"):
                    release.verify_source(source,revision)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / "Fictional Login"
        self.home.mkdir(mode=0o700)
        desktop = self.home/"Desktop"
        desktop.mkdir(mode=0o700)
        self.enterContext(patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
            XDG_DATA_HOME=str(self.home/".local/share"), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull))
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        self.enterContext(patch.object(setup, "windows_desktop", return_value=desktop))
        self.enterContext(patch.object(setup, "prerequisites", return_value=([], [])))
        self.platform = setup.native_platform()
        self.python = Path(sys.executable)
        self.probe = self.enterContext(patch.object(setup, "spawn_dashboard", side_effect=self.ready))
        self.revision = "8"*40
        self.source = HERE
        self.verification = self.enterContext(patch.object(release, "verify_source"))
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def ready(self, runtime, python, system, *, probe):
        self.assertEqual((runtime, python, system), (install.location(), self.python, self.platform))
        self.assertTrue((runtime.parent/".upgrading").is_dir())
        instance = install.manifest(runtime)["instance"]
        with patch.object(setup, "__file__", str(runtime/"setup_desktop.py")):
            setup.confirm_ready(instance, probe)

    def run_setup(self):
        return release.apply_release(self.source, self.revision, self.python, self.platform)

    def test_fresh_install_and_retry_require_new_instance_bound_ack_each_time(self):
        for _ in range(2):
            self.assertEqual(self.run_setup(), 0)
            self.assertIn("PM-READY:", self.out.getvalue())
            self.assertFalse((assets.gui()/".upgrading").exists())
            self.assertIsNotNone(install.verify(install.location()))
        self.assertEqual(self.probe.call_count, 2)
        self.assertNotEqual(*[c.kwargs["probe"] for c in self.probe.call_args_list])
        self.assertEqual(self.verification.call_count, 4)

    def test_only_preview_cannot_print_success_or_delete(self):
        with patch.object(assets, "prune_upgrades") as prune:
            self.assertEqual(setup.main(["--check"]), 0)
            self.assertIn("CHECK ONLY", self.out.getvalue())
            self.assertNotIn("PM-READY:", self.out.getvalue())
            self.assertFalse(assets.gui().exists())
            self.probe.assert_not_called()
            prune.assert_not_called()

    def test_no_ack_or_wrong_instance_preserves_previous_copies(self):
        self.probe.side_effect = None
        with patch.object(release, "READY_TIMEOUT", 0), patch.object(assets, "prune_upgrades") as prune:
            with self.assertRaisesRegex(setup.SetupError, "PM-WINDOW"):
                self.run_setup()
            prune.assert_not_called()
        self.assertFalse((assets.gui()/".upgrading").exists())
        root = install.location()
        with release.release_lock() as lock, patch.object(setup, "__file__", str(root/"setup_desktop.py")):
            setup.confirm_ready("0"*32, "0"*48)
            setup.confirm_ready("0"*32, "../unverified")
            self.assertEqual([p.name for p in lock.iterdir()], ["owner"])
        self.assertNotIn("PM-READY:", self.out.getvalue())

    def test_changed_source_or_missing_launcher_prevents_cleanup(self):
        def changed(*args, **kw):
            self.ready(*args, **kw)
            app = install.launcher_path(self.platform)
            app.rename(app.with_name("saved-launcher"))
        self.probe.side_effect = changed
        with patch.object(assets, "prune_upgrades") as prune:
            with self.assertRaisesRegex(setup.SetupError, "PM-VERIFY"):
                self.run_setup()
            prune.assert_not_called()
        self.assertNotIn("PM-READY:", self.out.getvalue())

    def test_busy_setup_or_missing_prerequisite_never_writes_runtime(self):
        with release.release_lock(), self.assertRaisesRegex(setup.SetupError, "PM-BUSY"):
            self.run_setup()
        self.verification.reset_mock()
        with patch.object(setup, "prerequisites", return_value=(["pywin32 unavailable"], [])):
            with self.assertRaisesRegex(setup.SetupError, "PM-CHECK"):
                self.run_setup()
        self.verification.assert_not_called()
        with patch.object(setup, "prerequisites", return_value=([], ["missing"])):
            with self.assertRaisesRegex(setup.SetupError, "PM-CHECK"):
                self.run_setup()
        self.probe.assert_not_called()
        self.assertFalse(install.location().exists())

    def test_busy_directory_moves_receipt_last_and_preserves_locked_files(self):
        self.run_setup()
        runtime = install.location()
        original = install.manifest(runtime)
        stage = self.home/"pending"/"new"
        stage.parent.mkdir(mode=0o700)
        backup = stage.parent/"previous"
        shutil.copytree(runtime, stage)
        replacement = dict(original, instance="b"*32)
        (stage/install.RECEIPT).write_text(json.dumps(replacement))
        rename = Path.rename
        locked = [runtime/"gui_actions.py", stage/"window.py", stage.parent]
        for block in [*locked, None]:
            with self.subTest(block=block):
                moved = []
                def move(path, dest):
                    if path == block:
                        raise PermissionError("Synthetic busy file")
                    moved.append((path, dest))
                    return rename(path, dest)
                with patch.object(Path, "rename", move):
                    if block:
                        with self.assertRaises(PermissionError):
                            install._replace_in_directory(stage, runtime, original, backup)
                        self.assertEqual(install.manifest(runtime),original)
                        self.assertEqual(install.manifest(stage),replacement)
                        self.assertFalse(backup.exists())
                    else:
                        install._replace_in_directory(stage, runtime, original, backup)
                        self.assertEqual(install.manifest(runtime),replacement)
                        self.assertEqual(moved[0][0],runtime/install.RECEIPT)
                        self.assertEqual(moved[-2][1],runtime/install.RECEIPT)
                        copies = list(runtime.parent.glob("rollback-*"))
                        self.assertEqual(len(copies),1)
                        self.assertEqual(install.manifest(copies[0]/"previous"),original)

    def test_cleanup_failure_never_reports_complete(self):
        with patch.object(assets, "prune_upgrades", return_value=([], ["old-version"])):
            self.assertEqual(self.run_setup(), 2)
        self.assertIn("PM-RETAINED:", self.out.getvalue())
        self.assertNotIn("PM-READY:", self.out.getvalue())


def native_upgrade():
    """The hosted runner supplies archived releases from this branch."""
    import zipfile
    system = setup.native_platform()
    python = Path(sys.executable)
    for version in ("51957ad", "2b1ade4", "14255a1", "1540ac0", "108c339", "de3dc1b"):
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            home = Path(tmp).resolve()/"Fictional Login"
            home.mkdir(mode=0o700)
            desk = home/"Desktop"
            desk.mkdir(mode=0o700)
            stack.enter_context(patch.object(Path, "home", return_value=home))
            stack.enter_context(patch.dict(os.environ, HOME=str(home), USERPROFILE=str(home),
                                            XDG_DATA_HOME=str(home/".local/share")))
            stack.enter_context(patch.object(setup, "windows_desktop", return_value=desk))
            runtime = install.location()
            for folder in (runtime.parent, runtime, runtime/"labpilot"):
                folder.mkdir(mode=0o700)
            with zipfile.ZipFile(Path(os.environ["PM_TEST_ARCHIVES"])/(version+".zip")) as archive:
                for name in install.V23_FILES:
                    setup.write_exclusive(runtime/name, archive.read(name))
            previous = dict(instance="0"*32, python=str(python),
                            files={name:install.digest(runtime/name) for name in install.V23_FILES})
            setup.write_exclusive(runtime/install.RECEIPT, json.dumps(previous).encode())
            setup.install_launcher(runtime, python, system, home)
            assert install.inspect_install(HERE, python)[0] == "Verified upgrade from "+version
            # Keep an actual older server session alive throughout the swap.
            runner = """
from pathlib import Path
import os,sys
sys.path.insert(0,str(Path.cwd()))
os.chdir(Path.home())
import dashboard, gui_actions
session=dashboard.Session(gui_actions, None)
print('active',flush=True)
if input()=='skip': sys.exit(0)
try:
    session.handle({'action':'list'})
except dashboard.Problem as exc:
    assert 'installation changed' in str(exc)
else:
    raise AssertionError('obsolete dashboard allowed an operation')
"""
            # The published dashboard moves out of its installation directory.
            with subprocess.Popen([str(python), "-I", "-B", "-c", runner], cwd=runtime,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as old:
                try:
                    assert old.stdout.readline().strip()=="active"
                    def confirm(root, python, system, *, probe):
                        assert list(root.parent.glob("rollback-*"))
                        with patch.object(setup, "__file__", str(root/"setup_desktop.py")):
                            setup.confirm_ready(install.manifest(root)["instance"], probe)
                    with patch.object(setup, "spawn_dashboard", side_effect=confirm), \
                         patch.object(setup, "prerequisites", return_value=([], [])), \
                         patch.object(release, "verify_source"):
                        code=release.apply_release(HERE, "8"*40, python, system)
                    assert code==0, code
                    assert not list(runtime.parent.glob("rollback-*"))
                    assert install.inspect_install(HERE, python)[0]=="Already current"
                finally:
                    old.communicate("\n" if install.manifest(runtime)["instance"]!=previous["instance"] else "skip\n", timeout=20)
                assert old.returncode==0, old.returncode
            print("PASS real previous runtime and idle session",version,system,flush=True)


if __name__ == "__main__":
    if sys.platform == "win32":
        from win32com.shell import shell, shellcon
        tempfile.tempdir=shell.SHGetFolderPath(0,shellcon.CSIDL_LOCAL_APPDATA,0,0)
    if sys.argv[1:] == ["--native-upgrade"]:
        native_upgrade()
    else:
        unittest.main()
