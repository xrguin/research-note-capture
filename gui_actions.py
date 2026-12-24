"""Private, explicit desktop actions. The loopback application owns user confirmations."""
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import secrets
import shutil
import re
import sqlite3
import subprocess
import sys
import threading

import conversation_hooks as hooks
import desktop_support as desktop
import folder_mode
import github_sender as sender
import relay_sender as relay
from labpilot.localgit import no_console
from labpilot import notes
from labpilot.engine import encode
from single_user import check_folder, file_identity

HERE = Path(__file__).resolve().parent
INSTALLER = HERE / "install_capture.py"
FIELDS = "alias,root,label,origin,baseline,discussion"
RESERVED_PREFIX = "pm-mac-trial-"
ORIGIN = "https://project-monitor-inbox.xrhek.workers.dev"
LOCK = threading.RLock()
CLIENTS = hooks.CLIENTS


class GuiError(ValueError):
    """Only a few fixed words, without private data, may leave the backend."""


def require(condition, message):
    if not condition:
        raise GuiError(message)


@contextmanager
def index(create=False):
    folder = Path.home() / ".project-monitor-gui"
    path = folder / "selected.sqlite"
    require(folder.resolve() == folder and not path.is_symlink(), "The app folder is not private")
    if create and not folder.exists():
        folder.mkdir(mode=0o700)
    if not folder.exists():
        yield None
        return
    require(folder.is_dir() and desktop.check_owner(folder, private=True),
            "The app folder is not private")
    if create and not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    if not path.exists() or not create and not path.stat().st_size:  # its first save was cut off
        yield None
        return
    require(path.is_file() and path.stat().st_nlink == 1 and desktop.check_owner(path, private=True),
            "The app folder is not private")
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if create:
            db.execute("CREATE TABLE IF NOT EXISTS selected "
                       "(root TEXT PRIMARY KEY, alias TEXT NOT NULL, identity TEXT NOT NULL)")
        yield db


def local_rows():
    with index() as db:
        return {} if db is None else dict(
            (root, (alias, identity)) for root, alias, identity in db.execute(
                "SELECT root,alias,identity FROM selected ORDER BY root"))


def registry_rows():
    with sender.registry_copy() as db:
        if db is None:
            return {}, set(), None
        rows = {r[1]: r for r in db.execute("SELECT " + FIELDS + " FROM projects")}
        exclusive = exclusive_registry(db)
        protected = set(rows) if exclusive else set()
        return rows, protected, sender.sender_id(db)


def exclusive_registry(db):
    return db is not None and (
        relay.table_exists(db, "desktop_basic_job") or db.execute(
            "SELECT 1 FROM projects WHERE lower(alias) LIKE ?", (RESERVED_PREFIX+"%",)).fetchone() is not None)


def identity_root(root):
    root = Path(root)
    require(root.is_absolute() and root.resolve(strict=True) == root and root.is_dir()
            and root != root.parent and root != Path.home().resolve(),
            "Choose the folder itself, not a link")
    require(not (root == HERE or root in HERE.parents or HERE in root.parents),
            "Choose a folder outside the app")
    file_identity(root)
    return root


def exact_root(root):
    root = identity_root(root)
    git_marker = root / ".git"
    require(git_marker.exists() and not git_marker.is_symlink(), "Choose the top folder of a Git project")
    command, env = desktop.git_command()
    result = subprocess.run([*command, "rev-parse", "--show-toplevel"], cwd=root, env=env,
                            executable=command[0], capture_output=True, timeout=10, check=False, **no_console())
    require(result.returncode == 0 and desktop.same_root(result.stdout, root),
            "Choose the top folder of a Git project")
    return root


