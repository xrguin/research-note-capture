"""One explicitly invoked sender for all enrolled projects under a local user account."""
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import sys
import subprocess
import time

import codex_note
from labpilot import notes
from labpilot.engine import encode, identity
from labpilot.note_transport import Inbox, DeliveryError, blob_id
from single_user import check_folder, workspace

ORIGIN = "github-inbox-v1"
REGISTRATION = ORIGIN + "/registration"
EXTRA_GRANT = "archive/v1/attachment"
CHAT_GRANT = "archive/v1/approved"
CHAT_EPOCH = "archive/v1/registration"
AUTO_GRANT = "archive/v2/local-consent"
AUTO_WINDOW = "archive/v2/active-window"
STAMPS = "archive/v2/stamps"  # a consent, and the stamp of each period in which the website allowed its chats
CHOICE = "choice/v1"  # what this computer chose for the folder, and whether the website knows it
SEEN = "website/v1"  # whether the website lets the folder send, and its interval
FIELDS = ("method", "evidence", "limits", "finding", "next", "decision")
DISCUSSION = ("question", "idea")
STATE = Path(".project-monitor/.research-notes")
ERRORS = (OSError, ValueError, KeyError, TypeError, RuntimeError, sqlite3.Error, subprocess.SubprocessError)
WAIT = 30  # seconds that a person's choice and the next page of a pass wait for the registry


class SenderBusy(sqlite3.OperationalError):
    """Another program works with the registry. Nothing was changed."""


def registry_path(create=False):
    folder = Path.home() / ".project-monitor-sender"
    path = folder / "registry.sqlite"
    if folder.resolve() != folder or path.is_symlink():
        raise ValueError("Unsafe registry path")
    if create:
        folder.mkdir(mode=0o700, exist_ok=True)
    if not folder.exists():
        return None
    from desktop_support import check_owner
    if not folder.is_dir() or not check_owner(folder, private=True):
        raise ValueError("Insecure sender registry")
    if not path.exists() or not create and not path.stat().st_size:  # its first save was cut off
        if not create:
            return None
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    if not path.is_file() or path.stat().st_nlink != 1 or not check_owner(path, private=True):
        raise ValueError("Unsafe registry file")
    return path


@contextmanager
def registry(create=False, wait=0):
    """Serialize registrations, removals and sends, including across processes."""
    path = registry_path(create)
    if path is None:
        yield None
        return
    with closing(sqlite3.connect(path, timeout=wait)) as db, db:
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if str(exc) != "database is locked":
                raise
            raise SenderBusy("Sender busy") from None
        # The window looks into this file at any time. A save waits for such a short look.
        db.execute("PRAGMA busy_timeout=5000")
        if create:
            db.execute("CREATE TABLE IF NOT EXISTS sender(id TEXT PRIMARY KEY)")
            if db.execute("SELECT COUNT(*) FROM sender").fetchone() == (0,):
                db.execute("INSERT INTO sender VALUES (?)", (secrets.token_hex(12),))
            db.execute("""CREATE TABLE IF NOT EXISTS projects(
                alias TEXT PRIMARY KEY COLLATE NOCASE, root TEXT UNIQUE NOT NULL,
                label TEXT NOT NULL, origin TEXT UNIQUE NOT NULL, baseline TEXT NOT NULL,
                discussion INTEGER NOT NULL CHECK(discussion IN (0,1)))""")
        yield db


@contextmanager
def registry_copy():
    """What the registry held after its last save, also while a sending pass works with it. For looking only."""
    path = registry_path()
    if path is None:
        yield None
        return
    with closing(sqlite3.connect(":memory:")) as copy:
        with closing(sqlite3.connect(path, timeout=5)) as db:
            db.backup(copy)
        yield copy


def sender_id(db):
    (value,), = db.execute("SELECT id FROM sender").fetchall()
    if not re.fullmatch("[0-9a-f]{24}", value):
        raise ValueError("Invalid sender ID")
    return value


