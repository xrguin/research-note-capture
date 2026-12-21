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
CLIENTS = ("codex", "claude", "claude,codex")


class GuiError(ValueError):
    """Only fixed, privacy-safe instructions may leave the backend."""


def require(condition, message):
    if not condition:
        raise GuiError(message)


@contextmanager
def index(create=False):
    folder = Path.home() / ".project-monitor-gui"
    path = folder / "selected.sqlite"
    require(folder.resolve() == folder and not path.is_symlink(), "Private folder index is unsafe.")
    if create and not folder.exists():
        folder.mkdir(mode=0o700)
    if not folder.exists():
        yield None
        return
    require(folder.is_dir() and desktop.check_owner(folder, private=True),
            "Private folder index permissions need attention.")
    if create and not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    if not path.exists():
        yield None
        return
    require(path.is_file() and path.stat().st_nlink == 1 and desktop.check_owner(path, private=True),
            "Private folder index permissions need attention.")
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
    with sender.registry() as db:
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
            "Choose the exact existing research folder without links.")
    require(not (root == HERE or root in HERE.parents or HERE in root.parents),
            "Choose a research folder separate from the desktop application.")
    file_identity(root)
    return root


def exact_root(root):
    root = identity_root(root)
    git_marker = root / ".git"
    require(git_marker.exists() and not git_marker.is_symlink(), "Choose the exact Git project root.")
    command, env = desktop.git_command()
    result = subprocess.run([*command, "rev-parse", "--show-toplevel"], cwd=root, env=env,
                            executable=command[0], capture_output=True, timeout=10, check=False, **no_console())
    require(result.returncode == 0 and desktop.same_root(result.stdout, root),
            "Choose the exact Git project root.")
    return root


CLI_FAILURES = {
    "Stopped. Keep the helper checkout and research project separate.":
        "Select the exact research folder, separate from the Project Monitor checkout.",
    "Stopped. Run from a dedicated research project folder.":
        "Select the exact Git research folder and retry.",
    "Stopped. Existing capture files found. No new installation.":
        "Review the existing capture files in the selected folder. Use Manage → Update helper for a verified existing installation.",
    "Stopped. Git 2.28 or newer is required.":
        "Check that Git 2.28 or newer is installed and available to the approved Python environment.",
    "Stopped. Use Python 3.13+ on Windows for a private capture folder.":
        "Run Setup with the approved Windows Python 3.13 or newer environment.",
    "Stopped. Install pywin32 in this Python for Windows permission checks.":
        "Check that pywin32 is available in the approved Windows Python environment and rerun Setup with that interpreter.",
    "Stopped. Windows private folder permissions could not be verified.":
        "Windows could not verify the private capture folder permissions. Use your normal Windows login and review the selected folder's ownership and permissions before retrying.",
    "Stopped. Expected unlinked Claude rules directories.":
        "Review the existing project-local Claude Code rules directories for links and access conflicts.",
    "Stopped. Existing Claude capture rule is customized or linked. Review manually.":
        "Review the existing Claude Code capture rule before retrying.",
    "Stopped. The instruction file must be a regular, unlinked file.":
        "Review the selected folder's project instruction file and verify that it is a regular, unlinked file.",
    "Stopped. Shadowed capture rule. Review AGENTS.md and AGENTS.override.md.":
        "Review AGENTS.md and AGENTS.override.md for conflicting capture rules.",
    "Stopped. Existing capture rule differs from this version. Review before installing.":
        "Review the existing project capture rule and helper version before retrying.",
    "Stopped. Existing custom capture instructions found. Review before installing.":
        "Review the existing custom capture instructions before retrying.",
    "Stopped. Expected regular, unlinked project instructions.":
        "Review the project instruction files and verify that they are regular, unlinked files.",
    "Stopped. A capture rule exists outside the active instruction file. Review manually.":
        "Review which project instruction file is active and which contains the capture rule.",
    "Stopped. Missing capture instructions. Review manually.":
        "Review the existing installation and its missing capture instructions before retrying.",
    "Stopped. Missing, edited or duplicate capture rule. Review manually. No files replaced.":
        "Review the existing capture instructions and resolve missing, edited or duplicate rules.",
    "Stopped. Expected a regular unlinked file.":
        "Review the managed files for links or other access conflicts.",
    "Stopped. Project files changed during update.":
        "Finish other work on the selected folder, then review the helper update again.",
    "Stopped. Expected an installed capture helper.":
        "Verify that the selected folder has an installed capture helper.",
    "Stopped. Unknown installation.":
        "Review the original helper version and installation receipt before retrying.",
    "Stopped. Expected an intact, unlinked installation.":
        "Verify the existing helper files against the installation receipt and review any linked files.",
    "Stopped. Local helper edits detected. Nothing replaced.":
        "Review local helper edits against the approved installation before updating.",
    "Stopped. Folder identity changed during update":
        "Verify the selected folder identity and reopen its existing dashboard entry.",
    "Stopped. Project instructions changed during setup.":
        "Review the selected folder's instructions after other edits finish, then retry.",
    "Missing time zone data for America/Indiana/Indianapolis.":
        "Check that time zone data is available in the approved Python environment, then retry.",
    "Review --preview-update and update the installed pause guard first.":
        "Use Manage → Update helper to review and update the installed helper before enabling hooks.",
    "Hook setup or access stopped. Check the installation, recording state, local Git exclusions and native hook settings.":
        "Check the installed helper, recording state, local Git exclusions and the selected client's hook settings.",
    "Setup stopped. Check folder access, Git and SQLite.":
        "Check access to the selected folder, the approved Git installation and SQLite availability.",
    "Sender stopped. Check registration, unique ID and workspace readiness.":
        "Review the local registration, project alias and workspace readiness.",
}


