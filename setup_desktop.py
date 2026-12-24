"""Install a user launcher for the Project Monitor source checkout."""
from __future__ import annotations

import argparse
from contextlib import suppress
import importlib
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo


TITLE = "Project Monitor"
REQUIRED_FILES = ("dashboard.py", "window.py", "window_dialogs.py", "window_research.py", "window_style.py", "live_feed.py",
                  "figures.py", "figure_days.py", "research_day.py", "exchange.py", "folder_mode.py",
                  "daily_line.py", "agy_hooks.py", "gui_actions.py", "install_capture.py", "desktop_support.py")
LOST_CLICKS = "Clicks may get lost with this Python. Install the current Python from python.org."


class SetupError(ValueError):
    pass


def native_platform():
    if sys.platform == "darwin":
        return "mac"
    if sys.platform == "win32" and os.name == "nt":
        return "windows"
    if sys.platform.startswith("linux"):
        if platform.freedesktop_os_release().get("ID") == "ubuntu":
            return "ubuntu"
    raise SetupError("Use macOS, native Windows, or Ubuntu desktop.")


def console_python(executable, system):
    python = Path(executable)
    if system == "windows" and python.name.lower() == "pythonw.exe":
        python = python.with_name("python.exe")
    if system == "windows" and python.name.lower() != "python.exe":
        raise SetupError("Use the native Windows python.exe directly.")
    if not python.is_absolute() or not python.is_file():
        raise SetupError("Run setup with an installed, stable Python executable.")
    # Preserve the virtual-environment path even if its executable is a symlink.
    return python


def validate_checkout(root):
    if not (root / ".git").exists() or not all((root / f).is_file() for f in REQUIRED_FILES):
        raise SetupError("Run this script from the complete, approved source Git checkout.")
    if root in (Path.home(), root.parent):
        raise SetupError("Keep the source checkout in its own dedicated directory.")


def import_modules(*modules):
    for module in modules:
        importlib.import_module(module)


def check_windows_keyring():
    from keyring.backends.Windows import WinVaultKeyring


def check_mac_keyring():
    from keyring.backends.macOS import Keyring


def check_git(root):
    from labpilot.localgit import git_executable, no_console
    git = git_executable()
    if not git or not Path(git).is_absolute():
        raise SetupError("Git is missing. Install the approved desktop Git package first.")
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_OPTIONAL_LOCKS="0", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0")
    probe = subprocess.run([git, "--version"], executable=git, cwd=root, env=env, check=True,
                           capture_output=True, timeout=15, **no_console())
    version = re.search(rb"git version (\d+)\.(\d+)", probe.stdout)
    if not version or tuple(map(int, version.groups())) < (2, 28):
        raise SetupError("Use Git 2.28 or newer.")


def check_tk():
    import tkinter
    from tkinter import filedialog
    tkinter.Tcl().eval("info patchlevel")


def window_report(system):
    """On macOS, name the Python of the window. An old Tk is reported and never blocks an installation."""
    if system != "mac":
        return []
    # The service makes this choice at every start. Asked in its own process, so that Setup
    # does not load the service into itself.
    code = ("import json, sys; sys.path.insert(0, sys.argv[1]); import dashboard; "
            "print(json.dumps(dashboard.window_python()))")
    try:
        result = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(Path(__file__).resolve().parent)],
                                capture_output=True, check=True, timeout=30, stdin=subprocess.DEVNULL)
        python, old = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return ["Window: the installed Pythons could not be checked."]
    return [f"Window: {python}"] + ([LOST_CLICKS] if old else [])


def check_secret_service():
    import gi
    gi.require_version("Secret", "1")
    from gi.repository import Secret


def check_systemd():
    subprocess.run(["/usr/bin/systemctl", "--user", "--no-pager", "is-active", "timers.target"],
                   check=True, capture_output=True, timeout=10)


def check_launchctl():
    if not Path("/bin/launchctl").is_file():
        raise SetupError("launchctl is missing.")


def check_windows_owner():
    """An elevated token may make Administrators the owner of new files."""
    import win32api, win32security as w
    token=w.OpenProcessToken(win32api.GetCurrentProcess(),8)
    uid=w.GetTokenInformation(token,w.TokenUser)[0]
    if w.GetTokenInformation(token,w.TokenOwner)!=uid:
        raise SetupError("Windows would assign files to a different owner.")