CLI_FAILURES = {
    "Stopped. Keep the helper checkout and research project separate.": "Choose a folder outside the app",
    "Stopped. Run from a dedicated research project folder.": "Choose the top folder of a Git project",
    "Stopped. Existing capture files found. No new installation.": "This folder already has a helper",
    "Stopped. Git 2.28 or newer is required.": "Git 2.28 or newer is missing",
    "Stopped. Use Python 3.13+ on Windows for a private capture folder.": "Python 3.13 or newer is missing",
    "Stopped. Install pywin32 in this Python for Windows permission checks.": "pywin32 is missing. Run Setup again.",
    "Stopped. Windows private folder permissions could not be verified.": "Use your normal Windows login",
    "Stopped. Expected unlinked Claude rules directories.": "The Claude rules folder is a link",
    "Stopped. Existing Claude capture rule is customized or linked. Review manually.":
        "The Claude rule was changed by hand",
    "Stopped. The instruction file must be a regular, unlinked file.": "The instruction file is a link",
    "Stopped. Shadowed capture rule. Review AGENTS.md and AGENTS.override.md.":
        "AGENTS.override.md hides the capture rule",
    "Stopped. Existing capture rule differs from this version. Review before installing.":
        "The capture rule is from another version",
    "Stopped. Existing custom capture instructions found. Review before installing.":
        "The instruction file has another capture rule",
    "Stopped. Expected regular, unlinked project instructions.": "The instruction file is a link",
    "Stopped. A capture rule exists outside the active instruction file. Review manually.":
        "The capture rule is in another instruction file",
    "Stopped. Missing capture instructions. Review manually.": "The capture rule is missing",
    "Stopped. Missing, edited or duplicate capture rule. Review manually. No files replaced.":
        "The capture rule was changed by hand",
    "Stopped. Expected a regular unlinked file.": "A helper file is a link",
    "Stopped. Project files changed during update.": "The folder changed. Try again.",
    "Stopped. Expected an installed capture helper.": "This folder has no helper",
    "Stopped. Unknown installation.": "The helper is an unknown version",
    "Stopped. Expected an intact, unlinked installation.": "A helper file is missing or changed",
    "Stopped. Local helper edits detected. Nothing replaced.": "The helper was changed by hand",
    "Stopped. Folder identity changed during update": "The folder changed. Try again.",
    "Stopped. Project instructions changed during setup.": "The instruction file changed. Try again.",
    "Missing time zone data for America/Indiana/Indianapolis.": "Python has no time zone data",
    "Review --preview-update and update the installed pause guard first.": "Update the helper first",
    "Hook setup or access stopped. Check the installation, recording state, local Git exclusions and native hook settings.":
        "Check the hook settings of this folder",
    **{f"Stopped. Git tracks {name}.": f"Git tracks {name}" for name in hooks.CONFIG.values()},
    "Setup stopped. Check folder access, Git and SQLite.": "This folder cannot be changed",
    "Sender stopped. Check registration, unique ID and workspace readiness.": "The folder was not registered",
}


def cli(root, *args):
    # Invoke only the trusted distribution, never Python or scripts in a selected folder.
    stages = {
        ("--hooks", "preview"): ("PM-HOOK-PREVIEW", "The hooks cannot be set"),
        ("--hooks", "enable"): ("PM-HOOK-ENABLE", "The hooks were not set"),
        ("--hooks", "disable"): ("PM-HOOK-DISABLE", "The hooks were not removed"),
        ("--preview-update",): ("PM-HELPER-PREVIEW", "The helper cannot be updated"),
        ("--update",): ("PM-HELPER-UPDATE", "The helper was not updated"),
        ("--install",): ("PM-ADD-INSTALL", "The folder was not added"),
        ("--project",): ("PM-ADD-PREVIEW", "This folder cannot be added"),
    }
    code, guidance = stages.get(args[:2], stages.get(args[:1], ("PM-LOCAL-HELPER", "The helper did not work")))
    # UTF-8 mode applies inside isolated Python too, including non-ASCII Windows
    # folder names. The subprocess output stays private to the wrapper.
    cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(INSTALLER), *args]
    try:
        result = subprocess.run(cmd, cwd=root, capture_output=True, encoding="utf-8", timeout=120, **no_console())
    except subprocess.TimeoutExpired:
        raise GuiError(f"{code}: It took too long. Try again.") from None
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise GuiError(f"{code}: The helper did not start") from None
    if result.returncode != 0:
        # The installer emits one known English line for these failures. Any
        # other output, including paths, tracebacks, warnings, or partial
        # matches, falls back to the fixed words of the stage.
        line = result.stderr[:-2] if result.stderr.endswith("\r\n") else result.stderr.removesuffix("\n")
        detail = CLI_FAILURES.get(line, guidance)
        raise GuiError(f"{code}: {detail}")
    return result.stdout


def check_alias(alias):
    notes.slug(alias)
    require(not alias.casefold().startswith(RESERVED_PREFIX) and not notes.CREDENTIAL.search(alias) and not notes.UNSAFE.search(alias),
            "Choose another project ID")


