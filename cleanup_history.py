"""Read-only local history review and identities for explicitly retained projects."""
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile

import conversation_hooks as hooks
from codex_note import _unique
from github_sender import STATE, EXTRA_GRANT
from labpilot import notes
from labpilot.engine import encode
from lifecycle_folder import checked
from single_user import file_identity, folder_binding, FOLDER_BINDING


def require(ok):
    if not ok:
        raise ValueError("Cannot verify the local Project Monitor history. Refresh and retry.")


def root_id(root):
    require(isinstance(root, Path) and root != root.parent and root != Path.home())
    checked(root, directory=True)
    return file_identity(root)


CONTROLS = "key value"
QUEUE = "path slot rev recorded fingerprint payload sha accepted"
TURNS = "seq client chat epoch turn asked question answered reply"
HOST = {"controls": CONTROLS, "records": "key body rev manual summary_rev",
        "receipts": "repo path sha", "changes": "due key", "reports": "day revision content sha preview updated"}


@contextmanager
def database(path, tables, scope):
    original = checked(path)
    # Supported stores use SQLite rollback journals. Never open a WAL database,
    # which may need to create a shared-memory file even for a reader.
    def idle():
        require(not any(os.path.lexists(str(path) + s) for s in ("-wal", "-shm", "-journal")))
    idle()
    with path.open("rb") as stream:
        header = stream.read(20)
    require(header[:16] == b"SQLite format 3\x00" and header[18:] == b"\x01\x01")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        actual = dict(db.execute("SELECT name,type FROM sqlite_master WHERE type != 'index' AND name NOT GLOB 'sqlite_*'"))
        require(actual == dict.fromkeys(tables, "table"))
        for name, columns in tables.items():
            require([r[1] for r in db.execute("PRAGMA table_info(" + name + ")")] == columns.split())
        require(db.execute("SELECT value FROM controls WHERE key='scope'").fetchall() == [(scope,)])
        yield db
        require(os.path.samestat(original, checked(path)))
    idle()


def add(stamp, value):
    stamp.update(encode(value).encode() + b"\n")


def inspect_root(root, result, stamp, pending):
    add(stamp, root_id(root))
    state = root / STATE
    checked(state.parent, directory=True, private=True)
    checked(state, directory=True)
    profile = state / "profile.json"
    checked(profile)
    config = json.loads(profile.read_bytes(), object_pairs_hook=_unique)
    require(isinstance(config, dict) and set(config) == {"author", "project"})
    author, project = notes.slug(config["author"]), notes.slug(config["project"])
    repo = str(state / "entries.git")
    binding = folder_binding(state)
    add(stamp, binding)
    slots = {}
    with database(state / "publisher.sqlite", {"controls": CONTROLS, "queue": QUEUE},
                  encode([author, project, str(state), repo])) as db:
        require(db.execute("SELECT value FROM controls WHERE key=?", (FOLDER_BINDING,)).fetchall() == [(binding,)])
        attachment=db.execute("SELECT value FROM controls WHERE key=?",(EXTRA_GRANT,)).fetchone()
        if attachment and attachment[0]:
            result["pending"]+=1
            add(pending,[str(root),attachment[0]])
        for row in db.execute("SELECT * FROM queue ORDER BY slot,rev"):
            add(stamp, row)
            slots.setdefault(row[1], set()).add(row[4])
            result["versions"] += 1
    host_scope = encode([[[repo, author, project]], [author], str(state / "digests.git")])
    with database(state / "host.sqlite", HOST, host_scope) as db:
        for table in ("records", "reports"):
            for row in db.execute("SELECT * FROM " + table + " ORDER BY 1"):
                add(stamp, row)
    history = root / hooks.DB
    add(stamp, os.path.lexists(history))
    if os.path.lexists(history):
        checked(history, private=True)
        with database(history, {"controls": CONTROLS, "turns": TURNS},
                      encode(["local-hooks-v1", str(root)])) as db:
            require(hooks.configured(db, FOLDER_BINDING) == hooks.fingerprint(file_identity(history)))
            for row in db.execute("SELECT * FROM turns ORDER BY seq"):
                add(stamp, row)
                result["turns"] += 1
    outbox = state / ".lab-notes/outbox"
    checked(outbox.parent, directory=True)
    checked(outbox, directory=True)
    for day in sorted(outbox.iterdir()):
        checked(day, directory=True)
        notes.day_key(day.name)
        for draft in sorted(day.iterdir()):
            require(draft.suffix == ".md")
            checked(draft)
            contents = notes.read_draft(state, day.name, draft.stem)
            slot = day.name + "/" + draft.stem
            fingerprint = hashlib.sha256(contents.encode()).hexdigest()
            add(stamp, [slot, fingerprint])
            result["drafts"] += 1
            result["unverified"] += int(fingerprint not in slots.setdefault(slot, set()))
    result["summaries"] += len(slots)