def cli(root, *args):
    # Invoke only the trusted distribution, never Python or scripts in a selected folder.
    stages = {
        ("--hooks", "preview"): ("PM-HOOK-PREVIEW", "Check the installed helper and client hook settings before retrying."),
        ("--hooks", "enable"): ("PM-HOOK-ENABLE", "Review the installed helper and selected client's hook settings, then retry Enable recording."),
        ("--hooks", "disable"): ("PM-HOOK-DISABLE", "Review the existing client hook settings, then retry Disable hooks."),
        ("--preview-update",): ("PM-HELPER-PREVIEW", "Review the existing helper and its installation receipt before retrying Update helper."),
        ("--update",): ("PM-HELPER-UPDATE", "Review the existing helper, access and installation receipt before retrying Update helper."),
        ("--install",): ("PM-ADD-INSTALL", "Check the selected folder, private folder permissions and existing managed files before retrying Add Project."),
        ("--project",): ("PM-ADD-PREVIEW", "Check the selected Git folder, approved Python and project instructions before retrying Add Project."),
    }
    code, guidance = stages.get(args[:2], stages.get(args[:1],
        ("PM-LOCAL-HELPER", "Check the selected folder, helper version and local registration before retrying.")))
    # UTF-8 mode applies inside isolated Python too, including non-ASCII Windows
    # folder names. The subprocess output stays private to the wrapper.
    cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(INSTALLER), *args]
    try:
        result = subprocess.run(cmd, cwd=root, capture_output=True, encoding="utf-8", timeout=120, **no_console())
    except subprocess.TimeoutExpired:
        raise GuiError(f"{code}: The helper did not finish in time. {guidance}") from None
    except (OSError, subprocess.SubprocessError, UnicodeError):
        raise GuiError(f"{code}: The helper could not be started or read. {guidance}") from None
    if result.returncode != 0:
        # The installer emits one known English line for these failures. Any
        # other output, including paths, tracebacks, warnings, or partial
        # matches, falls back to the fixed stage guidance.
        line = result.stderr[:-2] if result.stderr.endswith("\r\n") else result.stderr.removesuffix("\n")
        detail = CLI_FAILURES.get(line, guidance)
        raise GuiError(f"{code}: {detail}")
    return result.stdout


