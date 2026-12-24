"""The newest figure of the day in one research folder. Reads file names and times, and Git. Never a figure."""
from datetime import datetime
import os
from pathlib import Path
import stat
import subprocess
from zoneinfo import ZoneInfo

import desktop_support as desktop
from labpilot.localgit import no_console

ZONE = ZoneInfo("America/Indiana/Indianapolis")
KINDS = (".png", ".jpg", ".jpeg", ".svg", ".gif", ".mp4")
SKIPPED = {"selected_figures", "node_modules", "__pycache__", "venv", "env", "site-packages"}
PREVIEWS = {"previews", "preview"}
# Below previews: the pages of a document, and the copies that were made to build it.
WORKING = {"render", "renders", "build", "clean", "tmp", "temp", "dist", "output", "check-source", "backup"}
DATALESS = 0x40000000   # macOS: the file is in iCloud only. Reading it would download it.
# Windows: a symlink and a junction. OneDrive marks its files with other tags, also those that are here.
LINK_TAGS = (0xA000000C, 0xA0000003)
NOT_HERE = 0x1000 | 0x40000 | 0x400000      # offline, or reading it would download it


def day_of(at):
    return datetime.fromtimestamp(at, ZONE).date().isoformat()


def midnight(day):
    return datetime.fromisoformat(day).replace(tzinfo=ZONE).timestamp()


def present(info):
    """An ordinary file or directory on this computer, not a link and not waiting in iCloud or OneDrive."""
    return not (stat.S_ISLNK(info.st_mode) or getattr(info, "st_flags", 0) & DATALESS
                or getattr(info, "st_reparse_tag", 0) in LINK_TAGS
                or not stat.S_ISDIR(info.st_mode) and getattr(info, "st_file_attributes", 0) & NOT_HERE)


def wanted(folder, name):
    """Whether figures are looked for in this subfolder. folder is the relative path of its parent."""
    if folder == ".research":
        return name in ("runs", "previews")
    if name in WORKING and not PREVIEWS.isdisjoint(folder.split("/")):
        return False
    return name == ".research" or not (name.startswith(".") or name in SKIPPED)


def figure_name(folder, name, any_pdf):
    kind = os.path.splitext(name)[1].lower()
    return folder != ".research" and not name.startswith(".") and (kind in KINDS or kind == ".pdf" and any_pdf)


def is_figure(relative, any_pdf=False):
    """The same rules for a path that only Git knows. A PDF counts in a folder fig…, elsewhere its pages decide."""
    *folders, name = relative.split("/")
    folder, under_fig = "", False
    for part in folders:
        if not wanted(folder, part):
            return False
        folder = folder + "/" + part if folder else part
        under_fig = under_fig or part.lower().startswith("fig")
    return figure_name(folder, name, under_fig or any_pdf)


def files(root, every=False):
    """(relative path, stat) of every figure file on this computer. With every also of each PDF, and of the files
    that are only in the cloud."""
    stack = [("", False)]
    while stack:
        folder, under_fig = stack.pop()
        try:
            entries = list(os.scandir(root / folder))
        except OSError:
            continue
        for entry in entries:
            name = entry.name
            try:
                info = entry.stat(follow_symlinks=False)
                if not (present(info) or every and stat.S_ISREG(info.st_mode)):
                    continue
                relative = folder + "/" + name if folder else name
                if stat.S_ISDIR(info.st_mode):
                    if wanted(folder, name) and not os.path.isfile(os.path.join(entry.path, "pyvenv.cfg")):
                        stack.append((relative, under_fig or name.lower().startswith("fig")))
                    continue
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and figure_name(folder, name, under_fig or every):
                yield relative, info


def written(root, day):
    """(time, relative path) of every figure file that was written on this day."""
    start = midnight(day)
    for relative, info in files(root):
        if info.st_mtime >= start and day_of(info.st_mtime) == day:
            yield info.st_mtime, relative


def git(root, *args):
    command, env = desktop.git_command()
    result = subprocess.run([*command, "--literal-pathspecs", *args], executable=command[0], cwd=root, env=env,
                            capture_output=True, timeout=10, **no_console())
    if result.returncode:
        raise ValueError("Git did not answer")
    return result.stdout.decode("utf-8", "surrogateescape").split("\0")


def filters_off(root):
    """Options that keep git status from starting a filter, such as Git LFS, which also stores a copy."""
    try:
        keys = git(root, "config", "--name-only", "-z", "--get-regexp", r"^filter\.")
    except ValueError:
        keys = []                           # no filter is set
    names = {key[len("filter."):key.rfind(".")] for key in keys if key} | {"lfs"}
    return [word for name in sorted(names) for part in ("clean=", "process=", "required=false")
            for word in ("-c", f"filter.{name}.{part}")]


def old_in_git(root, names, day):
    """Of these files, the ones that Git holds unchanged from an earlier day.

    A pull, a branch switch or a script that writes the same bytes gives such a file a new time.
    """
    tracked, changed, off = set(), set(), filters_off(root)
    for first in range(0, len(names), 200):
        part = names[first:first + 200]
        tracked.update(filter(None, git(root, "ls-files", "-z", "--", *part)))
        changed.update(entry[3:] for entry in git(root, *off, "status", "--porcelain", "-z", "--no-renames",
                                                   "--untracked-files=no", "--", *part) if entry)
    unchanged = tracked - changed
    if not unchanged:
        return set()
    # Files of commits from this day. The author date stays when a commit is rebased or pulled.
    since = datetime.fromtimestamp(midnight(day), ZONE).isoformat()
    fresh, today = set(), False
    try:
        log = git(root, "log", "--since=" + since, "--name-only", "--no-renames", "--relative", "-z",
                  "--format=%x01%aI")
    except ValueError:
        log = []    # a repository without a commit
    for token in log:
        for line in token.split("\n"):
            if line.startswith("\x01"):
                today = day_of(datetime.fromisoformat(line[1:].replace("Z", "+00:00")).timestamp()) >= day
            elif line and today:
                fresh.add(line)
    return unchanged - fresh


def newest(root, day):
    """{"name", "path", "at"} of the newest figure that was made on this day, or None."""
    root = Path(root)
    found = sorted(written(root, day), reverse=True)
    if found and os.path.lexists(root / ".git"):
        try:
            old = old_in_git(root, [name for _, name in found], day)
        except (OSError, ValueError, subprocess.SubprocessError):
            return None     # Without Git an old figure could pass as new.
        found = [item for item in found if item[1] not in old]
    if not found:
        return None
    at, name = found[0]
    path = root / name
    return {"name": path.name, "path": str(path), "at": at}
