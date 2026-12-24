"""Figures by day: what was seen, what Git knows, private copies, small pictures and saving a selection.

The content is dated, not the file. A content is its Git blob hash, and its day is the earliest of the time the
app saw it written and the author date of a commit that holds it. Originals are only read, Git only answers, and
nothing here writes into the research folder except `save`, below selected_figures.
"""
from contextlib import closing, suppress
import ctypes
import hashlib
import os
from pathlib import Path
import queue
import re
import shutil
import sqlite3
import stat
import struct
import subprocess
import sys
import threading
import time
import unicodedata
from datetime import datetime

import desktop_support as desktop
import figures
from labpilot.localgit import no_console

SELECTED = "selected_figures"
COPY_DAYS = 7
COPY_FILE = 50 * 1000 * 1000
COPY_PROJECT = 300 * 1000 * 1000
READ_SECONDS = .8               # new contents read in one check, the rest waits for the next one
PICTURE_WIDTH = 320
PLAIN_PIXELS, PLAIN_BYTES = 4_000_000, 4 * 1000 * 1000
PICTURES_KEPT = 1000
OPEN_LIMIT = 100 * 1000 * 1000  # versions that pictures may write out, where the system shows them itself
LOG_SECONDS = 90                # the five-minute check may take longer than a page to read the commits
POINTER = b"version https://git-lfs.github.com/spec/"
# Git also knows names that Windows cannot make. A backslash in one would lead out of the store.
BAD_NAME = re.compile(r'[\\:*?"<>|]') if sys.platform == "win32" else None
UMASK = None                    # the person's umask, where the service narrowed its own for the private store
SCHEMA = """
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, size INTEGER, mtime INTEGER, oid TEXT);
CREATE TABLE IF NOT EXISTS seen(oid TEXT, path TEXT, at REAL, uncommitted INTEGER, PRIMARY KEY(oid, path));
CREATE TABLE IF NOT EXISTS history(oid TEXT, path TEXT, at REAL, local INTEGER, PRIMARY KEY(oid, path));
CREATE TABLE IF NOT EXISTS saved(day TEXT, name TEXT, path TEXT, oid TEXT, PRIMARY KEY(day, name, oid, path));
CREATE TABLE IF NOT EXISTS left_out(day TEXT, path TEXT, PRIMARY KEY(day, path));
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS born(oid TEXT PRIMARY KEY, at REAL) WITHOUT ROWID;
"""
FAILURES = (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError)


