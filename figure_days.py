"""Figures by day: what was seen, what Git knows, private copies, small pictures and saving a selection.

The content is dated, not the file. A content is its Git blob hash, and its day is the earliest of the time the
app saw it written and the author date of a commit that holds it. One entry of the page is one drawing, a content
at a path, and its tick means that this drawing is saved: a later one of the same file is an entry of its own.
Originals are only read, Git only answers, and nothing here writes into the research folder except `save`, below
selected_figures. A figure is offered for a week. What was not saved by then is forgotten: it leaves the page, and
the copies of the app are deleted.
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
import zlib
from datetime import date, timedelta

import desktop_support as desktop
import figures
from labpilot.localgit import no_console

SELECTED = "selected_figures"
COPY_DAYS = 7
COPY_FILE = 50 * 1000 * 1000
COPY_PROJECT = 300 * 1000 * 1000
READ_SECONDS = .8               # new contents read in one check, the rest waits for the next one
FETCHERS = 8                    # programs that bring figures back from iCloud at the same time
FETCH_FILES = 2000              # in one check. The system takes no more than 1 MB of names for a program
PICTURE_WIDTH = 320
PLAIN_PIXELS, PLAIN_BYTES = 4_000_000, 4 * 1000 * 1000
PICTURES_KEPT = 1000
OPEN_LIMIT = 100 * 1000 * 1000  # versions that pictures may write out, where the system shows them itself
LOG_SECONDS = 90                # the five-minute check may take longer than a page to read the commits
POINTER = b"version https://git-lfs.github.com/spec/"
SHEETS = (595, 842), (612, 792), (612, 1008), (842, 1191)      # A4, Letter, Legal and A3 in points
RULE = "3"                      # of what is read from Git. Another one: read all commits again
# Git also knows names that Windows cannot make. A backslash in one would lead out of the store.
BAD_NAME = re.compile(r'[\\:*?"<>|]') if sys.platform == "win32" else None
UMASK = None                    # the person's umask, where the service narrowed its own for the private store
SCHEMA = """
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, size INTEGER, mtime INTEGER, oid TEXT);
CREATE TABLE IF NOT EXISTS seen(oid TEXT, path TEXT, at REAL, uncommitted INTEGER, PRIMARY KEY(oid, path));
CREATE TABLE IF NOT EXISTS history(oid TEXT, path TEXT, at REAL, local INTEGER, PRIMARY KEY(oid, path));
CREATE TABLE IF NOT EXISTS stood(oid TEXT, path TEXT, PRIMARY KEY(oid, path));
CREATE TABLE IF NOT EXISTS replaced(oid TEXT PRIMARY KEY, at REAL);
CREATE TABLE IF NOT EXISTS saved(day TEXT, name TEXT, path TEXT, oid TEXT, PRIMARY KEY(day, name, oid, path));
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS born(oid TEXT PRIMARY KEY, at REAL) WITHOUT ROWID;
"""
FAILURES = (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError)


class Busy(Exception):
    """Another process writes the list just now. Nothing is known, so nothing may be shown as not saved."""

    def __str__(self):
        return "Busy, try again"


def locked(error):
    return isinstance(error, sqlite3.OperationalError) and "locked" in str(error)


def blob(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def same(data, oid):
    """Git stores a text file such as an SVG without the carriage returns of a Windows checkout."""
    return blob(data) == oid or b"\r\n" in data and blob(data.replace(b"\r\n", b"\n")) == oid


def drawing(data):
    """Whether this PDF is a figure and not a document: one page, and not the size of a sheet of paper."""
    pages, box = 0, None
    for text in unpacked(data):
        pages += len(re.findall(rb"/Type\s*/Page(?![A-Za-z])", text))
        box = box or re.search(rb"/MediaBox\s*\[" + rb"\s*([-+]?(?:\d+\.?\d*|\.\d+))" * 4, text)
        if pages > 1:
            return False
    if pages != 1 or not box:
        return False
    left, bottom, right, top = map(float, box.groups())
    short, long = sorted((abs(right - left), abs(top - bottom)))
    return all(abs(short - a) > 4 or abs(long - b) > 4 for a, b in SHEETS)


def unpacked(data):
    """The PDF as it is, then each part in which newer programs pack the descriptions of the pages."""
    yield data
    for found in re.finditer(rb"/ObjStm\b.{0,500}?stream\r?\n", data, re.S):
        with suppress(zlib.error):
            yield zlib.decompressobj().decompress(data[found.end():data.find(b"endstream", found.end())], 4_000_000)


def plain(path):
    """The stat of an ordinary file that is on this computer, else None."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return info if stat.S_ISREG(info.st_mode) and figures.present(info) else None


