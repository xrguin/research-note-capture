"""Windows private directory compatibility and a disposable native installer test."""
from pathlib import Path
import os
import stat
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

SOURCE=Path(__file__).resolve().parent
sys.path.insert(0,str(SOURCE))
import desktop_support as desktop
import lifecycle_install as installer
import setup_desktop as setup

# CPython v3.14.10 Modules/posixmodule.c, os.mkdir(mode=0o700) on Windows.
# D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)
SYSTEM="S-1-5-18"
ADMIN="S-1-5-32-544"
OWNER_RIGHTS="S-1-3-4"
LOGIN="S-1-5-21-1234-5678-1000"
OTHER="S-1-5-21-1234-5678-1001"


class WindowsPermissions(unittest.TestCase):
    def check(self, *, owner=LOGIN, more=(), attributes=0, private=True, inherited=False, version=(3,14,10)):
        entries=[((0,19 if inherited else 3),0x1F01FF,sid) for sid in (SYSTEM,ADMIN,OWNER_RIGHTS)]
        entries.extend(more)
        acl=types.SimpleNamespace(GetAceCount=lambda:len(entries),GetAce=entries.__getitem__)
        sd=types.SimpleNamespace(GetSecurityDescriptorOwner=lambda:owner,GetSecurityDescriptorDacl=lambda:acl)
        api=types.SimpleNamespace(GetCurrentProcess=lambda:1)
        w=types.SimpleNamespace(OWNER_SECURITY_INFORMATION=1,DACL_SECURITY_INFORMATION=4,TokenUser=1,
              GetFileSecurity=lambda *args:sd,OpenProcessToken=lambda *args:1,
              GetTokenInformation=lambda *args:(LOGIN,),ConvertSidToStringSid=str,
              ACCESS_DENIED_ACE_TYPE=1,ACCESS_ALLOWED_ACE_TYPE=0)
        path=types.SimpleNamespace(lstat=lambda:types.SimpleNamespace(st_file_attributes=attributes))
        with (patch.dict(sys.modules,win32api=api,win32security=w),
              patch.object(desktop,"os",types.SimpleNamespace(name="nt")),
              patch.object(desktop,"sys",types.SimpleNamespace(version_info=version))):
            return desktop.check_owner(path,private=private)

    def test_offline_audit_requires_explicit_absolute_git(self):
        from labpilot.localgit import offline_only, git_executable
        for value in (None, "", "git", "git.exe", sys.executable):
            with self.assertRaises(RuntimeError):
                offline_only("subprocess.Popen", (value, "git --version", None, {}))
        offline_only("subprocess.Popen", (git_executable(), "git --version", None, {}))
        for event in ("os.posix_spawn", "os.exec", "os.system", "socket.connect"):
            with self.assertRaises(RuntimeError):
                offline_only(event, (git_executable(), (), {}))

    def test_current_login_and_cpython_private_directory(self):
        for version in ((3,13,0),(3,14,10)):
            with self.subTest(version=version):
                self.assertTrue(self.check(version=version))
                self.assertTrue(self.check(version=version,inherited=True))
        self.assertFalse(self.check(version=(3,12,9)))

    def test_owner_rights_never_substitutes_for_ownership(self):
        for owner in (OTHER,ADMIN,OWNER_RIGHTS):
            self.assertFalse(self.check(owner=owner))
        for sid in (OTHER,"S-1-1-0","S-1-5-32-545","S-1-3-5"):
            self.assertFalse(self.check(more=[((0,0),1,sid)]))
            self.assertFalse(self.check(more=[((0,0),2,sid)],private=False))
        self.assertFalse(self.check(more=[((9,0),1,LOGIN)]))
        self.assertFalse(self.check(attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT))

    def test_missing_dependency_does_not_imply_wrong_owner(self):
        with (patch.object(setup,"import_modules",side_effect=ImportError),
              patch.object(setup,"check_windows_owner") as owner):
            problems,_=setup.prerequisites(SOURCE,Path(sys.executable),"windows")
        self.assertTrue(any("pywin32 unavailable" in p for p in problems))
        self.assertFalse(any("PM-OWNER" in p for p in problems))
        owner.assert_not_called()

    def test_conflict_reports_step_before_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            home=Path(tmp).resolve()
            parent=home/".project-monitor-gui"
            parent.mkdir(mode=0o700)
            with patch.object(Path,"home",return_value=home),patch.object(desktop,"check_owner",return_value=False):
                with self.assertRaisesRegex(setup.SetupError,"PM-ACCESS"):
                    installer.inspect_install(SOURCE,Path(sys.executable))
            self.assertEqual(list(parent.iterdir()),[])