def client_flags(root):
    db_path = root / hooks.DB
    if not db_path.exists() and not db_path.is_symlink():
        return ""
    with hooks.store(root, allow_unbound=True) as db:
        installed = []
        for client in hooks.CONFIG:
            cmd = hooks.configured(db, client)
            if hooks.installed(root, client, cmd, from_timer=True):
                installed.append(client)
        return ",".join(installed)


def suggestions(root):
    """Hints only. Never start an assistant or search for sessions or projects."""
    exact_root(root)
    home = Path.home()
    found = []
    for name, data, app in (("claude", ".claude", None), ("codex", ".codex", "Codex.app"),
                            ("antigravity", ".gemini/antigravity", "Antigravity.app")):
        if (shutil.which(name) or (home / data).is_dir() or (home / ".local/bin" / name).is_file()
                or (app and sys.platform == "darwin" and Path("/Applications", app).is_dir())):
            found.append(name)
    alias = re.sub(r"[^A-Za-z0-9_-]+", "-", root.name).lstrip("-_")[:40] or "Project"
    retained = (root / sender.STATE).is_dir()
    if retained:
        from lifecycle_folder import checked
        profile = root / sender.STATE / "profile.json"
        checked(profile.parent.parent, directory=True)
        checked(profile.parent, directory=True)
        require(checked(profile).st_size <= 512, "The old project data cannot be read")
        with profile.open("rb") as stream:
            config = json.loads(stream.read(513))
        require(isinstance(config, dict) and isinstance(config.get("project"), str),
                "The old project data cannot be read")
        alias = config["project"]
    try:
        check_alias(alias)
    except (GuiError, ValueError):
        alias = ""
    return dict(alias=alias, detected=",".join(found), github=bool(relay.github_fingerprint(root)),
                retained=retained)


def observed_clients(root, clients):
    # Local counts only. Neither old content nor a transcript is needed.
    if not clients:
        return []
    with hooks.store(root) as db:
        return [c for c in clients.split(",")
                if (marker := hooks.configured(db, "setup-start/" + c)) is not None and db.execute(
            "SELECT 1 FROM turns WHERE client=? AND seq>? AND (question IS NOT NULL OR client='antigravity') AND answered>'' LIMIT 1",
            (c, int(marker))).fetchone()]


def pin_for(db):
    paired = relay.paired(db)
    return paired if paired and paired[0] == ORIGIN else None


def require_origin(db, *, connecting=False, during_pairing=False):
    if db is None:
        require(connecting, "Connect this folder first")
        return
    expected = [(encode(relay.destination(ORIGIN, sender.sender_id(db))),)]
    pins = db.execute("SELECT pin FROM destination").fetchall() if relay.table_exists(db, "destination") else []
    rows = db.execute("SELECT id,origin,confirmed FROM relay").fetchall() if relay.table_exists(db, "relay") else []
    require(pins in ([], expected) and (not rows or len(rows) == 1 and rows[0][:2] == (1, ORIGIN)),
            "Connected to another website")
    if rows and rows[0][2] == 0 and not during_pairing:
        raise GuiError("The pairing is not confirmed. Ask an administrator.")
    if connecting and not rows:
        return
    if during_pairing and rows and rows[0][2] == 0:
        return
    require(pin_for(db) is not None, "Connect this folder first")


def connected(db, row):
    paired = pin_for(db)
    return bool(paired and relay.joined(db, row, paired[0], sender.sender_id(db)))


def list_folders():
    """Only metadata about selected and explicitly registered folders."""
    with LOCK:
        try:
            selected = local_rows()
            with sender.registry_copy() as db:
                rows = {} if db is None else {
                    row[1]: row for row in db.execute("SELECT " + FIELDS + " FROM projects")}
                protected = exclusive_registry(db)
                return [folder(db, path, rows.get(path), *selected.get(path, ("", None)), protected=protected)
                        for path in sorted(set(selected) | set(rows), key=str.casefold)]
        except (GuiError, *sender.ERRORS) as exc:
            if isinstance(exc, GuiError):
                raise
            raise GuiError("The folders cannot be read. Try again.") from None