def away(root, path):
    """Whether this file, or a folder above it, is only in the cloud. A look into such a folder would wait for it."""
    if root not in path.parents:
        return False
    if away(root, path.parent):
        return True
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)) and not figures.present(info)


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
            if (oid and at is not None and figures.is_figure(token, True) and storable(token)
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
        if meta(db, "refs") != stamp or meta(db, "rule") != RULE:
            shallow = git(root, "rev-parse", "--is-shallow-repository").strip().decode("ascii", "replace")
            again = "true" in (shallow, meta(db, "shallow")) or meta(db, "rule") != RULE
            known = [] if again else (meta(db, "tips") or "").split()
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
                meta(db, "rule", RULE)
    except FAILURES:
        pass                                # keep what was read before
    return meta(db, "refs") is not None


def pointer(path):
    try:
        with open(path, "rb") as file:
            return file.read(len(POINTER)) == POINTER
    except OSError:
        return False


def offered_since(now):
    """Midnight of the oldest day whose figures are offered."""
    today = date.fromisoformat(figures.day_of(now))
    return figures.midnight((today - timedelta(days=COPY_DAYS)).isoformat())


def refresh(db, root, store, now, timeout=10, missing=None):
    """Note what is in the folder. Returns {relative path: oid or None if its content is not known}, and
    whether the commits of the folder are known. missing collects (size, file) of the recent figures that are only
    in the cloud and were never read."""
    known = {path: (size, mtime, oid) for path, size, mtime, oid in db.execute("SELECT * FROM files")}
    current, documents, unread, read_now, written = {}, set(), [], [], {}
    since = offered_since(now)
    for path, info in figures.files(root, True):
        if not storable(path):
            continue
        here = figures.present(info)
        if here and info.st_size < 1024 and pointer(root / path):
            continue                        # a figure of Git LFS that was not fetched
        old = known.get(path)
        # A file that comes back from iCloud can differ by some nanoseconds.
        if old and old[0] == info.st_size and abs(old[1] - info.st_mtime_ns) < 1000:
            if old[2]:
                current[path] = old[2]
            else:
                documents.add(path)
            continue
        written[path] = info.st_mtime
        by_pages = not figures.is_figure(path)      # a PDF outside a folder fig…
        if by_pages and info.st_size > COPY_FILE:
            continue
        current[path] = None
        if not here:
            if missing is not None and info.st_size <= COPY_FILE and info.st_mtime >= since:
                missing.append((info.st_size, root / path))
            continue
        unread.append((info.st_mtime_ns, path, by_pages))
    deadline = time.monotonic() + READ_SECONDS      # from here: the walk through a large folder can take longer
    for _, path, by_pages in sorted(unread, reverse=True):      # the newest first
        if time.monotonic() > deadline:
            break
        info = plain(root / path)
        if not info:
            continue
        try:
            digest = hashlib.sha1(b"blob %d\0" % info.st_size)
            text = path.lower().endswith(".svg") and info.st_size <= COPY_FILE
            if text:
                oid = blob((root / path).read_bytes().replace(b"\r\n", b"\n"))
            elif by_pages:
                data = (root / path).read_bytes()
                oid = blob(data) if drawing(data) else ""
            else:
                with open(root / path, "rb") as file:
                    while chunk := file.read(1 << 20):
                        digest.update(chunk)
                oid = digest.hexdigest()
        except OSError:
            continue
        if oid:
            current[path] = oid
        else:
            del current[path]
            documents.add(path)
        read_now.append((path, info.st_size, info.st_mtime_ns, oid))
    ready = read_history(db, root, timeout)     # after the walk: a pull in between must not look uncommitted
    checked = meta(db, "checked")               # the time of the last check. Older lists say "yes"
    last = float(checked) if checked not in (None, "yes") else 0
    replaced = [(oid, path) for path, (_, _, oid) in known.items() if oid and current.get(path) != oid]
    first, today = first_times(db) if replaced else {}, figures.midnight(figures.day_of(now))
    with db:
        # What a path still held when its day was over stays on the page of that day, whatever comes to the path later.
        # Only a file that was written on that same day, after the last check, took its place in time.
        for oid, path in replaced:
            at = written.get(path, now)
            if since <= first.get(oid, 0) < today and (at < last or figures.day_of(at) != figures.day_of(first[oid])):
                db.execute("INSERT OR IGNORE INTO stood VALUES (?,?)", (oid, path))
        for path, size, mtime, oid in read_now:
            db.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?)", (path, size, mtime, oid))
            if not oid:
                continue
            uncommitted = ready and not db.execute("SELECT 1 FROM history WHERE oid=?", (oid,)).fetchone()
            db.execute("INSERT OR IGNORE INTO seen VALUES (?,?,?,?)", (oid, path, min(mtime / 1e9, now), uncommitted))
        for path in set(known) - set(current) - documents:
            db.execute("DELETE FROM files WHERE path=?", (path,))
        meta(db, "checked", str(now))
    keep_copies(db, root, Path(store), current, now, checked is None)
    return current, ready


