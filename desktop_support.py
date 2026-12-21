"""Native paths and credential stores. Never fall back to plain files."""
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys


def check_owner(path, *, private=False):
    info = path.lstat()
    if os.name == "posix":
        return info.st_uid == os.getuid() and not info.st_mode & (0o077 if private else 0o002)
    if os.name != "nt" or sys.version_info < (3, 13):
        return False
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    # The Python 3.13 mkdir(0700) ACL grants the login and administrators.
    # Validate the actual ACL rather than relying on Windows stat mode bits.
    try:
        import win32api, win32security as w
        sd = w.GetFileSecurity(str(path), w.OWNER_SECURITY_INFORMATION | w.DACL_SECURITY_INFORMATION)
        token = w.OpenProcessToken(win32api.GetCurrentProcess(), 8)
        uid = w.GetTokenInformation(token, w.TokenUser)[0]
        acl = sd.GetSecurityDescriptorDacl()
        if sd.GetSecurityDescriptorOwner() != uid or acl is None:
            return False
        # CPython 3.13+ mkdir(0700) grants OWNER RIGHTS (OW), distinct
        # from CREATOR OWNER (CO). The actual owner must still be this login.
        allowed = {w.ConvertSidToStringSid(uid), "S-1-5-18", "S-1-5-32-544", "S-1-3-0", "S-1-3-4"}
        for i in range(acl.GetAceCount()):
            (kind, flags), mask, sid = acl.GetAce(i)
            if kind == w.ACCESS_DENIED_ACE_TYPE:
                continue
            if kind != w.ACCESS_ALLOWED_ACE_TYPE:
                return False
            if w.ConvertSidToStringSid(sid) not in allowed and (private or mask & 0x500D0156):
                return False
        return True
    except Exception:
        return False


def git_command():
    # Keep the calling process's Git settings, hooks and transports out of probes.
    git = shutil.which("git", path=os.defpath) if os.name != "nt" else None
    git = git or shutil.which("git")
    if not git or not Path(git).is_absolute():
        raise ValueError("Install Git and reopen the terminal.")
    env = {"PATH": str(Path(git).parent) + os.pathsep + os.defpath, "HOME": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_OPTIONAL_LOCKS": "0",
           "GIT_ALLOW_PROTOCOL": "", "GIT_TERMINAL_PROMPT": "0"}
    if os.name == "nt":
        env["SystemRoot"] = os.environ["SystemRoot"]
    elif sys.platform == "darwin" and os.environ.get("TMPDIR"):
        env["TMPDIR"] = os.environ["TMPDIR"]
    return [git, "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull], env


def same_root(raw, root):
    text = os.fsdecode(raw.rstrip(b"\r\n"))
    return os.path.normcase(text) == os.path.normcase(str(root))


def hook_command(argv, windows):
    if not windows:
        return shlex.join(argv)
    # cmd.exe expands %VAR% even inside quotes. Avoid both expansion and
    # metacharacters, preserve spaces, and use forward slashes for Git Bash.
    if any(not re.fullmatch(r"[\w .:/\\@+\-]+", item) for item in argv):
        raise ValueError("Choose simple Windows paths for Python and the shared helper.")
    return subprocess.list2cmdline([item.replace("\\", "/") for item in argv])


def vault():
    """Use a named native backend only, with no plugin selection or plaintext fallback."""
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
        return Keyring()
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring
        return WinVaultKeyring()
    raise RuntimeError("Expected macOS or Windows.")


def native_token(origin, account, fingerprint, save=None):
    store = vault()
    name = "Project Monitor " + origin + " " + fingerprint
    if save is not None:
        store.set_password(name, account, save)
    return store.get_password(name, account)