def check_alias(alias):
    notes.slug(alias)
    require(not alias.casefold().startswith(RESERVED_PREFIX) and not notes.CREDENTIAL.search(alias) and not notes.UNSAFE.search(alias),
            "Choose a unique, non-sensitive project alias.")


def client_flags(root):
    db_path = root / hooks.DB
    if not db_path.exists() and not db_path.is_symlink():
        return ""
    with hooks.store(root, allow_unbound=True) as db:
        installed = []
        for client in sorted(hooks.CONFIG):
            cmd = hooks.configured(db, client)
            if hooks.installed(root, client, cmd, from_timer=True):
                installed.append(client)
        return ",".join(installed)


def suggestions(root):
    """Hints only. Never start an assistant or search for sessions or projects."""
    exact_root(root)
    home = Path.home()
    found = []
    for name in ("claude", "codex"):
        if (shutil.which(name) or (home / ("." + name)).is_dir()
                or (home / ".local/bin" / name).is_file()
                or (name == "codex" and sys.platform == "darwin" and Path("/Applications/Codex.app").is_dir())):
            found.append(name)
    alias = re.sub(r"[^A-Za-z0-9_-]+", "-", root.name).lstrip("-_")[:40] or "Project"
    retained = (root / sender.STATE).is_dir()
    if retained:
        from lifecycle_folder import checked
        profile = root / sender.STATE / "profile.json"
        checked(profile.parent.parent, directory=True)
        checked(profile.parent, directory=True)
        require(checked(profile).st_size <= 512, "Check this folder's existing Project Monitor profile.")
        with profile.open("rb") as stream:
            config = json.loads(stream.read(513))
        require(isinstance(config, dict) and isinstance(config.get("project"), str),
                "Check this folder's existing Project Monitor profile.")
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
            "SELECT 1 FROM turns WHERE client=? AND seq>? AND question IS NOT NULL AND reply IS NOT NULL LIMIT 1",
            (c, int(marker))).fetchone()]


def pin_for(db):
    if db is None or not relay.table_exists(db, "relay"):
        return None
    paired = db.execute("SELECT origin,fingerprint FROM relay WHERE id=1 AND confirmed=1").fetchone()
    if paired and paired[0] == ORIGIN and relay.table_exists(db, "destination") and db.execute("SELECT pin FROM destination").fetchall() == [
            (encode(relay.destination(paired[0], sender.sender_id(db))),)]:
        return paired
    return None


def require_origin(db, *, connecting=False, during_pairing=False):
    if db is None:
        require(connecting, "Connect this folder to the Project Monitor dashboard first.")
        return
    expected = [(encode(relay.destination(ORIGIN, sender.sender_id(db))),)]
    pins = db.execute("SELECT pin FROM destination").fetchall() if relay.table_exists(db, "destination") else []
    rows = db.execute("SELECT id,origin,confirmed FROM relay").fetchall() if relay.table_exists(db, "relay") else []
    require(pins in ([], expected) and (not rows or len(rows) == 1 and rows[0][:2] == (1, ORIGIN)),
            "This login is registered to a different dashboard. Local privacy controls remain available.")
    if rows and rows[0][2] == 0 and not during_pairing:
        raise GuiError("Previous pairing is unconfirmed. Check the existing pairing with the dashboard administrator before retrying. Your local registration is preserved.")
    if connecting and not rows:
        return
    if during_pairing and rows and rows[0][2] == 0:
        return
    require(pin_for(db) is not None, "Connect this folder to the Project Monitor dashboard first.")


def connected(db, row):
    paired = pin_for(db)
    return bool(paired and relay.joined(db, row, paired[0], sender.sender_id(db)))