def first_times(db):
    """{oid: the earliest time it was written or committed}"""
    return dict(db.execute("SELECT oid,MIN(at) FROM (SELECT oid,at FROM seen UNION ALL SELECT oid,at FROM history "
                           "UNION ALL SELECT oid,at FROM born WHERE oid IN "      # only of what is still listed
                           "(SELECT oid FROM seen UNION SELECT oid FROM history)) GROUP BY oid"))


def prune(db, now):
    """Drop the versions that no page shows: replaced more than 7 days ago by a later one of its path and day.

    Kept are also what is in the folder now, what was saved, and what stood when its day was over. Of a dropped content
    its date stays, so that the same bytes written again do not move to another day.
    """
    first = first_times(db)
    with db:
        over = [row for row in db.execute("SELECT DISTINCT oid FROM stood") if first.get(row[0], 0) < offered_since(now)]
        db.executemany("DELETE FROM stood WHERE oid=?", over)
    keep = {row[0] for row in db.execute("SELECT oid FROM files UNION SELECT oid FROM saved UNION SELECT oid FROM stood")}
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
    since = offered_since(now)
    folder = store / "copies"
    folder.mkdir(mode=0o700, exist_ok=True)
    there, last = {}, {}                        # the last version of each path and day is the one that is listed
    for oid, path in db.execute("SELECT oid,path FROM seen WHERE at>=? ORDER BY at,rowid", (since - 86400,)):
        if oid in first:
            last[path, figures.day_of(first[oid])] = oid
    useful = set(last.values()) | {oid for oid in current.values() if oid} | {oid for oid, in db.execute("SELECT oid FROM stood")}
    replaced, left = dict(db.execute("SELECT oid,at FROM replaced")), {}
    for name in os.listdir(folder):
        if name.startswith("part-"):            # being written now, or left by a process that was cut off
            info = plain(folder / name)
            if info and info.st_ctime < time.time() - 3600:
                drop(folder / name)
            continue
        oid = name.partition(".")[0]
        if oid not in useful:                   # a page that shows it can be open: it stays for ten minutes more
            left[oid] = replaced.get(oid, now)
        if oid in held or first.get(oid, 0) < since or left.get(oid, now) < now - 600:
            drop(folder / name)
        else:
            there[oid] = folder / name
    if left != replaced:
        with db:
            db.execute("DELETE FROM replaced")
            db.executemany("INSERT INTO replaced VALUES (?,?)", left.items())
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


