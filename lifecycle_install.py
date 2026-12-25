"""Only a private installed runtime and a verified launcher belong to the app.
The checkout, interpreter, Git projects, website and OS accounts are independent.
"""
from contextlib import contextmanager
from pathlib import Path
import hashlib
import json
import os
import sys
import secrets
import re
import sqlite3

import desktop_support as desktop
import setup_desktop as setup

# The runtime of version 23, spelled out because installed copies must keep matching it.
V23_FILES = (
    "codex_note.py", "single_user.py", "DRAFTING_RULE.md", "labpilot/__init__.py", "labpilot/engine.py",
    "labpilot/notes.py", "labpilot/render.py", "labpilot/localgit.py", "github_sender.py", "relay_sender.py",
    "labpilot/note_transport.py", "conversation_hooks.py", "chat_extras.py", "desktop_support.py",
    "dashboard.py", "index.html", "style.css", "app.js", "gui_actions.py", "install_capture.py",
    "chrome_launch.py", "project_timer.py", "desktop_jobs.py", "setup_desktop.py", "lifecycle.py",
    "lifecycle_folder.py", "lifecycle_jobs.py", "lifecycle_install.py",
    "cleanup_assets.py", "cleanup_history.py", "cleanup_local.py")
REMOVED_IN_24 = ("index.html", "style.css", "app.js", "chrome_launch.py")
# The first version 24, which had no icon.
FILES_24 = tuple(p for p in V23_FILES if p not in REMOVED_IN_24) + (
    "folder_mode.py", "live_feed.py", "figures.py", "figure_days.py", "research_day.py", "exchange.py",
    "daily_line.py", "agy_hooks.py",
    "window.py", "window_dialogs.py", "window_research.py", "window_style.py")
ICONS = ("icon.icns", "icon.png", "icon.ico")
FILES = FILES_24 + ICONS
PRE_CLEAN_FILES = V23_FILES[:-3]
RECEIPT = "installed.json"


def check(ok, detail=None):
    if not ok:
        raise setup.SetupError(detail or "Installation changed. Keep the files and check the original installer.")


def private_directory(path, label):
    check(path.resolve()==path and path.is_dir(),
          f"PM-PATH: The {label} is missing or redirected. Keep the installation and verify its location.")
    check(desktop.check_owner(path,private=True),
          f"PM-ACCESS: Could not verify ownership and private permissions for the {label}. "
          "Use the original login. Keep existing files and security settings.")


def try_lock(path, mode="a+b"):
    """The open lock file, or None if another process holds it. The system frees it when its owner ends."""
    stream = open(path, mode)
    try:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        stream.close()
        return None
    return stream


def setup_running():
    """True while the Setup marker counts. A marker whose Setup no longer runs does not.

    A marker without an owner file, as version 23 makes it, always counts.
    """
    marker = location().parent / ".upgrading"
    owner = marker / "owner"
    if not os.path.lexists(marker):
        return False
    if owner.is_symlink() or not owner.is_file():
        return True
    try:
        stream = try_lock(owner, "r+b")
    except OSError:
        return True
    if stream is None:
        return True
    stream.close()
    return False


def _ready_or_owner(name):
    return name == "owner" or bool(re.fullmatch("[a-f0-9]{48}", name))


def take_marker(marker):
    """The lock of a marker whose Setup is gone, now held by this process. None if the marker counts."""
    owner = marker / "owner"
    try:
        if owner.is_symlink() or not owner.is_file() or not all(_ready_or_owner(p.name) for p in marker.iterdir()):
            return None
        stream = try_lock(owner, "r+b")
        if stream and not os.path.samestat(os.fstat(stream.fileno()), owner.lstat()):
            stream.close()
            return None
    except OSError:
        return None
    return stream


def clear_marker(marker):
    """Remove what a Setup itself puts in its marker: the owner file and a ready receipt."""
    private_directory(marker, "setup folder")
    for path in marker.iterdir():
        if _ready_or_owner(path.name):
            path.unlink()