def folder(db, path, row, alias, identity, *, protected):
    """One row of the list. db shows what the sender saved last, also while it runs."""
    root = Path(path)
    item = dict(path=path, name=root.name, alias=row[0] if row else alias, clients="", observed=[], paused=False,
                registered=row is not None, connected=False, stopped=False, chats=False,
                protected=bool(row and protected), issue="", mode="", pending="", modes=[],
                minutes=folder_mode.HOUR, site="", waiting=0, old_text=0, aside=[])
    if item["protected"]:
        item["issue"] = "Another sender manages this folder"
        return item
    try:
        identity_root(root)
        try:
            exact_root(root)
        except (GuiError, *sender.ERRORS):
            item["issue"] = "Git folder not found"
        if identity is not None:
            require(encode(file_identity(root)) == identity, "Folder not found")
        with sender.workspace(root / sender.STATE, lock_timeout=3, allow_unbound=True) as (pub, host):
            bound = check_folder(pub, allow_unbound=True)
            require(bound or identity is not None or not item["issue"], "Folder not found")
            item["paused"] = pub.control("paused") == "yes"
            try:
                item["clients"] = client_flags(root)
            except (OSError, ValueError):
                item["issue"] = item["issue"] or "The settings of an app cannot be read"
            item["observed"] = observed_clients(root, item["clients"])
            if row:
                item["stopped"] = sender.sharing_stopped(pub, sender.sender_id(db), row)
                item["connected"] = connected(db, row)
                if not item["connected"] and not item["issue"]:
                    try:
                        require_origin(db, connecting=True)
                    except GuiError:
                        item["issue"] = "Connected to another website"
            now = folder_mode.Status(pub, db, row)
            now.close(pub)
            item.update(now.shown())
            if not bound:
                item["issue"] = "Update the helper first"
            elif not item["paused"]:
                try:
                    sender.finish_save(pub, host)
                except sender.ERRORS:
                    item["issue"] = item["issue"] or "A note was not saved"
            item["modes"] = ["off"]
            if bound and not item["issue"]:
                item["modes"].append("summary")
                if item["connected"] and row[5] == 1 and item["clients"]:
                    item["modes"].append("chat")
            if now.unchecked:
                item["issue"] = item["issue"] or "A hook is missing. Check the recording apps."
            if (root / hooks.DB).exists():
                with hooks.store(root, allow_unbound=True) as chats:
                    waiting, _, old = now.texts(pub, chats)
                    item.update(waiting=len(waiting), old_text=len(old), aside=set_aside(chats, now.periods))
            if item["mode"] == "chat":
                item.update(chats=True, synced=not item["pending"])
                if item["pending"] and re.fullmatch("[a-f0-9]{24}", row[3]):
                    item["reviewFolder"] = row[3]
    except (GuiError, *sender.ERRORS):
        item["issue"] = "Folder not found" if not root.is_dir() else "Folder cannot be read"
    return item


def set_aside(db, periods):
    """Chats that could not be sent, with enough of the question to recognize each one.

    Text that the privacy filter keeps local is not repeated, because it can hold a password.
    """
    found = []
    for row in (row for stamp in periods for row in relay.chats_set_aside(db, stamp)):
        turn = db.execute("SELECT client,asked,question FROM turns WHERE seq=?", (row["seq"],)).fetchone()
        # A chat whose record is gone can still be kept local, which ends its report on the website.
        client, asked, question = turn or ("", None, "")
        text = "" if row["reason"] == "content_filter" else " ".join((question or "").split())
        found.append(dict(chat=row["seq"], client=client, asked=hooks.instant(asked) if asked else None, reason=row["reason"],
                          text=text if len(text) <= 90 else text[:89] + "…"))
    return found


def decide(root, chat, retry):
    """Only a person decides about a chat that was set aside."""
    require(type(chat) is int and chat > 0, "Choose a chat")
    with sender.workspace(root / sender.STATE, lock_timeout=3) as (pub, host):
        with hooks.store(root) as db, db:
            stamp = next((stamp for stamp in relay.consent_stamps(pub)
                          if any(row["seq"] == chat for row in relay.chats_set_aside(db, stamp))), None)
            require(stamp, "This chat is no longer in the list")
            require(not retry or stamp == hooks.automatic_stamp(pub), "The website no longer takes this chat")
            relay.decide_set_aside(db, stamp, chat, retry=retry)
    return "The next sending tries again" if retry else "The chat stays on this computer"