def versions(db, root, store, current, now):
    """Every version that is offered or saved and can still be had, as {day: {id: figure}}. After a week only what was saved."""
    first, oldest = first_times(db), figures.day_of(offered_since(now))
    uncommitted = {row for row in db.execute("SELECT oid,path FROM seen WHERE uncommitted=1")}
    local = {row[0] for row in db.execute("SELECT oid FROM history WHERE local=1")}
    held = {row[0] for row in db.execute("SELECT oid FROM history")}
    spelled = {alike(path): path for path in current}

    def same_file(path):
        """The present spelling of a path that differs only in case or in the form of an accent."""
        now = spelled.get(alike(path), path)
        try:
            return now if now != path and os.path.samefile(root / now, root / path) else path
        except OSError:
            return path
    stood = {(oid, same_file(path)) for oid, path in db.execute("SELECT oid,path FROM stood")}
    saved, saved_on = {}, {}                    # {(day, content): {copy: path}} and {content: days}
    for day, name, path, oid in db.execute("SELECT * FROM saved"):
        copy = root / SELECTED / day / name
        # One that the owner changed is no copy any more. Of old days only the page that is shown looks at the content.
        if away(root, copy) or (holds(copy, oid) if day >= oldest else plain(copy)):
            saved.setdefault((day, oid), {})[copy] = same_file(path)
            saved_on.setdefault(oid, set()).add(day)
    figure = {oid for oid, in db.execute("SELECT oid FROM seen")}        # the pages of these were looked at
    pairs = {(oid, same_file(path)) for oid, path in db.execute("SELECT oid,path FROM seen UNION SELECT oid,path FROM history")
             if oid in figure or figures.is_figure(path)}
    pairs |= {(oid, path) for (_, oid), copies in saved.items() for path in copies.values()}
    wanted = {(figures.day_of(first[oid]), oid, path) for oid, path in pairs if oid in first}
    wanted |= {(day, oid, path) for oid, path in pairs for day in saved_on.get(oid, ())}
    there = {}

    def present(path):
        """"" for absent. None for a file that is there but whose content is not known."""
        if path not in there:
            there[path] = (current[path] if path in current else
                           None if away(root, root / path) or os.path.lexists(root / path) else "")
        return there[path]

    days = {}
    for day, oid, path in wanted:
        copies = saved.get((day, oid), {})
        if day < oldest and not copies:
            continue
        there_now = present(path)
        if not (copies or there_now == oid or oid in held or copy_of(store, oid, path).is_file()):
            continue
        state = "" if there_now in (oid, None) else "gone" if not there_now else "changed"
        days.setdefault(day, {})[figure_id(oid, path)] = dict(
            id=figure_id(oid, path), oid=oid, path=path, name=path.rsplit("/", 1)[-1], at=first.get(oid, 0),
            origin="here" if (oid, path) in uncommitted or oid in local or oid not in held else "git", state=state,
            here=there_now == oid, stood=(oid, path) in stood,
            offered=day >= oldest and oid in first and figures.day_of(first[oid]) == day,
            copies=sorted(copy for copy, of in copies.items() if of == path))
    return days


