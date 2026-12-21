"""Find and open the approved local dashboard in stable Google Chrome."""
import os
from pathlib import Path
import re
import subprocess


class ChromeLaunchError(RuntimeError):
    pass


_LINUX_STABLE_PATH = Path("/opt/google/chrome/google-chrome")
_DASHBOARD_URL = re.compile(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})/#[A-Za-z0-9_-]{43}")


def _windows_known_dirs():
    """Use native known folders rather than potentially overridden environment variables."""
    try:
        from win32com.shell import shell, shellcon
    except ImportError:
        return
    for name in ("CSIDL_PROGRAM_FILES", "CSIDL_PROGRAM_FILESX86", "CSIDL_LOCAL_APPDATA"):
        flag = getattr(shellcon, name, None)
        if flag is None:
            continue
        try:
            value = shell.SHGetFolderPath(0, flag, 0, 0)
        except Exception:
            # The x86 location may not exist on a particular Windows version.
            continue
        if isinstance(value, str) and value:
            path = Path(value)
            if path.is_absolute() and not path.drive.startswith("\\\\") and not value.startswith(("\\\\", "//")):
                yield path


def _candidate_paths(system):
    if system == "mac":
        bundle = "Google Chrome.app/Contents/MacOS/Google Chrome"
        return (Path("/Applications") / bundle, Path.home() / "Applications" / bundle)
    if system == "windows":
        return tuple(base / "Google/Chrome/Application/chrome.exe" for base in _windows_known_dirs())
    if system == "ubuntu":
        return (_LINUX_STABLE_PATH, Path("/usr/bin/google-chrome-stable"), Path("/usr/bin/google-chrome"))
    raise ChromeLaunchError("Unsupported desktop platform for Google Chrome.")


def chrome_executable(system: str) -> Path:
    """Return an executable at a standard stable Chrome installation path."""
    for candidate in _candidate_paths(system):
        try:
            if not candidate.is_absolute():
                continue
            executable = candidate.resolve(strict=True)
            # Google's Ubuntu package may install aliases to its official
            # binary. Do not follow redirects to other installation locations.
            if executable != candidate and not (system == "ubuntu" and executable == _LINUX_STABLE_PATH):
                continue
            if executable.is_file() and os.access(executable, os.X_OK):
                return executable
        except (OSError, RuntimeError):
            continue
    raise ChromeLaunchError("Google Chrome stable is unavailable in its standard installation locations. "
                            "Use an approved Google Chrome installation before opening Project Monitor.")


def open_chrome(url: str, system: str):
    """Open a newly generated loopback dashboard URL, using the existing Chrome profile."""
    match = _DASHBOARD_URL.fullmatch(url) if isinstance(url, str) else None
    if not match or int(match[1]) > 65535:
        raise ChromeLaunchError("Invalid local Project Monitor dashboard address.")
    executable = chrome_executable(system)
    # A cold Chrome process may keep its working directory open. Keep it
    # outside the dashboard runtime so removal remains possible on Windows.
    options = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   shell=False, close_fds=True, cwd=str(executable.parent))
    if system == "windows":
        options["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        options["start_new_session"] = True
    try:
        process = subprocess.Popen([str(executable), "--new-window", url], **options)
        status = process.poll()
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ChromeLaunchError("Could not open Google Chrome. Check the approved Chrome installation and retry.") from None
    if status not in (None, 0):
        raise ChromeLaunchError("Google Chrome could not start. Check the approved Chrome installation and retry.")