def same_directory(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def selected_root(root, *, adding=False, revoking=False):
    roots, protected, _ = registry_rows()
    path = str(root)
    require(path not in protected and not any(same_directory(path, r) for r in protected),
            "Another sender manages this folder")
    selected = local_rows()
    require(adding or path in selected or path in roots, "This folder is not in the list")
    root = identity_root(root) if revoking else exact_root(root)
    require(not any(path != r and same_directory(root, r) for r in set(selected) | set(roots)),
            "This folder is already in the list")
    previous = selected.get(path)
    if previous:
        require(encode(file_identity(root)) == previous[1], "This is not the same folder any more")
    elif revoking:
        # Older registry rows do not also have a GUI selection pin. Their
        # installed workspace must bind the root and private state.
        with sender.workspace(root / sender.STATE, lock_timeout=3):
            pass
    return root, roots.get(path), previous


def update_helper(root, *steps):
    flags = ["--claude"] if "claude" in client_flags(root) else []
    for step in steps:
        cli(root, step, *flags)


def prepare(root, clients):
    """Look for a reason against these hooks before anything changes. True: the helper is an old one.

    An agent in Antigravity saves its notes with the helper of the folder, and that of version 23 does not know it.
    """
    old_helper = "antigravity" in clients.split(",") and "antigravity" not in client_flags(root).split(",")
    if old_helper:
        update_helper(root, "--preview-update")
    cli(root, "--hooks", "preview", "--hook-client", clients)
    return old_helper


def activate(root, clients, gone=()):
    """gone: apps that still record, because the caller takes them out next."""
    require(clients in CLIENTS, "Choose at least one app.")
    current = client_flags(root)
    require(not current or set(current.split(",")) - {*gone} <= set(clients.split(",")),
            "Another app still records")
    if prepare(root, clients):
        update_helper(root, "--update")  # first, because a repeat after an end in between finds the hook in place
    cli(root, "--hooks", "enable", "--hook-client", clients)
    actual = client_flags(root)
    require(set(clients.split(",")) <= set(actual.split(",")),
            "The hooks were not set. Try again.")


def change_apps(root, clients):
    """Choose which apps record. The mode stays, so Chat gets a consent for the new apps."""
    require(clients in CLIENTS, "Choose at least one app.")
    gone = [c for c in client_flags(root).split(",") if c and c not in clients.split(",")]
    # If the file of a new app is refused, nothing has changed yet. That of an app that leaves is not asked:
    # it can be tracked by Git or read-only since, and the app can leave all the same.
    prepare(root, clients)
    with folder_mode.look(root) as (now, pub), hooks.store(root, create=True) as chats:
        waiting, aside, _ = now.texts(pub, chats)
        # The website takes chats of the present period only.
        require(not waiting, "Some chats still wait. " + (
            "Use Send now first." if {*waiting.values()} == {hooks.automatic_stamp(pub)}
            and not pub.control(relay.REFUSED + "antigravity") else "Choose Summary first."))
        require(not aside, "Decide about the chats set aside first")
        relay.set_window(pub, "")  # no words are kept until the consent for the new apps is confirmed
    activate(root, clients, gone)  # the new hooks go in before the old ones leave
    if gone:
        cli(root, "--hooks", "disable", "--hook-client", ",".join(gone))
    if now.mode == "chat":
        with sender.registry_copy() as db:
            folder_mode.change(root, db, folder_mode.registered(db, root), "chat")
        folder_mode.announce(root)
    return "Done"


def add(root, alias, clients):
    check_alias(alias)
    require(clients in CLIENTS, "Choose at least one app.")
    root, row, previous = selected_root(root, adding=True)
    require(row is None, "This folder is already in the list")
    if previous:
        require(alias == previous[0], "Keep the old project ID")
    # Reject duplicate aliases before touching local project files.
    roots, _, _ = registry_rows()
    require(str(root) not in roots, "This folder is already in the list")
    others = [(r, p[0]) for r, p in local_rows().items()] + [(r, p[0]) for r, p in roots.items()]
    require(not any(r != str(root) and a.casefold() == alias.casefold() for r, a in others),
            "This project ID is taken")
    identity = encode(file_identity(root))
    if not (root / ".project-monitor").exists():
        flags = ["--claude"] if "claude" in clients else []
        cli(root, "--project", alias, *flags)
        cli(root, "--install", "--project", alias, *flags)
    else:
        from lifecycle_folder import restore
        restore(root, clients)
    require(encode(file_identity(root)) == identity, "This is not the same folder any more")
    # Off comes before the hooks, so nothing is recorded until a person moves the bar.
    with sender.workspace(root / sender.STATE, lock_timeout=3) as (pub, host):
        pub.pause()
        with pub.db:
            pub.db.executemany("DELETE FROM controls WHERE key=?", [(sender.CHOICE,), (sender.SEEN,)])
            folder_mode.remember(folder_mode.Switches(pub.db), "off", folder_mode.HOUR)
    # Keep a successfully installed folder available for recovery if hook activation fails.
    with index(create=True) as db:
        db.execute("INSERT OR IGNORE INTO selected VALUES (?,?,?)",
                   (str(root), alias, identity))
    activate(root, clients)
    return "Added"


def check_connect(db, root, *, during_pairing=False):
    require(not exclusive_registry(db), "Another sender uses this login")
    require_origin(db, connecting=True, during_pairing=during_pairing)
    if db is None:
        return
    row = db.execute("SELECT " + FIELDS + " FROM projects WHERE root=?", (str(root),)).fetchone()
    if row is None:
        return
    with sender.workspace(root / sender.STATE, lock_timeout=3) as (pub, host):
        sender.ready(pub, host, row[2], row[3], allow_paused=True)
        require(folder_mode.Status(pub, db, row).pending != "recording", "Choose Off or Summary first")


def connect(root, row, previous, *, origin, match=False, pairing=None, cancel=None):
    require(type(match) is bool and callable(pairing), "Could not connect")
    require(origin == ORIGIN, "This is another website")
    require(cancel is None or not cancel.is_set(), "Connection cancelled")
    with sender.registry(wait=sender.WAIT) as db:
        check_connect(db, root)
    if row is None:
        require(previous is not None, "Add this folder first")
        # New Connect explicitly grants future detailed summaries so the
        # administrator may choose summary detail; past notes are baselined.
        with sender.registry(create=True, wait=sender.WAIT) as db:
            check_connect(db, root)
            sender.register(db, previous[0], root, True)
    else:
        with sender.registry(wait=sender.WAIT) as db:
            if not connected(db, row):
                # Registered, but never joined. Notes from before this Connect stay on this computer.
                sender.start_afresh(db, root)

    def untold():
        """The website forgets an earlier choice of this folder with every connect."""
        with sender.workspace(root / sender.STATE, lock_timeout=3) as (pub, host):
            chosen = sender.choice(pub)
            if chosen:
                pub.set_control(sender.CHOICE, encode(dict(chosen, site="unsent", asked=0)))
    untold()  # also if this program is ended before the last line
    relay.connect_project(root, origin, join_timer=True, match_github=match, ensure_sender=True,
                          browser_pairing=pairing, cancel=cancel, gui_guard=lambda db: check_connect(db, root, during_pairing=True))
    untold()
    folder_mode.announce(root)
    return "Connected"


def revoke(pub):
    with pub.db:
        for control in (sender.AUTO_GRANT, sender.AUTO_WINDOW, sender.EXTRA_GRANT, sender.CHAT_GRANT):
            pub.db.execute("INSERT OR REPLACE INTO controls VALUES (?, '')", (control,))
        pub.db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)", (sender.CHAT_EPOCH, secrets.token_hex(16)))