def listed(found):
    """The entries of a day: every drawing that is saved, and of each path what it holds now and what it held when the
    day was over, else its last drawing. Several files with one content are one entry."""
    items = sorted(found.values(), key=lambda item: (      # of several files the one that is there, in the better place
        not item["here"], ("", "changed", "gone").index(item["state"]),
        not figures.PREVIEWS.isdisjoint(item["path"].split("/")), len(item["path"]), item["path"]))
    drawn, last, moved = {}, [], {}
    for item in sorted(items, key=lambda item: (item["at"], item["id"])):
        if item["offered"]:
            drawn.setdefault(item["path"], []).append(item)
    for of in drawn.values():
        last += [item for item in of if item["here"] or item["stood"]] or of[-1:]
    # A PDF beside the picture of the same name is the same figure, as long as the picture is there.
    stem = {item["id"]: os.path.splitext(item["path"]) for item in last}
    pictures = {stem[item["id"]][0] for item in last
                if item["state"] != "gone" and stem[item["id"]][1].lower() in (".png", ".jpg", ".jpeg", ".svg")}
    offered = {ident for ident, (start, kind) in stem.items() if not (kind.lower() == ".pdf" and start in pictures)}
    for item in items:
        item["offered"] = item["id"] in offered
        if item["here"] and not item["copies"]:
            moved.setdefault(item["oid"], []).append(item)
    shown, contents = [], set()
    for item in items:
        if item["copies"]:
            if item["state"] and moved.get(item["oid"]):    # the file was moved or renamed, and its tick goes with it
                item = dict(moved[item["oid"]].pop(0), copies=item["copies"])
            shown.append(item)
            contents.add(item["oid"])
    for item in items:
        if item["offered"] and item["oid"] not in contents:
            shown.append(item)
            contents.add(item["oid"])
    return sorted(shown, key=lambda item: (item["at"], item["path"]))


def saved_copies(root, item):
    """The copies in selected_figures that are still this drawing. One that is only in the cloud counts."""
    return [copy for copy in item["copies"] if away(root, copy) or holds(copy, item["oid"])]


def forget_pictures(db, store, now):
    """The small pictures of what is no longer offered."""
    first, since = first_times(db), offered_since(now)
    saved = {oid for oid, in db.execute("SELECT oid FROM saved")}
    for small in (store / "pictures").glob("*.png"):
        info = plain(small)
        if info and small.stem not in saved and first.get(small.stem, info.st_mtime) < since:
            drop(small)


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


def by_day(root, store, now):
    """{day: {id: version}} of this folder as it is now."""
    def work(db):
        current, ready = refresh(db, root, store, now)
        return versions(db, root, store, current, now) if ready else {}     # without Git an old figure could pass as new
    return repaired(store, work)


def look(root, store, now=None):
    """{day: [figure, ...]} of this folder as it is now. Empty if it cannot be read, Busy if that can pass in a moment."""
    try:
        return {day: listed(found) for day, found in by_day(Path(root), Path(store), now or time.time()).items()}
    except FAILURES as error:
        if locked(error):
            raise Busy from None
        return {}


def collect(root, store, now, fetch=None):
    """The five-minute check. Returns how many figures of today are new. Never raises. fetch(commands) starts programs
    that may read what is only in iCloud, which this check may not."""
    root = Path(root)
    today = figures.day_of(now)

    def work(db):
        before, missing = {row for row in db.execute("SELECT oid,path FROM seen")}, []
        ready = refresh(db, root, store, now, LOG_SECONDS, missing)[1]
        if missing and fetch:
            room, small = COPY_PROJECT, []
            for size, path in sorted(missing)[:FETCH_FILES]:
                room -= size
                if room >= 0:
                    small.append(str(path))
            fetch([["/bin/cat", *small[first::FETCHERS]] for first in range(min(FETCHERS, len(small)))])
            ready = refresh(db, root, store, now, LOG_SECONDS)[1]
        if not ready:
            return 0
        prune(db, now)
        forget_pictures(db, Path(store), now)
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
    root, store, shown, saved = Path(root), Path(store), [], {}
    for item in (look(root, store) if found is None else found).get(day, []):
        kept = bool(saved_copies(root, item))
        if kept or item["offered"]:                 # of an old day only what is still as it was saved
            shown.append((item, kept))
        if kept:
            saved.setdefault(item["path"], []).append((item["here"], item["at"]))
    return [dict(id=item["id"], name=item["name"], path=item["path"], at=item["at"], origin=item["origin"],
                 state=item["state"], saved=kept,
                 new=not kept and any((item["here"], item["at"]) > other for other in saved.get(item["path"], ())),
                 picture=picture(root, store, item)) for item, kept in shown]