def remove_stale_marker():
    """For the window at its start: Uninstall refuses the app folder while a marker is left in it."""
    marker = location().parent / ".upgrading"
    stream = take_marker(marker) if os.path.lexists(marker) else None
    if stream is None:
        return
    with stream:
        if os.name == "nt":
            stream.close()      # Windows does not delete an open file
        clear_marker(marker)
        marker.rmdir()


def location():
    return Path.home() / ".project-monitor-gui" / "runtime"


def digest(p):
    check(p.is_file() and not p.is_symlink() and p.stat().st_nlink == 1 and p.resolve() == p,
          "PM-FILE: A required setup file is missing, linked or redirected. Keep the files and check the checkout.")
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _read_manifest(root, files):
    private_directory(root,"runtime directory")
    check(set(p.name for p in root.iterdir()) == {RECEIPT, *(p.split("/")[0] for p in files)})
    lib = root/"labpilot"
    private_directory(lib,"runtime library directory")
    check(set(p.name for p in lib.iterdir()) == {p.split("/")[1] for p in files if "/" in p})
    digest(root/RECEIPT)
    receipt = json.loads((root/RECEIPT).read_bytes())
    check(type(receipt) is dict and set(receipt)=={"files","python","instance"})
    check(isinstance(receipt["instance"],str) and re.fullmatch("[a-f0-9]{32}",receipt["instance"]))
    check(receipt["files"] == {p: digest(root/p) for p in files},
          "PM-CONTENT: Installed files differ from the installation receipt. Keep the original files for review.")
    if receipt["python"] != str(setup.console_python(sys.executable, setup.native_platform())):
        raise setup.SetupError("Rerun Setup with the original approved Python environment. The existing app has been kept.")
    return receipt


def manifest(root):
    return _read_manifest(root, FILES)


# Exact file maps from the published desktop releases. Receipt contents
# alone cannot authorize an upgrade. The launcher paths did not change.
PREVIOUS = {
    "f641afde7171b7e9d43ca72e56dbbf8d5b18c503445a9ef38c290c0112be4fa5": "d310a45",   # on one computer only
    "adf589f861e0afc9bc80ab3fc0cd54e90df56245514c17f6199db5971df84cee": "ace2d53",   # on the same computer
    "5103a7e98b867981c345d843a54efffeb14286000dc6f564f9ddb0bb6f3d991b": "41293d7",   # on the same computer
    "f34db237488849f9eb50114a240fe817b1f46c0c4491e27fa3fb1cab0db65ab4": "4c55ae3",   # on the same computer
    "520a4833b0a114dadeb3e2d8478cebfaebf686c6b475ce46c1df5386c0803a71": "de3dc1b",
    "f69a0c8b8fe0908d862c0194b445c161e0bff0fc28cf227d2ef74336737e2fcb": "108c339",
    "d20560adb0061fb54da6b29d1f1c7a8d060d507a58ccafab7cfc04630f324d6e": "1540ac0",
    "1537103cecfb96de24cb96af7450e389da8d2e522bdf5d4f802c5849d8e6af33": "14255a1",
    "62107104b22ee0d7970d8302275e7a02e83d660f1dd2d605684989ca1f546f0a": "2b1ade4",
    "76178b5ce9866696f2ac036bef258d7e428c4939334e2269975cf941abb25394": "51957ad",
    "2ffe400a655e952133ca9956143dddb12f0f548841495660fceb9747068a4758": "e121eae",
    "abdbee5f0dce5a48038752ced90c3cbef811f44482a6622ba8cc5ee0f5c95969": "8d7221c",
    "ff176d47f50b081f7df5efb550bcf7096d6c12354486fadbd87df8893fcfcf97": "9f3963f",
    "08fcd35dca16ed7b8da7536dd6a784a0b3e78c7dcb0fc41f8ab5b1db3e988f7d": "0ea8a0a",
    "37c21788fdbfabce122a43736dfde63c3aa5e4d2691eb6228a8d4902b3ee7701": "52f297c",
    "d616fd2d8d5f9b92915a9480029cc7d415d6a65f7ab776a8ba056c7cd76ee704": "32bad93",
}
LEGACY_FILES = tuple(p for p in PRE_CLEAN_FILES if p!="chrome_launch.py")


