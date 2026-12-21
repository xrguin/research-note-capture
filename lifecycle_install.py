"""Only a private installed runtime and a verified launcher belong to the app.
The checkout, interpreter, Git projects, website and OS accounts are independent.
"""
from pathlib import Path
import hashlib
import json
import os
import sys
import secrets
import re
import sqlite3

import desktop_support as desktop
import install_capture as capture
import setup_desktop as setup

FILES = tuple(dict.fromkeys((*capture.FILES, *capture.SHARED, *setup.REQUIRED_FILES,
    "project_timer.py", "desktop_jobs.py", "setup_desktop.py", "lifecycle.py",
    "lifecycle_folder.py", "lifecycle_jobs.py", "lifecycle_install.py")))
RECEIPT = "installed.json"


def check(ok):
    if not ok:
        raise setup.SetupError("Installation changed. Keep the files and check the original installer.")


def location():
    return Path.home() / ".project-monitor-gui" / "runtime"


def digest(p):
    check(p.is_file() and not p.is_symlink() and p.stat().st_nlink == 1 and p.resolve() == p)
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _read_manifest(root, files):
    check(root.resolve() == root and root.is_dir() and desktop.check_owner(root, private=True))
    check(set(p.name for p in root.iterdir()) == {RECEIPT, *(p.split("/")[0] for p in files)})
    lib = root/"labpilot"
    check(lib.resolve() == lib and lib.is_dir() and desktop.check_owner(lib, private=True))
    check(set(p.name for p in lib.iterdir()) == {p.split("/")[1] for p in files if "/" in p})
    digest(root/RECEIPT)
    receipt = json.loads((root/RECEIPT).read_bytes())
    check(type(receipt) is dict and set(receipt)=={"files","python","instance"})
    check(isinstance(receipt["instance"],str) and re.fullmatch("[a-f0-9]{32}",receipt["instance"]))
    check(receipt["files"] == {p: digest(root/p) for p in files})
    if receipt["python"] != str(setup.console_python(sys.executable, setup.native_platform())):
        raise setup.SetupError("Rerun Setup with the original approved Python environment. The existing app has been kept.")
    return receipt


def manifest(root):
    return _read_manifest(root, FILES)


# Exact file maps from the published desktop releases. Receipt contents
# alone cannot authorize an upgrade. The launcher paths did not change.
PREVIOUS = {
    "08fcd35dca16ed7b8da7536dd6a784a0b3e78c7dcb0fc41f8ab5b1db3e988f7d": "0ea8a0a",
    "37c21788fdbfabce122a43736dfde63c3aa5e4d2691eb6228a8d4902b3ee7701": "52f297c",
    "d616fd2d8d5f9b92915a9480029cc7d415d6a65f7ab776a8ba056c7cd76ee704": "32bad93",
}
LEGACY_FILES = tuple(p for p in FILES if p!="chrome_launch.py")


def identify(target, verified):
    if not os.path.lexists(target):
        return "fresh", None
    check(target.resolve()==target and target.is_dir() and desktop.check_owner(target,private=True))
    if os.path.lexists(target/"chrome_launch.py"):
        previous = manifest(target)
        check(previous["files"]==verified)
        return "current", previous
    previous = _read_manifest(target, LEGACY_FILES)
    revision = PREVIOUS.get(hashlib.sha256(json.dumps(previous["files"],sort_keys=True).encode()).hexdigest())
    if not revision:
        raise setup.SetupError("Unrecognized installation. Keep the current files and review this conflict.")
    return revision, previous


def inspect_install(source, python):
    target = location()
    parent = target.parent
    check(parent.resolve()==parent)
    if parent.exists():
        check(desktop.check_owner(parent,private=True))
    if os.path.lexists(parent/".installing"):
        raise setup.SetupError("Another setup is running or was interrupted. Keep the recovery folder and check it first.")
    verified={p:digest(source/p) for p in FILES}
    version, receipt=identify(target,verified)
    platform=setup.native_platform()
    app=launcher_path(platform)
    check(app.parent.resolve()==app.parent)
    if os.path.lexists(app):
        if receipt is None:
            raise setup.SetupError("A shortcut exists without a verified runtime. Check for a legacy installation before continuing.")
        verify_launcher(target,receipt)
    if version=="fresh":
        status="Reinstall (local index present)" if (parent/"selected.sqlite").is_file() else "New installation"
    elif version=="current":
        status="Already current" if app.exists() else "Repair missing shortcut"
    else:
        status="Verified upgrade from "+version
    return status,receipt,verified


