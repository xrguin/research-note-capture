"""Single-writer, local-only Git storage for the pilot and offline workspaces."""

import hashlib
import os
import re
import shutil
import subprocess
from datetime import date, datetime
from pathlib import Path


def no_console():
    """Only for noninteractive child processes. Keep the caller's pipes and audit path."""
    # A windowless Windows parent does not prevent console programs such as
    # Git from allocating a new console. Redirection alone is insufficient.
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


def git_executable():
    """Resolve an absolute Git binary without a Windows working-directory search."""
    if os.name == "nt":
        for directory in os.environ.get("PATH", "").split(os.pathsep):
            base = Path(directory.strip('"'))
            if not base.is_absolute() or base.drive.startswith("\\"):
                continue
            candidate = base / "git.exe"
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
        return None
    return shutil.which("git", path=os.defpath) or shutil.which("git")


def offline_only(event, args):
    """Block accidental network, shell and non-Git process calls in both offline CLIs."""
    if event.startswith("socket.") or event in ("os.system", "os.exec", "os.posix_spawn"):
        raise RuntimeError("Network and shell operations are disabled.")
    # Windows reports the explicit executable to the audit event. Do not
    # infer one by parsing a platform-specific command line.
    if event == "subprocess.Popen" and (not args or not isinstance(args[0], str)
            or not Path(args[0]).is_absolute() or Path(args[0]).name.lower() not in ("git", "git.exe")):
        raise RuntimeError("Only isolated local Git operations are allowed.")


def _check_path(name: str) -> None:
    if not isinstance(name, str) or not name.endswith(".md") or not all(
        re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", part) for part in name.split("/")
    ):
        raise ValueError("Expected a relative Markdown path with simple names")