def available(db, alias, root):
    notes.slug(alias)
    if notes.CREDENTIAL.search(alias) or notes.UNSAFE.search(alias):
        raise ValueError("Unsafe project ID")
    rows = db.execute("SELECT alias,root FROM projects WHERE alias=? OR root=?",
                      (alias, str(root))).fetchall()
    if rows and rows != [(alias, str(root))]:
        raise ValueError("Project ID or folder already registered elsewhere")
    return bool(rows)


def check_identity(pub, label, origin):
    if (pub.project != label or pub.control(ORIGIN) != origin or
            not re.fullmatch("[0-9a-f]{24}", origin)):
        raise ValueError("Registration changed")


def ready(pub, host, label, origin, *, allow_unbound=False, allow_paused=False):
    """allow_paused is for a folder that is off: it can be connected, and it can send its last chats."""
    if allow_paused and pub.control("paused") == "yes":
        check_folder(pub, allow_unbound=allow_unbound)
        if pub.control(codex_note.ENROLLMENT) != "enabled":
            raise ValueError("Workspace unavailable")
    else:
        codex_note._ready(pub, host, allow_unbound=allow_unbound)
    host.require(pub.author)
    check_identity(pub, label, origin)


def joinable(pub, host, account, row):
    """A folder can be connected while it sends and while it is off, but not while only its sharing is stopped."""
    ready(pub, host, row[2], row[3], allow_paused=True)
    if sharing_stopped(pub, account, row) and pub.control("paused") != "yes":
        raise ValueError("Sharing stopped")


def choice(pub):
    """The mode and the interval that a person chose on this computer, or None in a folder from an earlier version."""
    saved = pub.control(CHOICE)
    return json.loads(saved) if saved else None


def finish_save(pub, host):
    """Finish a note whose program was ended while it saved. An entry that still waits afterwards is an error."""
    cut = {slot for slot, in pub.db.execute("SELECT slot FROM queue WHERE accepted=0")}
    if cut:
        # The caller holds the folder lock, so only a computer that lost power can have left these behind.
        for name in ("index.lock", "HEAD.lock", "refs/heads/main.lock"):
            lock = pub.repo.path / name
            if lock.exists() and abs(time.time() - lock.stat().st_mtime) > 60:
                lock.unlink()
        now = codex_note._now()
        pub.sync(now)
        host.collect(pub.repo, now)
        pub.reconcile(host)
        if pub.pending():
            raise ValueError("Unfinished entry")
    # The note helper writes the reference last. Without it a note is never sent, and never updated again.
    saved = pub.db.execute("SELECT slot,max(rev) FROM queue WHERE accepted=1 GROUP BY slot").fetchall()
    for slot, rev in saved:
        if (codex_note.REF.fullmatch(f"{slot}/r{rev}") and not pub.control(slot)
                and (slot in cut or pub.control("codex/" + slot) is None)):
            pub.set_control("codex/" + slot, str(rev))


def registration(account, alias, discussion, stopped):
    # Retain the original active encoding. Older senders reject a stopped registration.
    return encode([account, alias, discussion] + (["stopped"] if stopped else []))


def sharing_stopped(pub, account, row):
    alias, _, label, origin, _, discussion = row
    check_identity(pub, label, origin)
    mark = pub.control(REGISTRATION)
    if discussion in (0, 1):
        for stopped in (False, True):
            if mark == registration(account, alias, discussion, stopped):
                return stopped
    raise ValueError("Registration changed")


def sharing(root, action, include_pending=False, *, registry_check=None):
    """Local only. Serialize with the sender and change one exact folder."""
    if action not in ("stop", "resume", "status") or (include_pending and action != "resume"):
        raise ValueError("Invalid sharing action")
    with registry() as db:
        if db is None:
            raise ValueError("Unregistered folder")
        if registry_check is not None:
            registry_check(db)
        account = sender_id(db)
        row = db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects WHERE root=?",
                         (str(root),)).fetchone()
        if not row:
            raise ValueError("Unregistered folder")
        alias, _, label, origin, encoded, discussion = row
        with workspace(root / STATE, lock_timeout=5, allow_unbound=action != "resume") as (pub, host):
            stopped = sharing_stopped(pub, account, row)
            if action == "stop" and not stopped:
                pub.set_control(AUTO_GRANT, "")
                pub.set_control(AUTO_WINDOW, "")
                pub.set_control(EXTRA_GRANT, "")
                pub.set_control(CHAT_GRANT, "")
                pub.set_control(CHAT_EPOCH, secrets.token_hex(16))
                pub.set_control(REGISTRATION, registration(account, alias, discussion, True))
            elif action == "resume" and stopped:
                ready(pub, host, label, origin)
                baseline = json.loads(encoded)
                if not isinstance(baseline, dict):
                    raise ValueError("Invalid enrollment")
                pending = 0
                for slot, rev in slots(pub):
                    if change(pub, host, (account, alias, origin), baseline, slot, rev, discussion):
                        pending += 1
                if pending and not include_pending:
                    return dict(project=alias, sharing_stopped=True, pending=pending, approval_required=True)
                pub.set_control(REGISTRATION, registration(account, alias, discussion, False))
            return dict(project=alias, sharing_stopped=sharing_stopped(pub, account, row),
                        recording_paused=pub.control("paused") == "yes")