def preview(roots):
    """Count versions and turns conservatively, plus drafts with distinct contents."""
    result = dict(folders=0, turns=0, summaries=0, versions=0, drafts=0, pending=0, unverified=0)
    stamp = hashlib.sha256()
    pending = hashlib.sha256()
    try:
        roots = sorted(roots)
        require(len(set(roots)) == len(roots))
        for root in roots:
            inspect_root(root, result, stamp, pending)
        result["folders"] = len(roots)
        result["unverified"] += result["turns"] + result["versions"] + result["pending"]
        return dict(result, stamp=stamp.hexdigest(),pending_stamp=pending.hexdigest())
    except (OSError, ValueError, TypeError, RuntimeError, sqlite3.Error):
        raise ValueError("Local history could not be verified. Refresh before uninstalling.") from None


def ledger_path():
    return Path.home() / ".project-monitor-gui/retained.json"


def load(path):
    if not os.path.lexists(path.parent):
        return {}
    checked(path.parent, directory=True, private=True)
    if not os.path.lexists(path):
        return {}
    info = checked(path, private=True)
    with path.open("rb") as stream:
        require(os.path.samestat(info, os.fstat(stream.fileno())))
        rows = json.load(stream, object_pairs_hook=_unique)
    require(isinstance(rows, dict) and set(rows) == {"format", "folders"} and rows["format"] == "retained-v1")
    folders = rows["folders"]
    require(isinstance(folders, dict))
    for name, identity in folders.items():
        require(Path(name).is_absolute() and isinstance(identity,list) and len(identity)==3 and
                identity[0]==os.path.normcase(name) and all(type(i) is int for i in identity[1:]))
    return folders


def retained():
    path = ledger_path()
    lock = path.parent / ".retained-updating"
    require(not os.path.lexists(lock))
    rows=load(path)
    roots = [Path(name) for name in sorted(rows)]
    for root in roots:
        require(os.path.lexists(root) and root_id(root)==rows[str(root)])
    require(not os.path.lexists(lock))
    return roots


def update(root, keep):
    path = ledger_path()
    identity = root_id(root)
    if not keep and not os.path.lexists(path.parent):
        return
    path.parent.mkdir(mode=0o700, exist_ok=True)
    checked(path.parent, directory=True, private=True)
    # Atomic mkdir serializes writers on each supported filesystem. A crashed
    # writer leaves an explicit recovery marker instead of losing a registration.
    lock = path.parent / ".retained-updating"
    lock.mkdir(mode=0o700)
    try:
        rows = load(path)
        require(rows.get(str(root),identity)==identity)
        if keep == (str(root) in rows):
            return
        if keep:
            rows[str(root)] = identity
        else:
            del rows[str(root)]
        if not rows:
            path.unlink()
            return
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".retained-", delete=False) as tmp:
            temp = Path(tmp.name)
            try:
                tmp.write(encode({"format": "retained-v1", "folders": rows}).encode())
                tmp.flush()
                os.fsync(tmp.fileno())
            except BaseException:
                tmp.close()
                temp.unlink()
                raise
        try:
            checked(temp, private=True)
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    finally:
        lock.rmdir()


def remember(root):
    update(root, True)


def forget(root):
    update(root, False)