DIRECT_COMMIT = "349c4c5527f357abbc675031e0549eb9a36ec249"
DIRECT_DIGEST = "80b3d78a9b780a4c666534ea8c30efe4725659c34ad2e3b6b9c7b768616d2172"
DIRECT_PYTHON = Path("/opt/anaconda3/bin/python3")
DIRECT_STATUS = "Verified direct Mac launcher upgrade from " + DIRECT_COMMIT[:7]
DIRECT_FILES = (
    ".gitattributes", ".gitignore", "AGENTS.md", "CLAUDE.md", "DRAFTING_RULE.md", "README.md",
    "SOURCE_SETUP.md", "app.js", "chat_extras.py", "check_loopback.py", "codex_note.py",
    "conversation_hooks.py", "dashboard.py", "desktop_jobs.py", "desktop_support.py",
    "github_sender.py", "gui_actions.py", "index.html", "install_capture.py",
    "labpilot/__init__.py", "labpilot/engine.py", "labpilot/localgit.py",
    "labpilot/note_transport.py", "labpilot/notes.py", "labpilot/render.py", "onboard.py",
    "project_timer.py", "relay_sender.py", "requirements-desktop.txt", "setup_desktop.py",
    "single_user.py", "style.css", "test_desktop.py", "test_gui_actions.py", "test_setup_desktop.py",
)


def map_digest(files):
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def verify_direct_head(repo):
    git = repo / ".git"
    check(git.is_dir() and git.resolve() == git)

    def read(path):
        check(path.resolve() == path and setup.ordinary_path(path) and path.stat().st_size < 1048576)
        return path.read_text(encoding="ascii").splitlines()

    head, = read(git / "HEAD")
    if head == DIRECT_COMMIT:
        return
    match = re.fullmatch(r"ref: (refs/heads/[a-zA-Z0-9_./-]+)", head)
    check(match is not None)
    ref = match.group(1)
    check(all(part not in ("", ".", "..") for part in ref.split("/")))
    if os.path.lexists(git / ref):
        check(read(git / ref) == [DIRECT_COMMIT])
    else:
        check([line for line in read(git / "packed-refs") if line.endswith(" " + ref)]
              == [DIRECT_COMMIT + " " + ref])


def verify_direct_launcher():
    repo = Path.home() / "Applications" / "research-note-capture"
    app = launcher_path("mac")
    try:
        check(repo.resolve() == repo and repo.is_dir() and desktop.check_owner(repo))
        verify_direct_head(repo)
        check(map_digest({p: digest(repo / p) for p in DIRECT_FILES}) == DIRECT_DIGEST)
        check(DIRECT_PYTHON.is_file() and os.access(DIRECT_PYTHON, os.X_OK))
        check(verify_launcher(repo, {"python": str(DIRECT_PYTHON)}) == app)
        for path in (app, app / "Contents", app / "Contents/MacOS", app / "Contents/Info.plist",
                     app / "Contents/MacOS/launcher"):
            check(desktop.check_owner(path))
    except (OSError, ValueError) as error:
        raise setup.SetupError("The existing Mac shortcut or its original checkout could not be verified. "
                               "Keep the installation and review the conflict.") from error
    return app


@contextmanager
def direct_idle(registry):
    import desktop_jobs as jobs
    import gui_actions
    import relay_sender as relay

    if registry is not None:
        for table in ("projects", "desktop_job", "desktop_basic_job", "timer_projects"):
            if relay.table_exists(registry, table) and registry.execute(
                    "SELECT 1 FROM " + table + " LIMIT 1").fetchone():
                raise setup.SetupError("The direct Mac installation has registered folders or scheduled work. "
                                       "Keep the existing installation and review its sender before upgrading.")
    # The old release bound hooks to its source interpreter and install_capture.py.
    # A selection may own hooks. Do not open those projects or their client settings.
    with gui_actions.index() as index:
        if index is not None and index.execute("SELECT 1 FROM selected LIMIT 1").fetchone():
            raise setup.SetupError("The direct Mac installation has selected folders that may use its original hooks. "
                                   "Keep the installation and review those bindings before upgrading.")
        directory, plist, domain, destination = jobs.mac_paths()
        if (directory.resolve() != directory or (directory.exists() and
                (not directory.is_dir() or not desktop.check_owner(directory))) or os.path.lexists(plist)):
            raise setup.SetupError("An existing or redirected Mac sender configuration needs review before upgrading.")
        if not jobs.mac_service_missing(jobs.launchctl("print", destination, check=False), domain):
            raise setup.SetupError("The existing Mac sender could not be confirmed inactive. Keep the installation.")
        yield