def blob(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def same(data, oid):
    """Git stores a text file such as an SVG without the carriage returns of a Windows checkout."""
    return blob(data) == oid or b"\r\n" in data and blob(data.replace(b"\r\n", b"\n")) == oid


def plain(path):
    """The stat of an ordinary file that is on this computer, else None."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return info if stat.S_ISREG(info.st_mode) and figures.present(info) else None


def away(path, size=None):
    """Whether this ordinary file is only in the cloud (and has this size)."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and not figures.present(info) and size in (None, info.st_size)


def read(path, oid):
    """The bytes of this file, only if it holds this content."""
    if not plain(path):
        return None
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    return data if same(data, oid) else None


def git(root, *args, input=None, timeout=10):
    command, env = desktop.git_command()
    result = subprocess.run([*command, *args], executable=command[0], cwd=root, env=env, capture_output=True, input=input,
                            timeout=timeout, **no_console())
    if result.returncode:
        raise ValueError("Git did not answer")
    return result.stdout


def storable(path):
    """Not a name with bytes that are no UTF-8."""
    try:
        return bool(path.encode("utf-8"))
    except UnicodeEncodeError:
        return False


def committed(root, known, timeout):
    """((oid, path, time, committed on this computer) of every figure that a commit added, the tips that were read).

    Only commits that the tips in known do not reach are read. The time is the author date, which stays when a
    commit is pulled or rebased, and the commit date of a commit made here, which an amend keeps current.
    """
    mine, tips = set(), set()
    for line in git(root, "reflog", "show", "--all", "--format=%H %gs").decode("utf-8", "replace").splitlines():
        commit, _, what = line.partition(" ")
        tips.add(commit)
        if what.startswith(("commit:", "commit (initial):", "commit (amend):")):
            mine.add(commit)
    tips.update(git(root, "for-each-ref", "--format=%(objectname)").decode("ascii", "replace").split())
    try:
        tips.add(git(root, "rev-parse", "HEAD").decode("ascii", "replace").strip())
    except ValueError:
        pass                                # a repository without a commit
    log = ("log", "--all", "--reflog", "--root", "-c", "--raw", "--no-abbrev", "--no-renames", "--relative",
           "--no-show-signature", "-z", "--format=%x01%H%x09%P%x09%at%x09%ct", "--stdin")
    try:
        output, whole = git(root, *log, input="".join(f"^{tip}\n" for tip in known).encode(), timeout=timeout), not known
    except ValueError:                      # a tip that was read before is gone: read everything
        output, whole = git(root, *log, input=b"", timeout=timeout), True
    # A combined diff of a merge ignores --relative: its paths start at the top of the repository.
    prefix = git(root, "rev-parse", "--show-prefix").decode("utf-8", "surrogateescape").rstrip("\n")
    found, at, local, oid, merged = {}, 0, False, None, False
    for token in output.decode("utf-8", "surrogateescape").split("\0"):
        if oid is not None:                 # the path that belongs to the line before
            if merged:
                token = token[len(prefix):] if token.startswith(prefix) else ""
            if (oid and at is not None and figures.is_figure(token) and storable(token)
                    and not (BAD_NAME and BAD_NAME.search(token))):
                before = found.get((oid, token))
                found[oid, token] = (min(at, before[0]), local or before[1]) if before else (at, local)
            oid = None
            continue
        for line in token.split("\n"):
            if line.startswith("\x01"):
                commit, parents, author, committer = line[1:].split("\t")
                local = commit in mine and len(parents.split()) < 2
                date = committer if local else author
                at = int(date) if date.isdigit() and int(date) < 4e9 else None
            elif line.startswith(":"):
                words = line.split()            # a merge has one ":" and one mode for each parent
                mode = words[len(words[0]) - len(words[0].lstrip(":"))]
                oid = words[-2] if mode.startswith("100") else ""
                merged = line.startswith("::")
    # Git holds only a pointer for a file of Git LFS. That is not the figure.
    paths = sorted({path for _, path in found})
    answer = git(root, "check-attr", "--stdin", "-z", "filter", input="\0".join([*paths, ""]).encode("utf-8", "surrogateescape")) if paths else b""
    words = answer.decode("utf-8", "surrogateescape").split("\0")
    pointers = {words[n] for n in range(0, len(words) - 2, 3) if words[n + 2] == "lfs"}
    return [(oid, path, at, int(local)) for (oid, path), (at, local) in found.items() if path not in pointers], tips, whole


def database(store):
    store = Path(store)
    store.mkdir(mode=0o700, parents=True, exist_ok=True)
    for attempt in (1, 2):
        db = sqlite3.connect(store / "figures.sqlite", timeout=2)
        try:
            db.executescript(SCHEMA)
            return db
        except sqlite3.OperationalError:    # busy
            db.close()
            raise
        except sqlite3.DatabaseError:       # damaged: Git and the file times find the days again
            db.close()
            if attempt == 2:
                raise
            (store / "figures.sqlite").unlink()


def meta(db, key, value=None):
    if value is None:
        row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row and row[0]
    db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))


def read_history(db, root, timeout):
    """Add what was committed since the last time. False if this folder has Git and it was never read.

    Rows are only added: a commit that a stash or an amend drops keeps giving its figure the day it had.
    """
    if not os.path.lexists(root / ".git"):
        return True
    try:
        refs = git(root, "for-each-ref", "--format=%(objectname) %(refname)")
        try:
            refs += git(root, "rev-parse", "HEAD")
        except ValueError:
            pass                            # a repository without a commit
        stamp = hashlib.sha256(refs).hexdigest()
        if meta(db, "refs") != stamp:
            shallow = git(root, "rev-parse", "--is-shallow-repository").strip().decode("ascii", "replace")
            known = [] if "true" in (shallow, meta(db, "shallow")) else (meta(db, "tips") or "").split()
            rows, tips, whole = committed(root, known, timeout)
            stays = {row[0] for row in rows}
            with db:
                if whole:
                    left = [row for row in db.execute("SELECT oid,path,at FROM history").fetchall() if row[0] not in stays]
                    db.executemany("INSERT INTO seen VALUES (?,?,?,0) ON CONFLICT(oid,path) DO UPDATE SET at=MIN(at,excluded.at)", left)
                    db.executemany("DELETE FROM history WHERE oid=?", [(row[0],) for row in left])
                meta(db, "shallow", shallow)
                db.executemany("INSERT INTO history VALUES (?,?,?,?) ON CONFLICT(oid,path) DO UPDATE "
                               "SET at=MIN(at,excluded.at), local=MAX(local,excluded.local)", rows)
                meta(db, "tips", " ".join(tips))
                meta(db, "refs", stamp)
    except FAILURES:
        pass                                # keep what was read before
    return meta(db, "refs") is not None


def pointer(path):
    try:
        with open(path, "rb") as file:
            return file.read(len(POINTER)) == POINTER
    except OSError:
        return False