def slots(pub):
    for key, rev in pub.db.execute("SELECT key,value FROM controls WHERE key GLOB 'codex/*' ORDER BY key"):
        slot = key.removeprefix("codex/")
        if not codex_note.REF.fullmatch(f"{slot}/r{rev}"):
            raise ValueError("Invalid note reference")
        yield slot, int(rev)


def current(pub, host, slot, revision, discussion=False):
    day, entry = slot.split("/")
    key = pub.author, pub.project, notes.day_key(day), entry
    row = host._record(key)
    if (pub.control(slot) == "excluded" and row and row[0] is None
            and row[2] and row[1] == revision + 1):
        return row[1], None
    draft, _ = codex_note._previous(pub, host, day, entry, revision)
    data = notes.parse_draft(draft)
    saved = json.loads(row[0])
    if (identity(saved) != key or saved["revision"] != revision
            or any(saved[k] != value for k, value in data.items())):
        raise ValueError("Draft differs from accepted record")
    keys = DISCUSSION + FIELDS if discussion else FIELDS
    return revision, {k: data[k] for k in keys}


def fingerprint(fields):
    return hashlib.sha256(encode(fields).encode()).hexdigest()


def present_notes(pub, host):
    """The baseline of a connection. Of the notes that exist now, only later changes are sent."""
    finish_save(pub, host)
    return encode({slot: [rev, fingerprint(current(pub, host, slot, rev)[1])] for slot, rev in slots(pub)})


def start_afresh(db, root):
    """Notes from before a first connection stay on this computer, also after an attempt that was cancelled."""
    with workspace(root / STATE, lock_timeout=3) as (pub, host):
        db.execute("UPDATE projects SET baseline=? WHERE root=?", (present_notes(pub, host), str(root)))


def register(db, alias, root, discussion=False):
    existing = available(db, alias, root)
    with workspace(root / STATE, lock_timeout=3) as (pub, host):
        paused = pub.control("paused") == "yes"
        if not paused:
            codex_note._ready(pub, host)
        if existing:
            label, origin, mode = db.execute("SELECT label,origin,discussion FROM projects WHERE alias=?",
                                             (alias,)).fetchone()
            if mode != discussion:
                raise ValueError("Unregister before changing the sharing mode")
            ready(pub, host, label, origin, allow_paused=True)
            return
        # Enrollment never backfills existing research. Re-enrolling is forward-only too.
        baseline = present_notes(pub, host)
        origin = pub.control(ORIGIN)
        if origin is None:
            origin = secrets.token_hex(12)  # A public namespace, never a credential.
            pub.set_control(ORIGIN, origin)
        ready(pub, host, pub.project, origin, allow_paused=True)
        previous = pub.control(REGISTRATION)
        stopped = paused  # a folder that is off stays off when it is connected
        if previous is not None:
            prior = json.loads(previous)
            if not isinstance(prior, list) or len(prior) not in (3, 4) or prior[3:] not in ([], ["stopped"]):
                raise ValueError("Invalid earlier registration")
            stopped = stopped or len(prior) == 4
        pub.set_control(AUTO_GRANT, "")
        pub.set_control(AUTO_WINDOW, "")
        pub.set_control(EXTRA_GRANT, "")
        pub.set_control(CHAT_GRANT, "")
        pub.set_control(CHAT_EPOCH, secrets.token_hex(16))
        pub.set_control(REGISTRATION, registration(sender_id(db), alias, int(discussion), stopped))
        db.execute("INSERT INTO projects VALUES (?,?,?,?,?,?)",
                   (alias, str(root), pub.project, origin, baseline, int(discussion)))