# --- where the bytes of a version are ---

def places(root, store, item):
    """The files on this computer that may hold a version: the original, the private copy and what was saved."""
    return [path for path in (root / item["path"], copy_of(store, item["oid"], item["path"]), *item["copies"])
            if not away(root, path)]


def content(root, store, item, cloud=False):
    """The bytes of a version, from this computer or from Git. With cloud also from a file that is only in the cloud.
    That waits for it, so only what the owner asked for may do it: to save or to open this one figure."""
    for path in places(root, store, item):
        data = read(path, item["oid"])
        if data is not None:
            return data
    waiting = ([] if item["state"] else [root / item["path"]]) + item["copies"]
    for path in waiting if cloud else ():
        if away(root, path):
            with suppress(OSError):         # this brings it back, and quicker than a pack of Git
                data = path.read_bytes()
                if same(data, item["oid"]):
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


def file_of(root, store, item, opening=False):
    """A file that holds this version, made in the store if there is none. To open it, never one of the copies: what
    the person's program writes there would be lost, or would change what was saved."""
    for path in [root / item["path"]] if opening else places(root, store, item):
        if holds(path, item["oid"]):
            return path
    target = store / "open" / item["oid"] / item["name"]
    if not holds(target, item["oid"]):
        data = content(root, store, item, cloud=opening)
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
                found = file_of(root, store, item, opening=True)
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
        source = file_of(root, store, item)
        try:
            if source:
                shrink(source, target)
        finally:
            if not source or not holds(source, item["oid"]):    # only in the cloud, or drawn again meanwhile
                drop(target)
                _asked.discard(target)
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
    for path in (*places(root, store, item), store / "open" / item["oid"] / item["name"]):
        info = plain(path)
        if info and info.st_size <= PLAIN_BYTES and holds(path, item["oid"]):
            return path
        if info and info.st_size > PLAIN_BYTES and path == root / item["path"] and not item["state"]:
            return None
    if sum(path.stat().st_size for path in (store / "open").glob("*/*")) >= OPEN_LIMIT:
        return None
    return file_of(root, store, item)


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
        item = dict(oid=blob(path.read_bytes()), path=path.relative_to(root).as_posix(), name=path.name, at=at,
                    state="", copies=[])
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


def target_name(folder, name, oid):
    """(name to use, whether this drawing is there already). A name that holds anything else is taken: the next number."""
    stem, suffix = os.path.splitext(name)
    there = {alike(other): other for other in os.listdir(folder)}
    for number in range(1, 1000):
        candidate = name if number == 1 else f"{stem}-{number}{suffix}"
        other = there.get(alike(candidate))
        if other is None:
            return candidate, False
        if holds(folder / other, oid):
            return other, True
    raise ValueError("No free file name")


def rights(path, folder=False):
    """The ordinary rights of the person for what is saved into the research folder."""
    if UMASK is not None and os.name != "nt":
        with suppress(OSError):         # some disks have no rights
            os.chmod(path, (0o777 if folder else 0o666) & ~UMASK | (0o700 if folder else 0o600))


def place(temporary, target):
    """Give the written file its name. A file that appeared under it just now is not overwritten."""
    try:
        os.link(temporary, target)
    except OSError:                         # there is such a file, or the disk has no links
        if os.path.lexists(target):
            raise
        os.replace(temporary, target)
    drop(temporary)