def chats(root, grant, clients=None):
    with sender.registry() as db:
        require(db is not None and not exclusive_registry(db), "Connect this folder first")
        row = db.execute("SELECT " + FIELDS + " FROM projects WHERE root=?", (str(root),)).fetchone()
        require(row is not None, "Connect this folder first")
        with sender.workspace(root / sender.STATE, lock_timeout=3, allow_unbound=not grant) as (pub, host):
            sender.sharing_stopped(pub, sender.sender_id(db), row)
            if not grant:
                revoke(pub)
                return "New chats are not sent"
            require_origin(db)
            require(clients in CLIENTS and clients == client_flags(root),
                    "The apps changed. Try again.")
            require(connected(db, row) and row[5] == 1,
                    "Connect this folder first")
            require(not pub.control(sender.CHAT_GRANT), "A single chat still waits")
            identity, installed = relay.auto_identity(pub, host, sender.sender_id(db), row, ORIGIN)
            require(clients == ",".join(installed), "The apps changed. Try again.")
            with pub.db:
                if not (pub.control(sender.AUTO_GRANT) or "").startswith(identity + "/"):
                    pub.db.executemany("INSERT OR REPLACE INTO controls VALUES (?,?)",
                                       [(sender.AUTO_GRANT, identity + "/" + secrets.token_hex(16)),
                                        (sender.AUTO_WINDOW, "")])
                folder_mode.remember(folder_mode.Switches(pub.db), "chat")
            return "Chat waits for the website"