def refresh(db, root, store, now, timeout=10):
    """Note what is in the folder. Returns {relative path: oid or None if its content is not known}, and
    whether the commits of the folder are known."""
    known = {path: (size, mtime, oid) for path, size, mtime, oid in db.execute("SELECT * FROM files")}
    current, read_now, deadline = {}, [], time.monotonic() + READ_SECONDS
    for path, info in figures.files(root):
        if not storable(path):
            continue
        if info.st_size < 1024 and pointer(root / path):
            continue                        # a figure of Git LFS that was not fetched
        old = known.get(path)
        if old and old[:2] == (info.st_size, info.st_mtime_ns):
            current[path] = old[2]
            continue
        current[path] = None
        if time.monotonic() > deadline:
            continue
        try:
            digest = hashlib.sha1(b"blob %d\0" % info.st_size)
            text = path.lower().endswith(".svg") and info.st_size <= COPY_FILE
            if text:
                oid = blob((root / path).read_bytes().replace(b"\r\n", b"\n"))
            else:
                with open(root / path, "rb") as file:
                    while chunk := file.read(1 << 20):
                        digest.update(chunk)
                oid = digest.hexdigest()
        except OSError:
            continue
        current[path] = oid
        read_now.append((path, info.st_size, info.st_mtime_ns, oid))
    ready = read_history(db, root, timeout)     # after the walk: a pull in between must not look uncommitted
    first_check = meta(db, "checked") is None
    with db:
        for path, size, mtime, oid in read_now:
            db.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?)", (path, size, mtime, oid))
            uncommitted = ready and not db.execute("SELECT 1 FROM history WHERE oid=?", (oid,)).fetchone()
            db.execute("INSERT OR IGNORE INTO seen VALUES (?,?,?,?)", (oid, path, min(mtime / 1e9, now), uncommitted))
        for path in set(known) - set(current):
            db.execute("DELETE FROM files WHERE path=?", (path,))
        meta(db, "checked", "yes")
    keep_copies(db, root, Path(store), current, now, first_check)
    return current, ready


def first_times(db):
    """{oid: the earliest time it was written or committed}"""
    return dict(db.execute("SELECT oid,MIN(at) FROM (SELECT oid,at FROM seen UNION ALL SELECT oid,at FROM history "
                           "UNION ALL SELECT oid,at FROM born WHERE oid IN "      # only of what is still listed
                           "(SELECT oid FROM seen UNION SELECT oid FROM history)) GROUP BY oid"))


def prune(db, now):
    """Drop the versions that no page shows: replaced more than 7 days ago by a later one of its path and day.

    Kept are also what is in the folder now and what was saved. Of a dropped content its date stays, so that
    the same bytes written again do not move to another day.
    """
    first = first_times(db)
    keep = {row[0] for row in db.execute("SELECT oid FROM files UNION SELECT oid FROM saved")}
    last, gone = {}, []
    for row, oid, path, at in db.execute("SELECT rowid,oid,path,at FROM seen ORDER BY at,rowid"):
        key = path, figures.day_of(first.get(oid, at))
        if key in last and at < now - COPY_DAYS * 86400:
            gone.append(last[key])
        last[key] = row, oid, at
    gone = [(row, oid, first.get(oid, at)) for row, oid, at in gone if oid not in keep]
    with db:
        db.executemany("INSERT INTO born VALUES (?,?) ON CONFLICT(oid) DO UPDATE SET at=MIN(at,excluded.at)",
                       [(oid, at) for _, oid, at in gone])
        db.executemany("DELETE FROM seen WHERE rowid=?", [(row,) for row, _, _ in gone])