class ProjectSetup(unittest.TestCase):
    """Run identical per-folder setup and permission checks on all three platforms."""
    def test_project_in_new_repository(self):
        import subprocess
        import threading
        import gui_actions as gui
        class ReachedPairing(Exception):
            pass
        for label, clients, share in (("Ordinary", "codex", True),
                                      ("New Study", "claude,codex", True),
                                      ("Fictional-项目", "codex", True),
                                      ("Trial", "claude", False)):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                home=Path(tmp).resolve()
                root=home/label
                root.mkdir()
                with (patch.dict(os.environ,HOME=str(home),USERPROFILE=str(home)),
                      patch.object(gui.relay,"request",side_effect=AssertionError("No relay requests")),
                      patch.object(gui.relay,"connect_project",side_effect=ReachedPairing) as stop):
                    git,env=desktop.git_command()
                    if label=="New Study":
                        # A real local clone of a disposable fixture, with no remote access.
                        seed=home/"seed"
                        seed.mkdir()
                        subprocess.run([*git,"init","-q","--template=","--initial-branch=main","."],
                                       cwd=seed,env=env,check=True)
                        subprocess.run([*git,"-c","user.name=Test","-c","user.email=test@example.invalid",
                                        "commit","-q","--allow-empty","-m","Fixture"],cwd=seed,env=env,check=True)
                        subprocess.run([*git,"clone","-q","--template=","--no-hardlinks",str(seed),str(root)],
                                       cwd=home,env=env | {"GIT_ALLOW_PROTOCOL":"file"},check=True)
                    else:
                        subprocess.run([*git,"init","-q","--template=","--initial-branch=main","."],
                                       cwd=root,env=env,check=True)
                    self.assertTrue(gui.suggestions(root)["alias"])
                    with self.assertRaises(ReachedPairing):
                        gui.perform("setup",root,alias="Fictional",clients=clients,share=share,match=False,
                                    origin=gui.ORIGIN,pairing=lambda _:None,cancel=threading.Event())
                    stop.assert_called_once()
                    self.assertEqual(gui.client_flags(root),clients)
                    self.assertIn(str(root),gui.local_rows())
                    self.assertFalse((home/"other-project").exists())

    def test_local_and_connected_choices(self):
        # Exercise the native project helper, synthetic pairing, and chat consent.
        from test_dual_capture import DualCapture
        import gui_actions as gui
        import subprocess
        for mode in ("local", "chats", "summaries"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                home=Path(tmp).resolve()
                self.other=home/"Fictional Project"
                self.other.mkdir()
                with patch.dict(os.environ, HOME=str(home), USERPROFILE=str(home)):
                    git,env=desktop.git_command()
                    subprocess.run([*git,"init","-q","--template=","--initial-branch=main","."],
                                   cwd=self.other,env=env,check=True)
                    if mode=="local":
                        with patch.object(gui.relay,"request",side_effect=AssertionError("No relay requests")):
                            gui.perform("add",self.other,alias="Other",clients="claude,codex")
                        self.assertFalse((home/".project-monitor-sender").exists())
                    else:
                        DualCapture.connect_mock(self,setup=True,share=mode=="chats")
                    row,=gui.list_folders()
                    self.assertEqual(row["clients"],"claude,codex")
                    self.assertEqual(bool(row["connected"]),mode!="local")
                    self.assertEqual(bool(row["chats"]),mode=="chats")


@unittest.skipUnless(sys.platform=="win32","Requires native Windows and pywin32")
class NativeWindows(unittest.TestCase):
    def test_private_directory_descriptor(self):
        import win32api, win32security as w
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp).resolve()/"Private"
            path.mkdir(mode=0o700)
            sd=w.GetFileSecurity(str(path),w.OWNER_SECURITY_INFORMATION | w.DACL_SECURITY_INFORMATION)
            token=w.OpenProcessToken(win32api.GetCurrentProcess(),8)
            uid=w.GetTokenInformation(token,w.TokenUser)[0]
            acl=sd.GetSecurityDescriptorDacl()
            labels={w.ConvertSidToStringSid(uid):"login",ADMIN:"administrators",SYSTEM:"system",
                    OWNER_RIGHTS:"owner-rights","S-1-3-0":"creator-owner"}
            def label(sid):
                return labels.get(w.ConvertSidToStringSid(sid),"other")
            print("Fixture owner",label(sd.GetSecurityDescriptorOwner()),
                  "owner equals login",sd.GetSecurityDescriptorOwner()==uid,
                  "default token owner",label(w.GetTokenInformation(token,w.TokenOwner)),
                  "elevated",bool(w.GetTokenInformation(token,w.TokenElevation)),flush=True)
            print("Fixture permissions",[(entry[0],entry[1],label(entry[-1])) for entry in
                                          (acl.GetAce(i) for i in range(acl.GetAceCount()))],flush=True)
            self.assertEqual(w.ACCESS_ALLOWED_ACE_TYPE,0)
            self.assertEqual(w.ACCESS_DENIED_ACE_TYPE,1)
            if w.GetTokenInformation(token,w.TokenOwner)!=uid:
                with self.assertRaises(setup.SetupError): setup.check_windows_owner()
                self.assertFalse(desktop.check_owner(path,private=True))
            else:
                setup.check_windows_owner()
                self.assertTrue(desktop.check_owner(path,private=True))

    @unittest.skipUnless((SOURCE/"51957ad.zip").exists() and (SOURCE/"2b1ade4.zip").exists(),
                         "Requires archived desktop releases on a disposable runner")
    def test_native_releases(self):
        import subprocess
        for script, mode in (("test_tab_session.py", "-v"), ("test_release.py", "-v"),
                             ("test_release.py", "--native-upgrade"), ("test_legacy_clone.py", "--verify")):
            subprocess.run([sys.executable, "-I", "-B", str(SOURCE/script), mode],
                           env=dict(os.environ, PM_TEST_ARCHIVES=str(SOURCE)), check=True, timeout=120)

    def test_windowless_scheduled_interpreter(self):
        import json
        import subprocess
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        self.assertTrue(pythonw.is_file())
        with tempfile.TemporaryDirectory() as folder:
            subprocess.run([str(pythonw), "-I", "-B", str(SOURCE/"test_windows_silent.py"),
                            "--cycle", folder], check=True, timeout=100)
            receipt, = Path(folder).glob("*.json")
            record = json.loads(receipt.read_text())
            self.assertTrue(record["tick_ok"])
            self.assertGreaterEqual(record["tick_git_calls"], 6)
            self.assertEqual(record["silent_git_calls"], record["git_calls"])
            print("PASS pythonw scheduled sender", record, flush=True)

    def test_clean_and_retry(self):
        import win32api, win32security as w
        token=w.OpenProcessToken(win32api.GetCurrentProcess(),8)
        self.assertFalse(w.GetTokenInformation(token,w.TokenElevation),"Use a standard login for this test")
        setup.check_windows_owner()
        for retry in (False,True):
            with self.subTest(retry=retry), tempfile.TemporaryDirectory() as tmp:
                base=Path(tmp).resolve()
                home=base/"Synthetic Login"
                home.mkdir(mode=0o700)
                desk=home/"Fictional Desktop"
                desk.mkdir(mode=0o700)
                parent=home/".project-monitor-gui"
                if retry:
                    parent.mkdir(mode=0o700)
                    self.assertTrue(desktop.check_owner(parent,private=True))
                with (patch.object(Path,"home",return_value=home),patch.object(setup,"windows_desktop",return_value=desk),
                      patch.dict(os.environ,USERPROFILE=str(home),HOME=str(home)),
                      patch.object(setup,"spawn_dashboard") as spawn):
                    python=setup.console_python(sys.executable,"windows")
                    setup.check_windows_launcher(python)
                    self.assertEqual(installer.inspect_install(SOURCE,python)[0],"New installation")
                    self.assertEqual(parent.exists(),retry)
                    # Run the same entry point as a copied setup prompt. Chrome
                    # is never opened and the shortcut goes to a temporary desktop.
                    self.assertEqual(setup.main(["--check"]),0)
                    self.assertEqual(setup.main([]),0)
                    spawn.assert_called_once_with(parent/"runtime",python,"windows")
                    runtime=parent/"runtime"
                    self.assertTrue(runtime.is_dir())
                    self.assertTrue(desktop.check_owner(runtime,private=True))
                    self.assertTrue(desktop.check_owner(runtime/installer.RECEIPT,private=True))
                    launcher=setup.install_launcher(runtime,python,"windows",home)
                    self.assertEqual(launcher,desk/"Project Monitor.lnk")
                    self.assertEqual(installer.verify(runtime),launcher)
                    self.assertEqual(installer.inspect_install(SOURCE,python)[0],"Already current")
                    self.assertEqual(installer.install(SOURCE,python),runtime)
                    original=(runtime/"dashboard.py").read_bytes()
                    (runtime/"dashboard.py").write_bytes(original+b"\n# temporary change\n")
                    with self.assertRaises(setup.SetupError):
                        installer.inspect_install(SOURCE,python)
                    (runtime/"dashboard.py").write_bytes(original)
                    cwd=Path.cwd()
                    try:
                        installer.uninstall(runtime)
                    finally:
                        os.chdir(cwd)
                    self.assertFalse(runtime.exists() or launcher.exists())
                    self.assertFalse((home/".project-monitor-sender").exists())
                    self.assertEqual(spawn.call_count,1)


if __name__=="__main__":
    if sys.platform=="win32":
        # A child process can inherit the runner's temporary directory.
        # Use the current test login's own local folder for fixtures.
        from win32com.shell import shell, shellcon
        tempfile.tempdir=shell.SHGetFolderPath(0,shellcon.CSIDL_LOCAL_APPDATA,0,0)
    unittest.main()