def setup_project(root, *, alias, clients, match, origin, pairing, cancel):
    """Add one exact folder and connect it. It stays off until a person moves the bar."""
    require(type(match) is bool and origin == ORIGIN
            and callable(pairing) and cancel is not None and not cancel.is_set(),
            "Choose the folder again")
    with sender.registry(wait=sender.WAIT) as db:
        check_connect(db, root)
    require(str(root) not in local_rows(), "This folder is already in the list")
    add(root, alias, clients)
    selected, row, previous = selected_root(root)
    require(not row and previous and previous[0] == alias and client_flags(selected) == clients,
            "The folder changed. Try again.")
    return perform("connect", selected, origin=origin, match=match, pairing=pairing, cancel=cancel)


def perform(action, root, **opts):
    """Synchronous per-folder action. The caller must confirm any consent."""
    with LOCK:
        try:
            if action in ("remove","uninstall"):
                from lifecycle import remove
                try:
                    return remove(root,whole=action=="uninstall",**opts)
                except GuiError:
                    raise
                except Exception:
                    raise GuiError("The removal did not finish. Try again.") from None
            if action == "setup":
                return setup_project(root, **opts)
            if action == "add":
                return add(root, opts["alias"], opts["clients"])
            root, row, previous = selected_root(root, revoking=action in (
                "stop_sharing", "unshare", "pause", "stop", "clear_text") or opts.get("mode") == "off")
            if action == "mode":
                if opts["mode"] != "off":
                    with sender.registry_copy() as db:
                        require_origin(db, connecting=True, during_pairing=True)
                return folder_mode.choose(root, opts["mode"], opts.get("waiting"))
            if action == "interval":
                return folder_mode.set_interval(root, opts["minutes"])
            if action == "send_now":
                return folder_mode.send_now(root)
            if action == "clear_text":
                return folder_mode.clear_text(root, opts["count"])
            if action == "apps":
                return change_apps(root, opts["clients"])
            if action == "connect":
                return connect(root, row, previous, **opts)
            if action in ("share", "unshare"):
                return chats(root, action == "share", opts.get("clients"))
            if action in ("retry_chat", "keep_chat"):
                return decide(root, opts.get("chat"), action == "retry_chat")
            if action in ("stop_sharing", "resume_sharing"):
                result = sender.sharing(root, "stop" if action == "stop_sharing" else "resume",
                                        registry_check=require_origin if action == "resume_sharing" else None)
                require(not result.get("approval_required"),
                        "Notes are still not sent")
                return "Nothing is sent" if action == "stop_sharing" else "Notes are sent"
            if action in ("pause", "resume"):
                with sender.registry() as db:
                    if action == "resume" and row:
                        require_origin(db)
                    with sender.workspace(root / sender.STATE, lock_timeout=3,
                                          allow_unbound=action == "pause") as (pub, host):
                        pub.pause(action == "pause")
                return "Recording is off" if action == "pause" else "Recording is on"
            if action == "stop":
                cli(root, "--hooks", "disable")
                with sender.workspace(root / sender.STATE, lock_timeout=3, allow_unbound=True) as (pub, host):
                    revoke(pub)
                return "The apps no longer record"
            if action == "start":
                with sender.registry() as db:
                    if row:
                        require_origin(db)
                    activate(root, opts["clients"])
                return "The apps can record"
            if action == "update":
                update_helper(root, "--preview-update", "--update")
                return "Helper updated"
            if action == "forget":
                require(row is None and previous is not None and not client_flags(root),
                        "This folder is still in use")
                import cleanup_history
                cleanup_history.remember(root)
                with index() as db:
                    db.execute("DELETE FROM selected WHERE root=?", (str(root),))
                return "Removed from the list"
            raise GuiError("Unknown action")
        except GuiError:
            raise
        except folder_mode.Refused as exc:
            raise GuiError(str(exc)) from None
        except relay.DesktopSenderConflict:
            raise GuiError("Another background job is in the way") from None
        except relay.BrowserPairingUnconfirmed:
            raise GuiError("The pairing is not confirmed. Ask an administrator.") from None
        except (SystemExit, *sender.ERRORS):
            if action == "connect":
                if opts.get("cancel") is not None and opts["cancel"].is_set():
                    raise GuiError("Connection cancelled") from None
                raise GuiError("Could not connect. Try again.") from None
            raise GuiError("That did not work. Try again.") from None