def check_windows_launcher(python):
    if not python.with_name("pythonw.exe").is_file():
        raise SetupError("pythonw.exe is missing beside the selected interpreter.")


def prerequisites(root, python, system):
    """Return lists of local blockers and optional delivery blockers."""
    local = []
    delivery = []
    minimum = (3, 13) if system == "windows" else (3, 11)
    if sys.version_info < minimum:
        local.append(f"Use native Python {minimum[0]}.{minimum[1]} or newer.")
    import desktop_support
    checks = [
        (local, check_tk, "Tk unavailable. Use approved Python with Tk (Ubuntu package python3-tk)."),
        (local, lambda: ZoneInfo("America/Indiana/Indianapolis"),
         "Time zone data unavailable. Use approved Python with time zone data (Windows dependency tzdata)."),
        (local, lambda: check_git(root), "Approved Git 2.28 or newer is required."),
    ]
    if system == "windows":
        checks.extend([
            (local, lambda: import_modules("win32api", "win32security", "pythoncom",
                                           "win32com.client", "win32com.shell.shell"),
             "pywin32 unavailable. Ask for approval to prepare the project's desktop Python dependencies."),
            (local, lambda: desktop_support.hook_command([str(python),str(Path.home()/".project-monitor-gui"/"runtime"/"conversation_hooks.py")],True),
             "Windows recording needs a supported Python and home path without shell metacharacters."),
            (local, lambda: check_windows_launcher(python),
             "pythonw.exe is missing. Use the native complete Windows Python installation."),
            (delivery, check_windows_keyring,
             "Windows keyring backend unavailable. Pairing needs the approved keyring dependency."),
        ])
    elif system == "mac":
        checks.extend([
            (delivery, check_mac_keyring,
             "macOS keyring backend unavailable. Pairing needs the approved keyring dependency."),
            (delivery, check_launchctl, "launchctl unavailable. Automatic delivery needs native user services."),
        ])
    else:
        checks.extend([
            (delivery, check_secret_service,
             "Secret Service Python bindings unavailable. Ask for approved Ubuntu packages python3-gi and gir1.2-secret-1; delivery also needs an unlocked login keyring."),
            (local, check_ubuntu_paths,
             "Use the default Ubuntu configuration folder and an applications path without symlinks."),
            (local, check_systemd,
             "The systemd user timer service is unavailable. Automatic delivery needs an active desktop user session."),
        ])
    for problems, probe, message in checks:
        try:
            probe()
        except (Exception, SystemExit):
            problems.append(message)
    if system=="windows" and not local:
        try:
            check_windows_owner()
        except SetupError:
            local.append("PM-OWNER: Use a normal Windows login, without Run as administrator. Keep existing files and security settings.")
        except Exception:
            local.append("PM-ACCESS: Could not verify the Windows login. Check the approved Python environment.")
    return local, delivery


def dashboard_command(root, python):
    return [str(python), "-I", "-B", str(root / "dashboard.py")]


def confirm_ready(instance, probe):
    """Only the current, newly launched installed session can acknowledge Setup."""
    import lifecycle_install as app
    if not re.fullmatch(r"[a-f0-9]{48}", probe):
        return
    root = app.location()
    lock = root.parent / ".upgrading"
    if not lock.exists() or root != Path(__file__).resolve().parent:
        return
    app.private_directory(lock, "setup folder")
    if app.manifest(root)["instance"] == instance:
        write_exclusive(lock / probe, instance.encode("ascii"))


def spawn_dashboard(root, python, system, *, probe=None):
    options = dict(cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, close_fds=True)
    if system == "windows":
        # The venv launcher waits for Python. Keep its cwd out of the runtime.
        options["cwd"] = Path.home()
        options["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    if probe:
        options["env"] = dict(os.environ, PROJECT_MONITOR_SETUP_PROBE=probe)
    subprocess.Popen(dashboard_command(root, python), **options)


def existing_path(path):
    return os.path.lexists(path)


def ordinary_path(path, *, directory=False):
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
        return False
    return (stat.S_ISDIR(info.st_mode) if directory else
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1)


def write_exclusive(path, data, mode=0o600):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "wb") as stream:
        created = os.fstat(stream.fileno())
        try:
            stream.write(data)
            stream.flush()
        except OSError:
            stream.close()
            if existing_path(path) and os.path.samestat(created, path.lstat()):
                path.unlink()
            raise