def identify(target, verified):
    if not os.path.lexists(target):
        return "fresh", None
    private_directory(target,"existing runtime directory")
    # The newest file of each file list tells which list an installation has.
    icons = ICONS if os.path.lexists(target/"icon.png") else ()
    if os.path.lexists(target/"window.py"):
        previous = _read_manifest(target, FILES_24 + icons)
        if previous["files"] == verified:
            return "current", previous
    elif os.path.lexists(target/"cleanup_history.py"):
        previous = _read_manifest(target, V23_FILES + icons)
        if previous["files"] == verified:
            return "current", previous
    elif os.path.lexists(target/"chrome_launch.py"):
        previous = _read_manifest(target, PRE_CLEAN_FILES)
    else:
        previous = _read_manifest(target, LEGACY_FILES)
    revision = PREVIOUS.get(map_digest(previous["files"]))
    if not revision:
        raise setup.SetupError("Unrecognized installation. Keep the current files and review this conflict.")
    return revision, previous


def inspect_install(source, python):
    target = location()
    parent = target.parent
    check(parent.resolve()==parent,"PM-PATH: The local app folder is redirected. Check its location before retrying.")
    if os.path.lexists(parent):
        private_directory(parent,"local app folder")
    if os.path.lexists(parent/".installing"):
        raise setup.SetupError("Another setup is running or was interrupted. Keep the recovery folder and check it first.")
    verified={p:digest(source/p) for p in FILES}
    version, receipt=identify(target,verified)
    platform=setup.native_platform()
    app=launcher_path(platform)
    check(app.parent.resolve()==app.parent,"PM-DESKTOP: The shortcut folder is redirected. Keep the original shortcut.")
    if os.path.lexists(app):
        if receipt is None and platform == "mac":
            verify_direct_launcher()
            import github_sender as sender
            try:
                with sender.registry() as registry, direct_idle(registry):
                    pass
            except sqlite3.Error as error:
                raise setup.SetupError("The original folder index or sender registry is busy or unreadable.") from error
            return DIRECT_STATUS, None, verified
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


def _promote_direct(stage, target, python):
    pending = stage.parent
    backup = pending / "previous.app"
    app = verify_direct_launcher()
    replacement = setup.mac_launcher(target, python, pending)
    rollback = target.parent / ("rollback-" + secrets.token_hex(12))
    saved = installed = replaced = False
    try:
        check(not any(os.path.lexists(p) for p in (backup, target, rollback)))
        app.rename(backup)
        saved = True
        stage.rename(target)
        installed = True
        check(not os.path.lexists(app))
        replacement.rename(app)
        replaced = True
        check(verify(target) == app)
        pending.rename(rollback)
    except BaseException:
        if replaced:
            app.rename(replacement)
        if installed:
            target.rename(stage)
        if saved:
            check(not os.path.lexists(app))
            backup.rename(app)
        raise


def _promote(stage,target,previous,backup, *, direct=False, python=None):
    if previous is None and not direct:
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
            if direct:
                with direct_idle(db):
                    _promote_direct(stage, target, python)
                return
            # A pre-upgrade dashboard has no cooperative close protocol.
            # Hold the existing selection transaction during the swap. Old
            # authenticated sessions reject edits to a new receipt instance.
            with gui_actions.index():
                _swap_verified(stage, target, previous, backup)
    except (sqlite3.Error,PermissionError) as e:
        raise setup.SetupError("Close an open Project Monitor only if it is busy. Let active delivery finish and retry Setup.") from e