def _promote(stage,target,previous,backup):
    if previous is None:
        check(not os.path.lexists(target))
        stage.rename(target)
        return
    # Do not race an active registry transaction. Keep the sender path and
    # interpreter fixed. No folder, credential or scheduling state is rewritten.
    import github_sender as sender
    import gui_actions
    try:
        with sender.registry() as db:
            if gui_actions.exclusive_registry(db):
                raise setup.SetupError("An exclusive trial sender needs separate review. No upgrade was applied.")
            check(_read_manifest(target,LEGACY_FILES)==previous)
            verify_launcher(target,previous)
            check(not os.path.lexists(backup))
            target.rename(backup)
            try:
                check(not os.path.lexists(target))
                stage.rename(target)
                manifest(target)
                # Finalize the private backup while a rollback can still
                # restore the previous app under the same sender lock.
                rollback=target.parent/("rollback-"+secrets.token_hex(12))
                check(not os.path.lexists(rollback))
                backup.parent.rename(rollback)
            except BaseException:
                if not os.path.lexists(target):
                    backup.rename(target)
                elif not os.path.lexists(stage):
                    target.rename(stage)
                    backup.rename(target)
                raise
    except (sqlite3.Error,PermissionError) as e:
        raise setup.SetupError("Close the other dashboard windows, let any active delivery finish, then retry Setup.") from e


def install(source, python):
    target=location()
    parent=target.parent
    _,previous,verified=inspect_install(source,python)
    if previous and previous["files"]==verified:
        return target
    parent.mkdir(mode=0o700, exist_ok=True)
    check(parent.resolve()==parent and desktop.check_owner(parent,private=True))
    pending=parent/".installing"
    pending.mkdir(mode=0o700)
    stage=pending/"new"
    backup=pending/"previous"
    try:
        stage.mkdir(mode=0o700)
        (stage/"labpilot").mkdir(mode=0o700)
        for p in FILES:
            setup.write_exclusive(stage/p,(source/p).read_bytes())
        receipt=dict(files=verified,python=str(python),instance=secrets.token_hex(16))
        setup.write_exclusive(stage/RECEIPT,json.dumps(receipt,sort_keys=True).encode())
        manifest(stage)
        _promote(stage,target,previous,backup)
        if previous is None:
            pending.rmdir()
    except BaseException:
        # Clean up only the files we just staged. Preserve a recovery copy
        # and stop if rollback was interrupted or unexpected data appeared.
        if not os.path.lexists(backup) and pending.is_dir() and not pending.is_symlink():
            if stage.is_dir() and not stage.is_symlink():
                if (stage/"labpilot").is_dir() and not (stage/"labpilot").is_symlink():
                    for p in (*FILES,RECEIPT):
                        (stage/p).unlink(missing_ok=True)
                    (stage/"labpilot").rmdir()
                stage.rmdir()
            pending.rmdir()
        raise
    return target


def launcher_path(system):
    if system == "mac":
        return Path.home()/"Desktop"/"Project Monitor.app"
    if system == "windows":
        return setup.windows_desktop()/"Project Monitor.lnk"
    data = Path(os.environ.get("XDG_DATA_HOME", ""))
    if not data.is_absolute():
        data = Path.home()/".local/share"
    return data/"applications"/"org.projectmonitor.desktop"


def verify(root):
    check(root == location())
    return verify_launcher(root,manifest(root))


def verify_launcher(root,receipt):
    platform = setup.native_platform()
    app = launcher_path(platform)
    if not os.path.lexists(app):
        return None
    check(app.resolve() == app and not app.is_symlink())
    if platform == "mac":
        for folder, names in ((app, {"Contents"}), (app/"Contents", {"Info.plist","MacOS"}),
                              (app/"Contents/MacOS", {"launcher"})):
            check(folder.is_dir() and folder.resolve() == folder and
                  {p.name for p in folder.iterdir()} == names)
        digest(app/"Contents/MacOS/launcher")
        digest(app/"Contents/Info.plist")
    else:
        digest(app)
    # Existing launchers are verified byte-for-byte (shortcut properties on Windows).
    check(setup.install_launcher(root, Path(receipt["python"]), platform, Path.home(), verify_only=True) == app)
    return app


def uninstall(root):
    app = verify(root)
    os.chdir(Path.home())
    if app:
        if setup.native_platform() == "mac":
            (app/"Contents/MacOS/launcher").unlink()
            (app/"Contents/Info.plist").unlink()
            (app/"Contents/MacOS").rmdir()
            (app/"Contents").rmdir()
            app.rmdir()
        else:
            app.unlink()
    manifest(root)
    for f in (*FILES, RECEIPT):
        (root/f).unlink()
    (root/"labpilot").rmdir()
    root.rmdir()