def ensure_file(path, data, mode=0o600):
    if existing_path(path):
        if not ordinary_path(path) or path.read_bytes() != data:
            raise SetupError(f"Existing launcher conflicts: {path}. Keep it or move it manually.")
        return
    write_exclusive(path, data, mode)


def picture(name):
    """An icon file. It lies beside this program, in the checkout as well as in the installed app."""
    return Path(__file__).resolve().with_name(name)


def mac_files(root, python, *, icon=True):
    """What the Mac app consists of, in the order of writing. The first releases had no icon."""
    info = {
        "CFBundleIdentifier": "org.projectmonitor.desktop",
        "CFBundleName": TITLE,
        "CFBundleDisplayName": TITLE,
        "CFBundlePackageType": "APPL",
        "CFBundleExecutable": "launcher",
        "CFBundleVersion": "1",
        "LSUIElement": True,
    }
    files = {}
    if icon:
        info["CFBundleIconFile"] = "icon"
        files["Contents/Resources/icon.icns"] = (picture("icon.icns").read_bytes(), 0o600)
    files["Contents/Info.plist"] = (plistlib.dumps(info), 0o600)
    files["Contents/MacOS/launcher"] = (
        ("#!/bin/sh\ncd " + shlex.quote(str(root)) + " || exit 1\nexec " +
         shlex.join(dashboard_command(root, python)) + "\n").encode(), 0o700)
    return files


def same_app(app, files):
    directories = (app, app / "Contents", *{(app / name).parent for name in files})
    return (all(existing_path(d) and ordinary_path(d, directory=True) for d in directories)
            and all(existing_path(app / name) and ordinary_path(app / name)
                    and (app / name).read_bytes() == content
                    and ((app / name).stat().st_mode & stat.S_IXUSR if mode & stat.S_IXUSR else True)
                    for name, (content, mode) in files.items()))


# Beside the icon, the folder holds the new Info.plist for a moment. An interrupted change can leave both.
MAC_NAMES = {"Contents": {"Info.plist", "MacOS", "Resources"}, "Contents/MacOS": {"launcher"},
             "Contents/Resources": {"icon.icns", "Info.plist"}}


def cut_off(resources, files):
    """Whether an app without an icon has at most the beginnings of our own files there. All else belongs to the person."""
    ours = {Path(name).name: content for name, (content, _) in files.items()}
    return not existing_path(resources) or ordinary_path(resources, directory=True) and all(
        path.name in ours and ordinary_path(path) and ours[path.name].startswith(path.read_bytes())
        for path in resources.iterdir())


def add_mac_icon(app, files):
    """The app of an earlier release gets its icon. It stays that valid app until the last step."""
    resources = app / "Contents/Resources"
    if not existing_path(resources):
        resources.mkdir(mode=0o700)
    for name in ("Contents/Resources/icon.icns", "Contents/Info.plist"):
        pending = resources / Path(name).name
        pending.unlink(missing_ok=True)     # what an interrupted change left
        write_exclusive(pending, *files[name])
    os.replace(resources / "Info.plist", app / "Contents/Info.plist")
    os.utime(app)       # Finder and the Dock look at the icon again when the date of the app changes.


def remove_mac_app(app):
    """Only what Setup puts into it. Anything else stops the removal."""
    for folder, names in reversed(MAC_NAMES.items()):
        if existing_path(app / folder):
            for name in names - {"MacOS", "Resources"}:
                (app / folder / name).unlink(missing_ok=True)
            (app / folder).rmdir()
    app.rmdir()