def verify_legacy_folder(db, root, pub):
    row = None if db is None else db.execute(
        "SELECT alias,root,label,origin,baseline,discussion FROM projects WHERE root=?", (str(root),)).fetchone()
    if row:
        sharing_stopped(pub, sender_id(db), row)
    elif pub.control(REGISTRATION) is not None:
        raise ValueError("Cannot verify the previous folder registration")


def unregister(root):
    with registry() as db:
        if db is None:
            raise ValueError("This folder is not registered")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='timer_projects'").fetchone():
            db.execute("DELETE FROM timer_projects WHERE workspace IN (SELECT origin FROM projects WHERE root=?)",
                       (str(root),))
        if db.execute("DELETE FROM projects WHERE root=?", (str(root),)).rowcount != 1:
            raise ValueError("This folder is not registered")


def change(pub, host, prefix, baseline, slot, rev, discussion, standard_only=False):
    # Even a later correction must not expose a pre-enrollment question or discussion.
    account, alias, origin = prefix
    key = f"{ORIGIN}/{account}/{alias}/{slot}"
    limited = pub.control(key + "/standard")
    if limited not in (None, "1"):
        raise ValueError("Invalid sharing limit")
    number, fields = current(pub, host, slot, rev, discussion and slot not in baseline and not limited)
    mark = pub.control(key)
    signature = fingerprint(fields)
    first, initial = baseline.get(slot, (0, None))
    if mark is None:
        if fields is None or initial == signature:
            return None
    else:
        receipt = json.loads(mark)
        if (not isinstance(receipt, list) or len(receipt) != 4 or type(receipt[0]) is not int
                or not 1 <= receipt[0] <= number or receipt[3] not in ("pending", "verified")
                or not re.fullmatch("[a-f0-9]{64}", receipt[1])
                or not re.fullmatch("[a-f0-9]{40}", receipt[2])):
            raise ValueError("Invalid sender receipt")
        if receipt[0] <= first and initial == signature:
            return None
        if receipt[0] == number and receipt[1] != signature:
            raise ValueError("Conflicting local revision")
        if receipt[3] == "verified" and receipt[1] == signature:
            return None
    if standard_only and fields is not None and "question" in fields:
        if mark is not None and receipt[0] == number:
            # A pending wider upload cannot be retried with different bytes at the same path.
            raise ValueError("Resolve the earlier unconfirmed discussion upload")
        fields = {k: fields[k] for k in FIELDS}
        signature = fingerprint(fields)
    ref = f"{slot}/r{number}"
    obj = dict(project=alias, reference=ref, operation="withdraw" if fields is None else "note")
    if fields is not None:
        obj["fields"] = fields
    raw = (encode(obj) + "\n").encode()
    return key, f"incoming/v1/{account}/{alias}/{origin}/{ref}.json", raw, [number, signature, blob_id(raw)]