def keep_copies(db, root, store, current, now, first_check):
    """Private copies of the recent figures that Git does not hold, so that a redraw loses nothing."""
    first = first_times(db)
    held = {row[0] for row in db.execute("SELECT oid FROM history")}
    since = now - COPY_DAYS * 86400
    folder = store / "copies"
    folder.mkdir(mode=0o700, exist_ok=True)
    there = {}
    last, recent = {}, set()                    # the last version of each path and day is the one that is listed
    for oid, path, at in db.execute("SELECT oid,path,at FROM seen WHERE at>=? ORDER BY at,rowid", (since - 86400,)):
        if oid in first:
            key = path, figures.day_of(first[oid])
            if key in last and at > now - 600:
                recent.add(last[key])
            last[key] = oid
    useful = set(last.values()) | {oid for oid in current.values() if oid}
    for name in os.listdir(folder):
        if name.startswith("part-"):            # being written now, or left by a process that was cut off
            info = plain(folder / name)
            if info and info.st_ctime < time.time() - 3600:
                drop(folder / name)
            continue
        oid = name.partition(".")[0]
        if oid in held or first.get(oid, 0) < since or oid not in useful | recent:
            drop(folder / name)
        else:
            there[oid] = folder / name
    room = COPY_PROJECT
    sizes = {oid: file.stat().st_size for oid, file in there.items()}
    new = {} if first_check else {
        oid: path for path, oid in current.items()
        if oid and oid not in held and oid not in there and first.get(oid, 0) >= since}
    def newest(item):               # of two of the same time the one that has its copy, so that none is made twice
        return item not in useful, -first.get(item, 0), item not in there, item
    for oid in sorted({*there, *new}, key=newest):          # up to the limit
        if oid in there:
            room -= sizes[oid]
            continue
        path = new[oid]
        source, target = root / path, folder / (oid + Path(path).suffix.lower())
        info = plain(source)
        if not info or info.st_size > min(COPY_FILE, room):
            continue
        part = folder / f"part-{os.getpid()}-{threading.get_ident()}"
        try:
            drop(part)
            if not clone(source, part):
                shutil.copyfile(source, part)
            if read(part, oid) is None:         # drawn again meanwhile
                continue
            os.replace(part, target)
            there[oid] = target
            room -= info.st_size
        except OSError:
            pass
        finally:
            drop(part)
    for made in (store / "open").glob("*"):       # versions that were written out to be opened
        if made.stat().st_mtime < since:
            wipe(made)
    total = 0
    for oid in sorted(there, key=lambda item: (item not in useful, -first.get(item, 0), item)):
        total += there[oid].stat().st_size
        if total > COPY_PROJECT:
            drop(there[oid])


def clone(source, target):
    """What cp -c does on macOS, without a process for each file: no space until one side changes."""
    if sys.platform != "darwin":
        return False
    if ctypes.CDLL(None).clonefile(os.fsencode(source), os.fsencode(target), 0):
        return False
    os.chflags(target, 0)                       # a locked figure must not lock our copy
    return True


def drop(path):
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def wipe(folder):
    """Remove a folder of the store, with the read-only files in it, which Windows would otherwise keep."""
    def again(function, path, _):
        try:
            os.chmod(path, stat.S_IRWXU)
            function(path)
        except OSError:
            pass
    shutil.rmtree(folder, onerror=again)


def copy_of(store, oid, path):
    return Path(store) / "copies" / (oid + Path(path).suffix.lower())


def figure_id(oid, path):
    return hashlib.sha256((oid + "\0" + path).encode("utf-8", "surrogateescape")).hexdigest()[:20]


def versions(db, root, store, current):
    """Every version that can still be had, as {day: {id: figure}}."""
    first = first_times(db)
    uncommitted = {row for row in db.execute("SELECT oid,path FROM seen WHERE uncommitted=1")}
    local = {row[0] for row in db.execute("SELECT oid FROM history WHERE local=1")}
    held = {row[0] for row in db.execute("SELECT oid FROM history")}
    saved = {(day, path, oid): name for day, name, path, oid in db.execute("SELECT * FROM saved")}
    spelled = {alike(path): path for path in current}

    def same_file(path):
        """The present spelling of a path that differs only in case or in the form of an accent."""
        now = spelled.get(alike(path), path)
        try:
            return now if now != path and os.path.samefile(root / now, root / path) else path
        except OSError:
            return path
    pairs = {(oid, same_file(path)) for oid, path in db.execute("SELECT oid,path FROM seen UNION SELECT oid,path FROM history")}
    wanted = {(figures.day_of(first[oid]), oid, path) for oid, path in pairs if oid in first}
    saved = {(day, same_file(path), oid): name for (day, path, oid), name in saved.items()}
    wanted |= {(day, oid, path) for day, path, oid in saved}
    there = {}

    def present(path):
        """"" for absent. None for a file that is there but whose content is not known."""
        if path not in there:
            there[path] = current[path] if path in current else (None if os.path.lexists(root / path) else "")
        return there[path]

    days = {}
    for day, oid, path in wanted:
        now = present(path)
        name = saved.get((day, path, oid))
        kept = name and plain(root / SELECTED / day / name)
        if not (now == oid or oid in held or kept or copy_of(store, oid, path).is_file()):
            continue
        state = "" if now in (oid, None) else "gone" if not now else "changed"
        days.setdefault(day, {})[figure_id(oid, path)] = dict(
            id=figure_id(oid, path), oid=oid, path=path, name=path.rsplit("/", 1)[-1], at=first.get(oid, 0),
            origin="here" if (oid, path) in uncommitted or oid in local or oid not in held else "git", state=state)
    return days