def list_folders():
    """Only metadata about selected and explicitly registered folders."""
    with LOCK:
        try:
            selected = local_rows()
            with sender.registry() as db:
                rows = {} if db is None else {
                    row[1]: row for row in db.execute("SELECT " + FIELDS + " FROM projects")}
                protected = exclusive_registry(db)
                account = sender.sender_id(db) if db is not None else None
                results = []
                for path in sorted(set(selected) | set(rows), key=str.casefold):
                    row = rows.get(path)
                    alias, identity = selected.get(path, ("", None))
                    item = dict(path=path, alias=row[0] if row else alias, clients="", paused=False,
                                registered=row is not None, connected=False, stopped=False, chats=False,
                                protected=bool(row and protected), issue="")
                    if item["protected"]:
                        item["issue"] = "Existing exclusive basic sender is managed separately."
                        results.append(item)
                        continue
                    root = Path(path)
                    try:
                        identity_root(root)
                        git_available = True
                        try:
                            exact_root(root)
                        except (GuiError, *sender.ERRORS):
                            git_available = False
                        if identity is not None:
                            require(encode(file_identity(root)) == identity, "Selected folder identity changed.")
                        with sender.workspace(root / sender.STATE, lock_timeout=3, allow_unbound=True) as (pub, host):
                            if not git_available:
                                require(identity is not None or check_folder(pub, allow_unbound=True),
                                        "Folder identity cannot be verified.")
                                item["issue"] = "Git project unavailable. Local privacy controls remain available."
                            item["paused"] = pub.control("paused") == "yes"
                            item["clients"] = client_flags(root)
                            item["observed"] = observed_clients(root, item["clients"])
                            if row:
                                item["stopped"] = sender.sharing_stopped(pub, account, row)
                                item["connected"] = connected(db, row)
                                if not item["connected"] and not item["issue"]:
                                    try:
                                        require_origin(db, connecting=True)
                                    except GuiError:
                                        item["issue"] = "Dashboard connection unavailable. Local privacy controls remain available."
                                if item["connected"] and not item["paused"] and not item["stopped"]:
                                    try:
                                        ident, _ = relay.auto_identity(pub, host, account, row, pin_for(db)[0])
                                        item["chats"] = (pub.control(sender.AUTO_GRANT) or "").startswith(ident+"/")
                                        if item["chats"]:
                                            item["synced"] = bool(pub.control(sender.AUTO_WINDOW))
                                            item["aside"] = set_aside(root, pub)
                                            if not item["synced"] and re.fullmatch("[a-f0-9]{24}", row[3]):
                                                item["reviewFolder"] = row[3]
                                    except sender.ERRORS:
                                        pass
                            if not check_folder(pub, allow_unbound=True):
                                item["issue"] = "Helper update required before recording or sharing."
                    except (GuiError, *sender.ERRORS):
                        item["issue"] = "Folder unavailable. Verify its identity, installation, and local permissions."
                    results.append(item)
                return results
        except (GuiError, *sender.ERRORS) as exc:
            if isinstance(exc, GuiError):
                raise
            raise GuiError("Folder list unavailable. Retry when the sender is idle.") from None


def set_aside(root, pub):
    """Chats that could not be sent, with enough of the question to recognize each one.

    Text that the privacy filter keeps local is not repeated, because it can hold a password.
    """
    with hooks.store(root) as db:
        found = []
        for row in relay.chats_set_aside(db, hooks.automatic_stamp(pub)):
            turn = db.execute("SELECT client,asked,question FROM turns WHERE seq=?", (row["seq"],)).fetchone()
            # A chat whose record is gone can still be kept local, which ends its report on the website.
            client, asked, question = turn or ("", None, "")
            text = "" if row["reason"] == "content_filter" else " ".join((question or "").split())
            found.append(dict(chat=row["seq"], client=client, asked=hooks.instant(asked) if asked else None, reason=row["reason"],
                              text=text if len(text) <= 90 else text[:89] + "…"))
        return found