def process(account, row, inbox, *, standard_only=False, source_for=None, allow_paused=False):
    """Upload the notes that wait. Only short looks lock the folder, so its hooks and notes go on meanwhile."""
    alias, folder, label, origin, encoded, discussion = row
    prefix = account, alias, origin
    baseline = json.loads(encoded)
    if not isinstance(baseline, dict):
        raise ValueError("Invalid enrollment")
    result = dict(pending=0, verified=0, blocked=0, discussion=bool(discussion))
    items = []
    with workspace(Path(folder) / STATE, lock_timeout=3, allow_unbound=inbox is None) as (pub, host):
        if sharing_stopped(pub, account, row):
            result["sharing_stopped"] = True
            if inbox is not None:
                return {"sharing_stopped": True}
        ready(pub, host, label, origin, allow_unbound=inbox is None, allow_paused=allow_paused)
        if not check_folder(pub, allow_unbound=inbox is None):
            result["update_required"] = True
        for slot, rev in list(slots(pub)):
            try:
                item = change(pub, host, prefix, baseline, slot, rev, discussion, standard_only)
            except ERRORS:
                result["blocked"] += 1
                continue
            if item is not None:
                result["pending"] += 1
                items.append((slot, rev, item))
    if inbox is None:
        return result
    for slot, rev, item in items:
        key, path, raw, mark = item

        def look(step=None):
            """The folder still allows this upload, and the note is the one that was read. Then take the step."""
            with workspace(Path(folder) / STATE, lock_timeout=3) as (pub, host):
                ready(pub, host, label, origin, allow_paused=allow_paused)
                if (sharing_stopped(pub, account, row) or
                        change(pub, host, prefix, baseline, slot, rev, discussion, standard_only) != item):
                    raise ValueError("Stale note")
                return step(pub) if step else None

        def dispatch(pub):
            # Persist uncertainty before dispatch so even a lost reply can be reconciled.
            if standard_only:
                # Do not expand an already-dispatched investigation on a later settings change.
                pub.set_control(key + "/standard", "1")
            pub.set_control(key, encode(mark + ["pending"]))

        try:
            # The optional relay envelope never changes the GitHub bytes or their receipt.
            options = {}
            if source_for and not standard_only and discussion and slot not in baseline:
                if "question" in json.loads(raw).get("fields", {}):
                    source = source_for(look, slot, rev)
                    if source:
                        options["source"] = source
            if inbox.deliver(path, raw, look, lambda: look(dispatch), **options) != mark[2]:
                raise DeliveryError("Unconfirmed transfer")
            look(lambda pub: pub.set_control(key, encode(mark + ["verified"])))
            result["verified"] += 1
            result["pending"] -= 1
        except ERRORS:
            result["unconfirmed"] = True
            break
    return result


def run(inbox=None):
    results = {}
    with registry() as db:
        if db is not None:
            account = sender_id(db)
            if inbox is not None:
                # Bind before any dispatch. A replacement settings file cannot reroute this registry.
                pin = encode(inbox.destination)
                db.execute("CREATE TABLE IF NOT EXISTS destination (id INTEGER PRIMARY KEY, pin TEXT NOT NULL)")
                db.execute("INSERT OR IGNORE INTO destination VALUES (1,?)", (pin,))
                if db.execute("SELECT pin FROM destination").fetchall() != [(pin,)]:
                    raise DeliveryError("Private inbox changed")
                db.commit()
                db.execute("BEGIN IMMEDIATE")
                if sender_id(db) != account or db.execute("SELECT pin FROM destination").fetchall() != [(pin,)]:
                    raise DeliveryError("Sender registration changed")
            for row in db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects ORDER BY alias"):
                alias = notes.slug(row[0])
                try:
                    results[alias] = process(account, row, inbox)
                except ERRORS:
                    results[alias] = {"unavailable": True}
    return results


def private_destination():
    """Only non-secret repository pins, provisioned separately outside the checkout."""
    folder = Path.home() / ".project-monitor-sender"
    path = folder / "inbox.json"
    if (os.name != "posix" or path.resolve() != path or not path.is_file()
            or path.stat().st_nlink != 1 or path.stat().st_size > 1024
            or any(p.stat().st_uid != os.getuid() or p.stat().st_mode & 0o077 for p in (folder, path))):
        raise DeliveryError("Expected a private inbox settings file")
    obj = json.loads(path.read_bytes(), object_pairs_hook=codex_note._unique)
    if not isinstance(obj, dict) or set(obj) != {"repository", "repository_id", "owner_id"}:
        raise DeliveryError("Invalid private inbox settings")
    return obj["repository"], obj["repository_id"], obj["owner_id"]


def send_once():
    # Lazy so idle/blocked runs never read an external token. No argv, files or environment secrets.
    token = None

    def provider():
        nonlocal token
        if token is None:
            if not stat.S_ISFIFO(os.fstat(sys.stdin.buffer.fileno()).st_mode):
                raise DeliveryError("Expected a protected provider pipe")
            token = sys.stdin.buffer.readline(4098).decode("ascii").rstrip("\r\n")
        return token

    return run(Inbox(provider, destination=private_destination()))