def listed(found):
    """One entry per path of a day: the version that is there now, else the last one."""
    best = {}
    for item in found.values():
        rank = (item["state"] == "", item["at"], item["id"])
        if item["path"] not in best or rank > best[item["path"]][0]:
            best[item["path"]] = rank, item
    chosen = [item for _, item in best.values()]
    # A moved or renamed file is one figure, not a deleted or changed one and a new one.
    rank = {"": 2, "changed": 1, "gone": 0}
    kept = {}
    for item in chosen:
        if item["state"] and rank[item["state"]] >= rank.get(kept.get(item["oid"], item)["state"], 0):
            kept[item["oid"]] = item
    present = {item["oid"] for item in chosen if not item["state"]}
    chosen = [item for item in chosen if not item["state"] or item["oid"] not in present and kept[item["oid"]] is item]
    return sorted(chosen, key=lambda item: (item["at"], item["path"]))


def relink(db, day, items):
    """A saved figure that was moved since belongs to its new path."""
    paths = {item["path"] for item in items}
    spelled = {alike(path): path for path in paths}
    with db:
        for name, path in db.execute("SELECT DISTINCT name,path FROM saved WHERE day=?", (day,)).fetchall():
            if path not in paths and alike(path) in spelled:
                db.execute("UPDATE OR REPLACE saved SET path=? WHERE day=? AND name=? AND path=?", (spelled[alike(path)], day, name, path))
        for item in items:
            rows = db.execute("SELECT name,path FROM saved WHERE day=? AND oid=?", (day, item["oid"])).fetchall()
            for name, path in rows:
                if path not in paths:
                    db.execute("UPDATE saved SET path=? WHERE day=? AND name=? AND oid=?",
                               (item["path"], day, name, item["oid"]))


def saved_now(db, root, day):
    """{path: (name, oid)} of the copies of this day that are still the ones the app made."""
    found = {}
    for name, path, oid in db.execute("SELECT name,path,oid FROM saved WHERE day=?", (day,)):
        here = read(root / SELECTED / day / name, oid) is not None
        if here or path not in found and away(root / SELECTED / day / name):
            found[path] = name, oid
    return found


def repaired(store, work):
    """work(db). A list that turns out to be damaged inside is made anew, once."""
    for attempt in (1, 2):
        try:
            with closing(database(store)) as db:
                return work(db)
        except sqlite3.OperationalError:    # busy or a full disk
            raise
        except sqlite3.DatabaseError:
            if attempt == 2:
                raise
            (Path(store) / "figures.sqlite").unlink(missing_ok=True)


def look(root, store, now=None):
    """{day: [figure, ...]} of this folder as it is now. Empty if it cannot be read."""
    root = Path(root)

    def work(db):
        current, ready = refresh(db, root, store, now or time.time())
        if not ready:
            return {}                       # without Git an old figure could pass as new
        return {day: listed(found) for day, found in versions(db, root, Path(store), current).items()}
    try:
        return repaired(store, work)
    except FAILURES:
        return {}


def collect(root, store, now):
    """The five-minute check. Returns how many figures of today are new. Never raises."""
    root = Path(root)
    today = figures.day_of(now)

    def work(db):
        before = {row for row in db.execute("SELECT oid,path FROM seen")}
        if not refresh(db, root, store, now, LOG_SECONDS)[1]:
            return 0
        prune(db, now)
        first = first_times(db)
        return sum(1 for oid, path in db.execute("SELECT oid,path FROM seen")
                   if (oid, path) not in before and figures.day_of(first[oid]) == today)
    try:
        return repaired(store, work)
    except Exception:       # a damaged list or a full disk must never stop the sending
        return 0


def days(root, store):
    return {day: len(found) for day, found in look(root, store).items() if found}


def of_day(root, store, day, found=None):
    """The figures of the page. found is the answer of look, if the caller has it already."""
    root, store = Path(root), Path(store)
    items = (look(root, store) if found is None else found).get(day, [])
    if not items:
        return []
    try:
        with closing(database(store)) as db:
            relink(db, day, items)
            saved = saved_now(db, root, day)
            left_out = {path for path, in db.execute("SELECT path FROM left_out WHERE day=?", (day,))}
    except FAILURES:
        saved, left_out = {}, set()
    return [dict(id=item["id"], name=item["name"], path=item["path"], at=item["at"], origin=item["origin"],
                 state=item["state"], saved=saved.get(item["path"], ("", ""))[1] == item["oid"], left_out=item["path"] in left_out,
                 picture=picture(root, store, item)) for item in items]


# --- where the bytes of a version are ---

def content(root, store, item, day, name=None):
    """The bytes of a version: the original, the private copy, the saved copy, or Git."""
    for path in (root / item["path"], copy_of(store, item["oid"], item["path"]),
                 *([root / SELECTED / day / name] if name else [])):
        data = read(path, item["oid"])
        if data is not None:
            return data
    try:
        data = git(root, "cat-file", "blob", item["oid"])
    except FAILURES:
        return None
    return data if same(data, item["oid"]) else None


_held = {}     # {(path, size, time): oid} of files that were read and did hold their version