def save(root, store, day, keep, drop=()):
    """Copy the ticked drawings into selected_figures/<day>, and take out the copies of those that lost their tick.

    keep and drop are ids of the page. Each stands for one drawing: another one of the same file is not touched. What
    is saved already is not written again, and no name that is taken is used.
    """
    root, store = Path(root), Path(store)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return "Choose a day."
    parent, folder, failed, done, write = root / SELECTED, root / SELECTED / day, 0, 0, {}
    try:
        every = by_day(root, store, time.time()).get(day, {})       # also notes what changed since the page was read
        shown = {item["id"]: item for item in listed(every)}
        with closing(database(store)) as db:
            content_of = {figure_id(oid, path): oid for oid, path in db.execute(
                "SELECT oid,path FROM seen UNION SELECT oid,path FROM history UNION SELECT oid,path FROM saved")}
            content_of.update({ident: item["oid"] for ident, item in every.items()})

            def entry(ident, others):
                """The drawing of this id. Its file can have been moved, renamed or drawn again since the page was read."""
                same = [item for item in shown.values() if item["oid"] == content_of.get(ident) and item["id"] not in others]
                return shown.get(ident) or (same[0] if same else every.get(ident))

            if real_folder(parent) and real_folder(folder):
                for left in folder.glob(".project-monitor-*.tmp"):     # of a Save that was cut off
                    left.unlink(missing_ok=True)
            for item in filter(None, [entry(ident, keep) for ident in drop]):       # first, so that their names are free
                for copy in item["copies"]:
                    try:
                        if away(root, copy):
                            raise OSError("only in the cloud")      # it cannot be compared now, and stays
                        # What the owner changed or put there stays, and is theirs from now on.
                        if read(copy, item["oid"]) is not None and not meta(db, f"own/{day}/{copy.name}"):
                            copy.unlink()
                        with db:
                            db.execute("DELETE FROM saved WHERE day=? AND name=? AND oid=?", (day, copy.name, item["oid"]))
                    except OSError:
                        failed += 1
            for item in [entry(ident, drop) for ident in keep]:
                if item and not saved_copies(root, item):
                    write[item["id"]] = item
                else:
                    done, failed = done + bool(item), failed + (not item)
            names = names_for({item["path"]: item for item in [*shown.values(), *write.values()]}.values())
            for item in sorted(write.values(), key=lambda item: (item["path"], item["at"])):
                temporary = folder / f".project-monitor-{os.getpid()}.tmp"
                try:
                    data = content(root, store, item, cloud=True)
                    if data is None:
                        raise ValueError("Not there any more")
                    for made in (parent, folder):
                        if not real_folder(made):
                            made.mkdir()
                            rights(made, folder=True)
                            with db:
                                meta(db, "made/" + str(made.relative_to(root)), "yes")
                    name, there = target_name(folder, names[item["path"]], item["oid"])
                    # Noted before it is written: after an interruption the file is still known as ours.
                    with db:
                        for other, in db.execute("SELECT name FROM saved WHERE day=?", (day,)).fetchall():
                            if alike(other) == alike(name):         # a copy that is not there any more
                                db.execute("DELETE FROM saved WHERE day=? AND name=?", (day, other))
                        db.execute("INSERT INTO saved VALUES (?,?,?,?)", (day, name, item["path"], item["oid"]))
                        meta(db, f"own/{day}/{name}", "yes" if there else "")
                    if not there:
                        temporary.write_bytes(data)
                        rights(temporary)
                        place(temporary, folder / name)
                    done += 1
                except (OSError, ValueError):
                    failed += 1
                    temporary.unlink(missing_ok=True)
            for made in (folder, parent):
                key = "made/" + str(made.relative_to(root))
                if meta(db, key) and real_folder(made) and not os.listdir(made):
                    made.rmdir()
    except FAILURES as error:
        if isinstance(error, ValueError) and "ordinary folder" in str(error):
            return str(error) + ". Nothing saved."
        return str(Busy()) if locked(error) else "Could not save. Check the free space."
    return (f"{done} saved" if done else "None saved") + (f", {failed} failed" if failed else "")