def mac_launcher(root, python, desktop, *, verify_only=False):
    app = desktop / (TITLE + ".app")
    files = mac_files(root, python)
    if existing_path(app):
        if not same_app(app, files):
            if not (same_app(app, mac_files(root, python, icon=False)) and cut_off(app / "Contents/Resources", files)):
                raise SetupError(f"Existing application conflicts: {app}. Keep it or move it manually.")
            if not verify_only:
                with suppress(OSError):     # the app also works without an icon
                    add_mac_icon(app, files)
        return app
    if verify_only:
        raise SetupError("The Mac shortcut disappeared during verification.")
    app.mkdir(mode=0o700)
    created_dirs = [app]
    created_files = []
    try:
        for relative in ("Contents", "Contents/Resources", "Contents/MacOS"):
            directory = app / relative
            directory.mkdir(mode=0o700)
            created_dirs.append(directory)
        for relative, (content, mode) in files.items():
            path = app / relative
            write_exclusive(path, content, mode)
            created_files.append(path)
    except Exception:
        for path in reversed(created_files):
            path.unlink()
        for directory in reversed(created_dirs):
            directory.rmdir()
        raise
    return app


def desktop_value(value):
    if any(ord(character) < 32 or ord(character) == 127 for character in value):
        raise SetupError("Choose a source and Python path without control characters.")
    return value.replace("\\", "\\\\")


def desktop_exec(args):
    quoted = []
    for argument in args:
        argument = argument.replace("%", "%%")
        argument = argument.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
        quoted.append('"' + argument + '"')
    return desktop_value(" ".join(quoted))


def check_ubuntu_paths():
    import project_timer
    project_timer.unit_folder()
    configured = Path(os.environ.get("XDG_DATA_HOME", ""))
    base = configured if configured.is_absolute() else Path.home()/".local/share"
    if (base/"applications").resolve() != base/"applications":
        raise SetupError("The Ubuntu applications path is redirected.")


def pending_entry(path):
    """Where the new Ubuntu entry is for a moment. An interrupted change can leave it."""
    return path.with_name("." + path.name + "-new")


def ubuntu_launcher(root, python, applications, *, verify_only=False):
    if applications.resolve() != applications:
        raise SetupError("The Ubuntu applications path is redirected.")
    path = applications / "org.projectmonitor.desktop"
    earlier = (
        "[Desktop Entry]\nType=Application\nName=Project Monitor\n"
        "Comment=Open the local Project Monitor dashboard\n"
        "Exec=" + desktop_exec(dashboard_command(root, python)) + "\n"
        "Path=" + desktop_value(str(root)) + "\n"
        "Terminal=false\nCategories=Utility;\n"
    ).encode()      # the first releases had no icon
    # The window has the same class name, so the dock shows it under this entry.
    content = earlier + ("Icon=" + desktop_value(str(root / "icon.png")) + "\nStartupWMClass=project-monitor\n").encode()
    if verify_only:
        if not ordinary_path(path) or path.read_bytes() not in (content, earlier):
            raise SetupError("The Ubuntu launcher changed during verification.")
        return path
    applications.mkdir(mode=0o700, parents=True, exist_ok=True)
    if existing_path(path) and ordinary_path(path) and path.read_bytes() == earlier:
        with suppress(OSError):     # it also works without an icon
            pending = pending_entry(path)
            pending.unlink(missing_ok=True)
            write_exclusive(pending, content)
            os.replace(pending, path)
        return path
    ensure_file(path, content)
    return path


def windows_desktop():
    from win32com.shell import shell, shellcon
    return Path(shell.SHGetFolderPath(0, shellcon.CSIDL_DESKTOPDIRECTORY, 0, 0))