def holds(path, oid):
    """Whether this file holds this content. A page does not read an unchanged file twice."""
    info = plain(path)
    if not info:
        return False
    mark = str(path), info.st_size, info.st_mtime_ns
    if _held.get(mark) == oid:
        return True
    if read(path, oid) is None:
        return False
    if len(_held) >= 10000:
        _held.clear()
    _held[mark] = oid
    return True


def file_of(root, store, item, day, opening=False):
    """A file that holds this version, made in the store if there is none. To open it, never the private copy:
    what the person's program writes there would be lost."""
    for path in (root / item["path"], *([] if opening else [copy_of(store, item["oid"], item["path"])])):
        if holds(path, item["oid"]):
            return path
    target = store / "open" / item["oid"] / item["name"]
    if not holds(target, item["oid"]):
        data = content(root, store, item, day)
        if data is None:
            return None
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # The page and an open can ask at once: each writes its own file and puts it in place whole.
        part = target.with_name(f"part-{os.getpid()}-{threading.get_ident()}")
        part.write_bytes(data)
        if os.path.lexists(target):
            with suppress(OSError):
                os.chmod(target, 0o600)     # Windows replaces no read-only file
        os.replace(part, target)
    with suppress(OSError):
        os.chmod(target, 0o400)
    return target


def path_of(root, store, day, ident):
    """The file to open for a figure that was listed."""
    root, store = Path(root), Path(store)
    for item in look(root, store).get(day, []):
        if item["id"] == ident:
            try:
                found = file_of(root, store, item, day, opening=True)
            except (OSError, ValueError):
                return None
            return str(found) if found else None
    return None


# --- small pictures ---

_wanted = queue.Queue()
_asked = set()
_newest = {}
_worker = None


def size_of(path):
    """(width, height) of a PNG or GIF, else None."""
    try:
        with open(path, "rb") as file:
            head = file.read(24)
    except OSError:
        return None
    if head[:8] == b"\x89PNG\r\n\x1a\n" and len(head) == 24:
        return struct.unpack(">II", head[16:24])
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return struct.unpack("<HH", head[6:10])
    return None


def shrink(source, target):
    """macOS: sips makes a PNG of at most PICTURE_WIDTH pixels width."""
    size = subprocess.run(["/usr/bin/sips", "-g", "pixelWidth", str(source)], capture_output=True, timeout=20)
    width = re.search(rb"pixelWidth: (\d+)", size.stdout)
    resize = ["--resampleWidth", str(PICTURE_WIDTH)] if width and int(width[1]) > PICTURE_WIDTH else []
    part = target.with_name("part-" + target.name)
    subprocess.run(["/usr/bin/sips", "-s", "format", "png", *resize, str(source), "--out", str(part)],
                   capture_output=True, timeout=20, check=True)
    os.replace(part, target)


_making = threading.Lock()


def remove(store):
    """The store of a removed project, or all of them. No picture that is being made brings it back."""
    with _making:
        wipe(store)


def make_picture(root, store, item, target):
    with _making:
        if (store / "figures.sqlite").is_file():
            make_one(root, store, item, target)
        if target.is_file():
            _asked.discard(target)      # it can be asked for again when it was removed


def make_one(root, store, item, target):
    try:
        target.parent.mkdir(mode=0o700, exist_ok=True)      # not the store: a removed project stays removed
        source = file_of(root, store, item, figures.day_of(item["at"]))
        if source:
            shrink(source, target)
        kept = sorted(target.parent.glob("*.png"), key=lambda path: path.stat().st_mtime)
        for old in kept[:-PICTURES_KEPT]:
            old.unlink(missing_ok=True)
    except Exception:       # the page shows the kind of file instead
        pass


def make_pictures():
    while True:
        wanted = _wanted.get()
        make_picture(*wanted)
        _wanted.task_done()


def plain_source(root, store, item):
    """The file that the system shows itself. A large one is not read, and writing out stops at OPEN_LIMIT."""
    target = store / "open" / item["oid"] / item["name"]
    for path in (root / item["path"], copy_of(store, item["oid"], item["path"]), target):
        info = plain(path)
        if info and info.st_size <= PLAIN_BYTES and holds(path, item["oid"]):
            return path
    original = plain(root / item["path"])
    if original and original.st_size > PLAIN_BYTES and not item["state"]:
        return None
    if sum(path.stat().st_size for path in (store / "open").glob("*/*")) >= OPEN_LIMIT:
        return None
    return file_of(root, store, item, figures.day_of(item["at"]))