def _replace_in_directory(stage, target, previous, backup):
    """A Windows venv launcher can hold the directory even after Python chdirs.

    Leave that directory in place. Withdraw the old receipt before changing
    any code and publish the new receipt last. Never force a locked file.
    The two versions may have different file lists.
    """
    old = tuple(previous["files"])
    check(_read_manifest(target, old) == previous)
    replacement = manifest(stage)
    verify_launcher(target, previous)
    rollback = target.parent / ("rollback-" + secrets.token_hex(12))
    check(not os.path.lexists(rollback))
    backup.mkdir(mode=0o700)
    saved, placed = [], []
    try:
        (backup/"labpilot").mkdir(mode=0o700)
        for name in (RECEIPT, *old):
            check(not os.path.lexists(backup/name))
            (target/name).rename(backup/name)
            saved.append(name)
        check(_read_manifest(backup, old) == previous)
        for name in (*FILES, RECEIPT):
            check(not os.path.lexists(target/name))
            (stage/name).rename(target/name)
            placed.append(name)
        check(manifest(target) == replacement)
        verify_launcher(target, replacement)
        (stage/"labpilot").rmdir()
        stage.rmdir()
        backup.parent.rename(rollback)
    except BaseException:
        # If even recovery is blocked, leave the private journal and all
        # remaining files intact. A later installer refuses an interrupted swap.
        stage.mkdir(mode=0o700, exist_ok=True)
        (stage/"labpilot").mkdir(mode=0o700, exist_ok=True)
        for name in reversed(placed):
            check(not os.path.lexists(stage/name))
            (target/name).rename(stage/name)
        for name in reversed(saved):
            check(not os.path.lexists(target/name))
            (backup/name).rename(target/name)
        check(_read_manifest(target, old) == previous)
        if (backup/"labpilot").exists():
            (backup/"labpilot").rmdir()
        backup.rmdir()
        raise


def _swap_verified(stage, target, previous, backup):
    check(_read_manifest(target,tuple(previous["files"]))==previous)
    verify_launcher(target,previous)
    check(not os.path.lexists(backup))
    try:
        target.rename(backup)
    except PermissionError as exc:
        if (setup.native_platform() == "windows" and getattr(exc, "winerror", None) == 32
                and PREVIOUS.get(map_digest(previous["files"])) in (
                    "51957ad", "2b1ade4", "14255a1", "1540ac0", "108c339", "de3dc1b", "d310a45", "ace2d53",
                    "41293d7", "4c55ae3")):
            return _replace_in_directory(stage, target, previous, backup)
        raise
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


def install(source, python):
    target=location()
    parent=target.parent
    status,previous,verified=inspect_install(source,python)
    if previous and previous["files"]==verified:
        return target
    parent.mkdir(mode=0o700, exist_ok=True)
    private_directory(parent,"local app folder")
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
        direct = status == DIRECT_STATUS
        _promote(stage,target,previous,backup,direct=direct,python=python)
        if previous is None and not direct:
            pending.rmdir()
    except BaseException:
        # Clean up only the files we just staged. Preserve a recovery copy
        # and stop if rollback was interrupted or unexpected data appeared.
        if (not os.path.lexists(backup) and not os.path.lexists(pending/"previous.app")
                and pending.is_dir() and not pending.is_symlink()):
            replacement = pending / "Project Monitor.app"
            if os.path.lexists(replacement):
                setup.mac_launcher(target, python, pending, verify_only=True)
                setup.remove_mac_app(replacement)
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
        for name, names in {"": {"Contents"}, **setup.MAC_NAMES}.items():
            folder = app/name
            if name != "Contents/Resources" or os.path.lexists(folder):     # the first releases had no icon
                check(folder.is_dir() and folder.resolve() == folder and
                      {p.name for p in folder.iterdir()} <= names)
        for path in (app/"Contents").rglob("*"):
            if not path.is_dir():
                digest(path)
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
            setup.remove_mac_app(app)
        else:
            app.unlink()
            setup.pending_entry(app).unlink(missing_ok=True)
    manifest(root)
    for f in (*FILES, RECEIPT):
        (root/f).unlink()
    (root/"labpilot").rmdir()
    root.rmdir()