class LocalRepo:
    def __init__(self, path: Path, *, reopen=False):
        self.path = Path(path).absolute()
        if ".." in self.path.parts or self.path.resolve() != self.path:
            raise ValueError("Expected a run folder without symlinks or traversal")
        self.git = git_executable()
        if not self.git:
            raise RuntimeError("The offline test needs an existing Git installation.")
        self._head = None
        marker = self.path / "labpilot-store"
        identity = f"labpilot-v1\n{self.path}\n".encode("utf-8")
        if reopen:
            self._reopen(marker, identity)
        else:
            self.path.mkdir(mode=0o700, exist_ok=False)
            self._git("init", "--bare", "--initial-branch=main", "--template=", ".")
            marker.write_bytes(identity + self._config_hash())

    def _config_hash(self):
        return hashlib.sha256((self.path / "config").read_bytes()).digest()

    def _reopen(self, marker, identity):
        # Refuse ordinary clones, moved stores and extra config (including remotes,
        # includes and external helpers) before invoking Git in an existing store.
        for name in ("config", "HEAD", marker.name, "refs", "refs/heads", "refs/heads/main",
                     "objects", "objects/info", "objects/pack", "index"):
            path = self.path / name
            if path.is_symlink() or (path.is_file() and path.stat().st_nlink != 1):
                raise ValueError("Unexpected link in local Git store")
        if (marker.read_bytes() != identity + self._config_hash()
                or (self.path / "HEAD").read_bytes() != b"ref: refs/heads/main\n"
                or any((self.path / "objects/info").iterdir())):
            raise ValueError("Expected an unchanged local Lab Pilot store")
        refs = self._git("for-each-ref", "--format=%(objectname) %(refname)").strip()
        if refs or (self.path / "refs/heads/main").exists():
            match = re.fullmatch(r"([0-9a-f]{40}) refs/heads/main", refs)
            if not match:
                raise ValueError("Unexpected references in local Git store")
            self._head = match[1]
            self._git("cat-file", "-e", self._head + "^{commit}")

    def _git(self, *args, data=b"", stamp=None) -> str:
        # Start with an empty environment. No inherited Git config, credentials,
        # object stores, templates, network transports or user-supplied hooks.
        env = {
            "PATH": os.defpath, "GIT_DIR": ".", "HOME": str(self.path / "empty-home"),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_ATTR_NOSYSTEM": "1", "GIT_ALLOW_PROTOCOL": "", "GIT_TERMINAL_PROMPT": "0",
        }
        if os.name == "nt":
            env["SystemRoot"] = os.environ["SystemRoot"]
        for role in ("AUTHOR", "COMMITTER"):
            env[f"GIT_{role}_NAME"] = "Fictional Lab"
            env[f"GIT_{role}_EMAIL"] = "pilot@example.invalid"
            if stamp:
                env[f"GIT_{role}_DATE"] = stamp
        result = subprocess.run(
            [self.git, "-c", "core.hooksPath=" + os.devnull, *args], executable=self.git, cwd=self.path,
            env=env, input=data, capture_output=True, timeout=20, check=True, **no_console(),
        )
        return result.stdout.decode("utf-8")

    def entries(self) -> list[tuple[str, str]]:
        if self._head is None:
            return []
        # Each commit changes one path. The first occurrence is its latest revision.
        history = self._git("log", "--format=%H", "--name-only", "HEAD").split()
        latest = {}
        for commit, name in zip(history[::2], history[1::2]):
            latest.setdefault(name, commit)
        return sorted(latest.items())

    def read(self, relative_path: str, commit: str = "HEAD") -> str:
        _check_path(relative_path)
        if commit != "HEAD" and not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("Expected HEAD or a full commit ID")
        try:
            return self._git("cat-file", "blob", f"{commit}:{relative_path}")
        except subprocess.CalledProcessError as exc:
            raise FileNotFoundError(relative_path) from exc

    def previous_commit(self, relative_path: str, commit: str) -> str:
        """Return the preceding commit for this file, skipping changes to other dates."""
        _check_path(relative_path)
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("Expected a full commit ID")
        versions = self._git("log", "-2", "--format=%H", commit, "--", relative_path).split()
        if len(versions) < 2 or versions[0] != commit:
            raise FileNotFoundError(relative_path)
        return versions[1]

    def previous(self, relative_path: str, commit: str) -> str:
        return self.read(relative_path, self.previous_commit(relative_path, commit))

    def write(self, relative_path: str, text: str, timestamp: str, *, replace: bool = False) -> str:
        _check_path(relative_path)
        if replace:
            match = re.fullmatch(r"daily/(\d{4}-\d{2}-\d{2})\.md", relative_path)
            if not match:
                raise ValueError("Only dated daily digests may be replaced")
            date.fromisoformat(match[1])
        if timestamp.endswith("Z"):
            timestamp = timestamp[:-1] + "+00:00"
        when = datetime.fromisoformat(timestamp)
        if when.tzinfo is None:
            raise ValueError("Expected a timestamp with a time zone")

        files = dict(self.entries())
        if any(relative_path.startswith(p + "/") or p.startswith(relative_path + "/") for p in files):
            raise ValueError("A file cannot also be a directory")
        previous = files.get(relative_path)
        if previous:
            if self.read(relative_path, previous) == text:
                return previous
            if not replace:
                raise ValueError("A different version already exists at this path")

        # Always rebuild the index from the last published tree after a failed write.
        self._git("read-tree", self._head or "--empty")
        blob = self._git("hash-object", "-w", "--stdin", data=text.encode("utf-8")).strip()
        self._git("update-index", "--add", "--cacheinfo", "100644", blob, relative_path)
        tree = self._git("write-tree").strip()
        parent = ["-p", self._head] if self._head else []
        commit = self._git("commit-tree", tree, *parent, "-m", "Save lab record",
                           stamp=when.isoformat(timespec="seconds")).strip()
        self._git("update-ref", "HEAD", commit, self._head or "0" * 40)
        self._head = commit
        return commit