def picture(root, store, item, make=None):
    """The path of the small picture if it is ready. On macOS it is made in the background, or by make at once."""
    global _worker
    kind = Path(item["path"]).suffix.lower()
    if sys.platform != "darwin":
        if kind not in (".png", ".gif"):
            return None
        try:        # a name that cannot be written out must not take the page down
            source = plain_source(root, store, item)
            size = source and size_of(source)
            if not size or size[0] * size[1] > PLAIN_PIXELS or source.stat().st_size > PLAIN_BYTES:
                return None
        except (OSError, ValueError):
            return None
        return str(source)
    if kind not in (".png", ".jpg", ".jpeg", ".gif", ".pdf"):
        return None
    target = store / "pictures" / (item["oid"] + ".png")
    if make and not target.is_file():
        make(root, store, item, target)
    if target.is_file():
        return str(target)
    if not make and target not in _asked:
        _asked.add(target)
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=make_pictures, daemon=True)
            _worker.start()
        _wanted.put((root, store, dict(item), target))
    return None


def newest_picture(root, store, path, at):
    """The small picture of the newest figure, made at once: the Live Monitor asks on a thread of its own."""
    root, store, path = Path(root), Path(store), Path(path)
    info = plain(path)
    if not info or info.st_size > COPY_FILE:
        return None
    mark = str(path), info.st_size, info.st_mtime_ns
    if mark not in _newest:
        item = dict(oid=blob(path.read_bytes()), path=path.relative_to(root).as_posix(), at=at)
        database(store).close()
        found = picture(root, store, item, make=make_picture)
        if len(_newest) > 200:
            _newest.clear()
        _newest[mark] = found
    return _newest[mark]


def wait_pictures():
    _wanted.join()


# --- saving ---

def real_folder(path):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if not (stat.S_ISDIR(info.st_mode) and figures.present(info)):
        raise ValueError(path.name + " is not an ordinary folder")
    return True


def short(name):
    stem, suffix = os.path.splitext(name)
    if len(name.encode("utf-8", "surrogateescape")) <= 200:
        return name
    mark = hashlib.sha256(name.encode("utf-8", "surrogateescape")).hexdigest()[:8]
    return stem.encode("utf-8", "surrogateescape")[-150:].decode("utf-8", "ignore") + "-" + mark + suffix


def names_for(items):
    """{path: file name}. Figures of one day with the same name are named after their path."""
    count = {}
    for item in items:
        count[alike(item["name"])] = count.get(alike(item["name"]), 0) + 1
    return {item["path"]: short(item["name"] if count[alike(item["name"])] == 1
                                else item["path"].replace("/", "--").lstrip(".")) for item in items}


def alike(name):
    """How macOS and Windows compare names."""
    return unicodedata.normalize("NFC", name).casefold()


def target_name(folder, name, data, ours, taken=()):
    """(name to use, whether these bytes are there already).

    name itself if nothing is there or the app made what is there, else a numbered name. ours holds the
    contents the app has written under each name.
    """
    stem, suffix = os.path.splitext(name)
    for number in range(1, 1000):
        candidate = name if number == 1 else f"{stem}-{number}{suffix}"
        target = folder / candidate
        if alike(candidate) in taken:         # the copy of another figure
            continue
        if not os.path.lexists(target):
            return candidate, None
        try:
            there = target.read_bytes() if plain(target) else None
        except OSError:
            there = None
        if there == data or away(target, len(data)) and any(same(data, oid) for oid in ours.get(alike(candidate), ())):
            return candidate, True
        if there is not None and any(same(there, oid) for oid in ours.get(alike(candidate), ())):
            return candidate, False
    raise ValueError("No free file name")


def rights(path, folder=False):
    """The ordinary rights of the person for what is saved into the research folder."""
    if UMASK is not None and os.name != "nt":
        with suppress(OSError):         # some disks have no rights
            os.chmod(path, (0o777 if folder else 0o666) & ~UMASK | (0o700 if folder else 0o600))


def place(temporary, target, free):
    """Put the written file under its name. A file that appeared under a free name just now is not overwritten."""
    if free:
        try:
            os.link(temporary, target)
            temporary.unlink()
            return
        except FileExistsError:
            raise
        except OSError:
            pass                            # a disk without links
    os.replace(temporary, target)