def decide(root, chat, retry):
    """Only a person decides about a chat that was set aside."""
    require(type(chat) is int and chat > 0, "Choose a chat from the list.")
    with sender.workspace(root / sender.STATE, lock_timeout=3) as (pub, host):
        with hooks.store(root) as db, db:
            stamp = hooks.automatic_stamp(pub)
            require(any(row["seq"] == chat for row in relay.chats_set_aside(db, stamp)),
                    "This chat is no longer in the list. Refresh to see the current state.")
            relay.decide_set_aside(db, stamp, chat, retry=retry)
    return ("The chat is sent again with the next regular send." if retry else
            "The chat stays on this computer. It is never sent.")


def same_directory(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def selected_root(root, *, adding=False, revoking=False):
    roots, protected, _ = registry_rows()
    path = str(root)
    require(path not in protected and not any(same_directory(path, r) for r in protected),
            "This folder belongs to the exclusive basic sender.")
    selected = local_rows()
    require(adding or path in selected or path in roots, "Select an existing folder from the dashboard.")
    root = identity_root(root) if revoking else exact_root(root)
    require(not any(path != r and same_directory(root, r) for r in set(selected) | set(roots)),
            "Use the already selected path for this project.")
    previous = selected.get(path)
    if previous:
        require(encode(file_identity(root)) == previous[1], "Selected folder identity changed.")
    elif revoking:
        # Older registry rows do not also have a GUI selection pin. Their
        # installed workspace must bind the root and private state.
        with sender.workspace(root / sender.STATE, lock_timeout=3):
            pass
    return root, roots.get(path), previous


def activate(root, clients):
    require(clients in CLIENTS, "Choose Codex, Claude Code, or both.")
    current = client_flags(root)
    require(not current or set(current.split(",")) <= set(clients.split(",")),
            "Stop existing hooks before selecting different recording clients.")
    opt = [] if clients == "claude,codex" else ["--hook-client", clients]
    cli(root, "--hooks", "preview", *opt)
    cli(root, "--hooks", "enable", *opt)
    actual = client_flags(root)
    require(set(clients.split(",")) <= set(actual.split(",")),
            "Client hooks were not verified. Review the local setup.")


def add(root, alias, clients):
    check_alias(alias)
    require(clients in CLIENTS, "Choose Codex, Claude Code, or both.")
    root, row, previous = selected_root(root, adding=True)
    require(row is None, "This folder is already registered. Use its existing dashboard entry.")
    if previous:
        require(alias == previous[0], "Keep the folder's existing project alias.")
    # Reject duplicate aliases before touching local project files.
    roots, _, _ = registry_rows()
    require(str(root) not in roots, "This folder is already registered. Use its existing dashboard entry.")
    others = [(r, p[0]) for r, p in local_rows().items()] + [(r, p[0]) for r, p in roots.items()]
    require(not any(r != str(root) and a.casefold() == alias.casefold() for r, a in others),
            "Choose a unique project alias.")
    identity = encode(file_identity(root))
    if not (root / ".project-monitor").exists():
        flags = ["--claude"] if "claude" in clients else []
        cli(root, "--project", alias, *flags)
        cli(root, "--install", "--project", alias, *flags)
    else:
        from lifecycle_folder import restore
        restore(root, clients)
    require(encode(file_identity(root)) == identity, "Selected folder identity changed.")
    # Keep a successfully installed folder available for recovery if hook activation fails.
    with index(create=True) as db:
        db.execute("INSERT OR IGNORE INTO selected VALUES (?,?,?)",
                   (str(root), alias, identity))
    activate(root, clients)
    return "Local recording configured. Review the hooks in the selected clients."


def check_connect(db, root, *, during_pairing=False):
    require(not exclusive_registry(db), "This login has an exclusive basic sender. Connection is unavailable.")
    require_origin(db, connecting=True, during_pairing=during_pairing)
    if db is None:
        return
    row = db.execute("SELECT " + FIELDS + " FROM projects WHERE root=?", (str(root),)).fetchone()
    if row is None:
        return
    account = sender.sender_id(db)
    with sender.workspace(root / sender.STATE, lock_timeout=3) as (pub, host):
        sender.ready(pub, host, row[2], row[3])
        require(not sender.sharing_stopped(pub, account, row), "Resume sharing before connecting this folder.")
        # Joining starts future checks. A registered but unjoined folder may hold
        # older pending changes; do not silently make these deliverable.
        if not connected(db, row):
            baseline = json.loads(row[4])
            require(not any(sender.change(pub, host, (account, row[0], row[3]),
                                          baseline, slot, rev, row[5])
                            for slot, rev in sender.slots(pub)),
                    "Pending summaries need a separate private review before connecting.")


def connect(root, row, previous, *, origin, match=False, pairing=None, cancel=None):
    require(type(match) is bool and callable(pairing), "Connection requires a private pairing display.")
    require(origin == ORIGIN, "Connection is restricted to the Project Monitor dashboard.")
    require(cancel is None or not cancel.is_set(), "Connection cancelled.")
    with sender.registry() as db:
        check_connect(db, root)
    if row is None:
        require(previous is not None, "Add this folder before connecting.")
        # New Connect explicitly grants future detailed summaries so the
        # administrator may choose summary detail; past notes are baselined.
        with sender.registry(create=True) as db:
            check_connect(db, root)
            sender.register(db, previous[0], root, True)
    relay.connect_project(root, origin, join_timer=True, match_github=match, ensure_sender=True,
                          browser_pairing=pairing, cancel=cancel, gui_guard=lambda db: check_connect(db, root, during_pairing=True))
    return "Connection verified. The sender checks periodically."


def revoke(pub):
    with pub.db:
        for control in (sender.AUTO_GRANT, sender.AUTO_WINDOW, sender.EXTRA_GRANT, sender.CHAT_GRANT):
            pub.db.execute("INSERT OR REPLACE INTO controls VALUES (?, '')", (control,))
        pub.db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)", (sender.CHAT_EPOCH, secrets.token_hex(16)))