def windows_launcher(root, python, desktop, *, verify_only=False):
    import win32com.client
    path = desktop / (TITLE + ".lnk")
    target = str(python.with_name("pythonw.exe"))
    args = subprocess.list2cmdline(["-I", "-B", str(root / "setup_desktop.py"), "--open-dashboard"])
    expected = (target, args, str(root), "Open the local Project Monitor dashboard")
    shell = win32com.client.Dispatch("WScript.Shell")

    def properties(shortcut):
        return (shortcut.TargetPath, shortcut.Arguments, shortcut.WorkingDirectory, shortcut.Description)

    def same(actual):
        return (os.path.normcase(actual[0]) == os.path.normcase(expected[0]) and
                actual[1] == expected[1] and
                os.path.normcase(actual[2]) == os.path.normcase(expected[2]) and
                actual[3] == expected[3])

    def place(move):
        with tempfile.TemporaryDirectory(prefix=".project-monitor-", dir=desktop) as temporary:
            pending = Path(temporary) / path.name
            if existing_path(path):
                shutil.copyfile(path, pending)      # keeps, for example, a key that the person gave to it
            shortcut = shell.CreateShortcut(str(pending))
            shortcut.TargetPath, shortcut.Arguments, shortcut.WorkingDirectory, shortcut.Description = expected
            shortcut.IconLocation = str(root / "icon.ico") + ",0"
            shortcut.Save()
            if not same(properties(shell.CreateShortcut(str(pending)))):
                raise SetupError("Windows did not preserve the requested shortcut properties.")
            move(pending, path)

    if existing_path(path):
        existing = ordinary_path(path) and shell.CreateShortcut(str(path))
        if not existing or not same(properties(existing)):
            raise SetupError(f"Existing shortcut conflicts: {path}. Keep it or move it manually.")
        # The first releases set no icon. One that the person chose stays.
        if not verify_only and existing.IconLocation in ("", ",0"):
            with suppress(Exception):   # it also works without an icon. A COM error is no OSError.
                place(os.replace)
        return path
    if verify_only:
        raise SetupError("The Windows shortcut disappeared during verification.")
    place(os.rename)        # Windows rename fails if the destination already exists.
    return path


def install_launcher(root, python, system, home, *, verify_only=False):
    if system == "mac":
        return mac_launcher(root, python, home / "Desktop", verify_only=verify_only)
    if system == "windows":
        return windows_launcher(root, python, windows_desktop(), verify_only=verify_only)
    configured = Path(os.environ.get("XDG_DATA_HOME", ""))
    data = configured if configured.is_absolute() else home / ".local/share"
    return ubuntu_launcher(root, python, data / "applications", verify_only=verify_only)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", action="store_true", help="Read-only prerequisite report; do not create a launcher.")
    group.add_argument("--open-dashboard", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--new-private-env", action="store_true", help="Register a newly created dedicated Mac environment for cleanup.")
    args = parser.parse_args(argv)
    try:
        if not sys.flags.isolated or not sys.flags.dont_write_bytecode:
            raise SetupError("Run the approved Python with -I -B before the absolute setup script path.")
        system = native_platform()
        python = console_python(sys.executable, system)
        root = Path(__file__).resolve().parent
        sys.path.insert(0, str(root))
        import lifecycle_install
        if args.open_dashboard:
            if root != lifecycle_install.location():
                raise SetupError("Run the installer from the verified checkout first.")
            lifecycle_install.manifest(root)
            spawn_dashboard(root, python, system)
            return 0
        validate_checkout(root)
        local, delivery = prerequisites(root, python, system)
        print(f"Python: {python}\nSource: {root}\nPlatform: {system}")
        for message in local:
            print("Required:", message)
        for message in delivery:
            print("Delivery:", message)
        for message in window_report(system):
            print(message)
        if local or args.check and delivery:
            return 1
        if args.check:
            status,_,_=lifecycle_install.inspect_install(root,python)
            print("Installation:",status)
            print("CHECK ONLY. No installation, upgrade or cleanup ran. Run setup_release.py from the verified source.")
            print("Credential access and pairing will be checked when you explicitly connect.")
            return 0
        if delivery and ((lifecycle_install.location()/"installed.json").is_file()
                         or existing_path(lifecycle_install.launcher_path(system))):
            raise SetupError("Resolve the reported prerequisites before updating an installed client.")
        import cleanup_assets
        source = root
        root = lifecycle_install.install(root, python)
        launcher = install_launcher(root, python, system, Path.home())
        cleanup_assets.record(source, python)
        if args.new_private_env:
            cleanup_assets.record_env()
        print(f"Launcher ready: {launcher}")
        if delivery:
            print("Opening Project Monitor. Resolve delivery prerequisites in this same Python before connecting.")
        spawn_dashboard(root, python, system)
        return 0
    except (SetupError, OSError, ValueError, subprocess.SubprocessError) as error:
        message = f"Project Monitor setup: {error}"
        if args.open_dashboard:
            from tkinter import messagebox
            messagebox.showerror(TITLE, message)
        else:
            print(message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