def save(root, store, day, keep, drop=()):
    """Copy the ticked figures into selected_figures/<day> and remove the unticked copies that the app made.

    keep and drop are the ids of the ticked and the unticked figures that the person saw. Nothing else is
    touched: a figure drawn since then is neither saved nor left out.
    """
    root, store = Path(root), Path(store)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return "Choose a day."
    parent, folder = root / SELECTED, root / SELECTED / day
    try:
        current = look(root, store)     # also notes what changed since the page was read
        with closing(database(store)) as db:
            every = versions(db, root, store, dict(db.execute("SELECT path,oid FROM files"))).get(day, {})
            chosen = {every[ident]["path"]: every[ident] for ident in keep if ident in every}
            shown = current.get(day, [])
            relink(db, day, shown)
            # A tick can name a version that was replaced a moment ago. Its path counts as listed.
            paths = {item["path"] for item in shown} | set(chosen)
            known = {figure_id(oid, path): path for oid, path in
                     db.execute("SELECT oid,path FROM seen UNION SELECT oid,path FROM history UNION SELECT oid,path FROM saved")}
            known.update({ident: item["path"] for ident, item in every.items()})
            unwanted = {known[ident] for ident in drop if ident in known} - set(chosen)
            # A ticked figure that cannot be had any more: its tick and its copy stay.
            lost = len({ident for ident in keep if ident not in every} - set(drop))
            paths = set(chosen) | unwanted
            names = names_for(list({**{item["path"]: item for item in shown}, **chosen}.values()))
            with db:        # what the person did not want stays unticked, also when it is drawn again
                db.executemany("DELETE FROM left_out WHERE day=? AND path=?", [(day, path) for path in chosen])
                db.executemany("INSERT OR IGNORE INTO left_out VALUES (?,?)", [(day, path) for path in unwanted])
            if not real_folder(parent) and not chosen:
                return "None saved" + (f", {lost} failed" if lost else "")
            real_folder(folder)
            rows = db.execute("SELECT name,path,oid FROM saved WHERE day=?", (day,)).fetchall()
            ours, at_path = {}, {}          # {path: {name: contents}} and {path: names}
            for name, path, oid in rows:
                ours.setdefault(path, {}).setdefault(alike(name), []).append(oid)
                at_path.setdefault(path, set()).add(name)

            def others(path):
                return {name for other in ours if other != path for name in ours[other]}

            def forget(path, name):
                """Remove our copy. A file that the owner changed stays, and is theirs from now on."""
                target = folder / name
                if away(target):
                    raise OSError("only in the cloud")      # it cannot be checked now, and stays ours
                if alike(name) not in others(path) and \
                        any(read(target, oid) is not None for oid in ours.get(path, {}).get(alike(name), ())):
                    target.unlink()
                with db:
                    db.execute("DELETE FROM saved WHERE day=? AND name=? AND path=?", (day, name, path))
                ours.get(path, {}).pop(alike(name), None)

            if real_folder(folder):
                for left in folder.glob(".project-monitor-*.tmp"):     # of a Save that was cut off
                    left.unlink(missing_ok=True)
            failed, done = lost, 0
            for path in sorted(unwanted):    # first the unticked, so that their names are free
                for name in at_path.get(path, ()):
                    try:
                        forget(path, name)
                    except OSError:
                        failed += 1
            for path, item in sorted(chosen.items()):
                temporary = None
                try:
                    old = sorted(at_path.get(path, ()))
                    data = content(root, store, item, day, old[0] if old else None)
                    if data is None:
                        failed += 1
                        continue
                    for made in (parent, folder):
                        if not real_folder(made):
                            made.mkdir()
                            rights(made, folder=True)
                            with db:
                                meta(db, "made/" + str(made.relative_to(root)), "yes")
                    mine = ours.setdefault(path, {})
                    name, there = target_name(folder, old[0] if old else names[path], data, mine, others(path))
                    row = (day, name, path, item["oid"])
                    # A file with these bytes that the app did not make stays the owner's.
                    if not there or any(same(data, oid) for oid in mine.get(alike(name), ())):
                        # Noted before it is written: after an interruption the file is still known as ours.
                        with db:
                            db.execute("INSERT OR IGNORE INTO saved VALUES (?,?,?,?)", row)
                        mine.setdefault(alike(name), []).append(item["oid"])
                        if not there:
                            free = there is None
                            temporary = folder / f".project-monitor-{os.getpid()}.tmp"
                            temporary.write_bytes(data)
                            rights(temporary)
                            place(temporary, folder / name, free)
                    done += 1
                    with db:
                        db.execute("DELETE FROM saved WHERE day=? AND path=? AND name=? AND oid<>?",
                                   (day, path, name, item["oid"]))
                    for other in set(old) - {name}:
                        if alike(other) != alike(name):
                            if not away(folder / other):    # it stays until it can be checked
                                forget(path, other)
                        else:                   # the same file under another spelling
                            with db:
                                db.execute("DELETE FROM saved WHERE day=? AND name=? AND path=?", (day, other, path))
                except (OSError, ValueError):
                    failed += 1
                    if temporary:
                        temporary.unlink(missing_ok=True)
            for made in (folder, parent):
                key = "made/" + str(made.relative_to(root))
                if meta(db, key) and real_folder(made) and not os.listdir(made):
                    made.rmdir()
    except FAILURES as error:
        if isinstance(error, ValueError) and "ordinary folder" in str(error):
            return str(error) + ". Nothing saved."
        return "Could not save. Check the free space."
    return (f"{done} saved" if done else "None saved") + (f", {failed} failed" if failed else "")