def chats(root, grant, clients=None):
    with sender.registry() as db:
        require(db is not None and not exclusive_registry(db), "Chat sharing is unavailable for this folder.")
        row = db.execute("SELECT " + FIELDS + " FROM projects WHERE root=?", (str(root),)).fetchone()
        require(row is not None, "Connect this folder first.")
        with sender.workspace(root / sender.STATE, lock_timeout=3, allow_unbound=not grant) as (pub, host):
            sender.sharing_stopped(pub, sender.sender_id(db), row)
            if not grant:
                revoke(pub)
                return "Chat sharing revoked. Saved local records are retained."
            require_origin(db)
            require(clients in CLIENTS and clients == client_flags(root),
                    "Recording clients changed. Review their current settings before opting in.")
            require(connected(db, row) and row[5] == 1,
                    "Chat sharing needs a connected folder with detailed summary permission.")
            require(not pub.control(sender.CHAT_GRANT), "Resolve the pending private chat review before opting in.")
            identity, installed = relay.auto_identity(pub, host, sender.sender_id(db), row, ORIGIN)
            require(clients == ",".join(installed), "Recording clients changed. Review the current settings.")
            if not (pub.control(sender.AUTO_GRANT) or "").startswith(identity + "/"):
                with pub.db:
                    pub.db.executemany("INSERT OR REPLACE INTO controls VALUES (?,?)",
                                       [(sender.AUTO_GRANT, identity + "/" + secrets.token_hex(16)),
                                        (sender.AUTO_WINDOW, "")])
            return "Future chat consent saved. Wait for dashboard synchronization before starting new chats."


