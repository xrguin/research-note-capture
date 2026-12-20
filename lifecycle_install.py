"""Only a private installed runtime and a verified launcher belong to the app.
The checkout, interpreter, Git projects, website and OS accounts are independent.
"""
from pathlib import Path
import hashlib
import json
import os
import sys
import tempfile
import secrets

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


def manifest(root):
    check(root.resolve() == root and root.is_dir() and desktop.check_owner(root, private=True))
    check(set(p.name for p in root.iterdir()) == {RECEIPT, *(p.split("/")[0] for p in FILES)})
    lib = root/"labpilot"
    check(lib.resolve() == lib and lib.is_dir() and desktop.check_owner(lib, private=True))
    check(set(p.name for p in lib.iterdir()) == {p.split("/")[1] for p in FILES if "/" in p})
    digest(root/RECEIPT)
    receipt = json.loads((root/RECEIPT).read_bytes())
    check(receipt["files"] == {p: digest(root/p) for p in FILES})
    check(receipt["python"] == str(setup.console_python(sys.executable, setup.native_platform())))
    return receipt


def install(source, python):
    target = location()
    parent = target.parent
    check(parent.resolve() == parent)
    parent.mkdir(mode=0o700, exist_ok=True)
    check(desktop.check_owner(parent, private=True))
    verified = {p: digest(source/p) for p in FILES}
    if os.path.lexists(target):
        check(manifest(target)["files"] == verified)
        return target
    stage = Path(tempfile.mkdtemp(prefix="install-", dir=parent))
    try:
        (stage/"labpilot").mkdir(mode=0o700)
        for p in FILES:
            setup.write_exclusive(stage/p, (source/p).read_bytes())
        receipt = dict(files=verified, python=str(python), instance=secrets.token_hex(16))
        setup.write_exclusive(stage/RECEIPT, json.dumps(receipt,sort_keys=True).encode())
        manifest(stage)
        check(not os.path.lexists(target))
        stage.rename(target)
    except Exception:
        # Never recursively remove unexpected files.
        for p in (*FILES, RECEIPT):
            (stage/p).unlink(missing_ok=True)
        (stage/"labpilot").rmdir()
        stage.rmdir()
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
    receipt = manifest(root)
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
    check(setup.install_launcher(root, Path(receipt["python"]), platform, Path.home()) == app)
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