def setup_project(root, *, alias, clients, share, match, origin, pairing, cancel):
    """One exact folder, with independent choices for chat text and GitHub grouping."""
    require(type(share) is bool and type(match) is bool and origin == ORIGIN
            and callable(pairing) and cancel is not None and not cancel.is_set(),
            "Review the sharing choices for this folder first.")
    with sender.registry() as db:
        check_connect(db, root)
    require(str(root) not in local_rows(), "This folder is already listed. Use Manage.")
    add(root, alias, clients)
    selected, row, previous = selected_root(root)
    require(not row and previous and previous[0] == alias and client_flags(selected) == clients,
            "Folder settings changed. Check the selected project before connecting.")
    perform("connect", selected, origin=origin, match=match, pairing=pairing, cancel=cancel)
    if not share:
        return "Connected. New milestones can be sent automatically. Full chat sharing is off. Detailed summaries may include questions and ideas."
    # Consent is local to this folder. Only the website administrator can enable its chat policy.
    perform("share", selected, clients=clients)
    return "Connected. Check website approval and the recording instructions below."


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
                    raise GuiError("Removal incomplete. Verify the project files, original launcher and sender. Refresh to check what remains before retrying.") from None
            if action == "setup":
                return setup_project(root, **opts)
            if action == "add":
                return add(root, opts["alias"], opts["clients"])
            root, row, previous = selected_root(root, revoking=action in
                                                ("stop_sharing", "unshare", "pause", "stop"))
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
                        "Sharing remains stopped. Pending summaries need separate private approval.")
                return "Sharing stopped." if action == "stop_sharing" else "Sharing resumed for future checks."
            if action in ("pause", "resume"):
                with sender.registry() as db:
                    if action == "resume" and row:
                        require_origin(db)
                    with sender.workspace(root / sender.STATE, lock_timeout=3,
                                          allow_unbound=action == "pause") as (pub, host):
                        pub.pause(action == "pause")
                return "Capture paused." if action == "pause" else "Capture resumed."
            if action == "stop":
                cli(root, "--hooks", "disable")
                with sender.workspace(root / sender.STATE, lock_timeout=3, allow_unbound=True) as (pub, host):
                    revoke(pub)
                return "Local conversation hooks stopped. Saved records are retained."
            if action == "start":
                with sender.registry() as db:
                    if row:
                        require_origin(db)
                    activate(root, opts["clients"])
                return "Local recording configured. Review client hook trust."
            if action == "update":
                flags = ["--claude"] if "claude" in client_flags(root) else []
                cli(root, "--preview-update", *flags)
                cli(root, "--update", *flags)
                return "Helper updated. Reload the project instructions in your clients."
            if action == "forget":
                require(row is None and previous is not None and not client_flags(root),
                        "Stop local hooks first. Registered folders must remain visible.")
                import cleanup_history
                cleanup_history.remember(root)
                with index() as db:
                    db.execute("DELETE FROM selected WHERE root=?", (str(root),))
                return "Folder removed from the dashboard list. Local files remain."
            raise GuiError("Unknown folder action.")
        except GuiError:
            raise
        except relay.DesktopSenderConflict:
            raise GuiError("Check the current login and the existing Project Monitor background job before retrying Connect. Local registration is preserved.") from None
        except relay.BrowserPairingUnconfirmed:
            raise GuiError("Previous pairing is unconfirmed. Check the existing pairing with the dashboard administrator before retrying. Your local registration is preserved.") from None
        except (SystemExit, *sender.ERRORS):
            if action == "connect":
                if opts.get("cancel") is not None and opts["cancel"].is_set():
                    raise GuiError("Connection cancelled. Retry Connect without changing the folder registration.") from None
                raise GuiError("Connection incomplete. Check the existing sender, approved pairing, and platform prerequisites, then retry Connect.") from None
            raise GuiError("Action unavailable. Verify the folder identity, helper files, and sender status, then retry.") from None
