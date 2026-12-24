"""Explicit opt-in HTTPS relay for the existing shared sender. No GitHub login."""
import getpass
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import sys
import warnings
import time
from contextlib import contextmanager, suppress

import codex_note
import github_sender as sender
from labpilot.localgit import no_console
from labpilot.engine import encode
from labpilot.note_transport import DeliveryError, PATH, blob_id


def require(ok):
    if not ok:
        raise DeliveryError("Relay configuration or response invalid")


def validate(origin):
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    require(isinstance(origin, str) and len(origin) <= 261 and
            re.fullmatch(rf"https://(?:{label}\.)+[a-z]{{2,63}}", origin))
    return origin


def digest(token):
    require(isinstance(token, str) and re.fullmatch("[0-9a-f]{64}", token))
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def keyring(origin, account, fingerprint, save=None):
    """Use the paired login's OS credential store. Never fall back to a file."""
    try:
        require(save is None or digest(save) == fingerprint)
        if sys.platform in ("darwin", "win32"):
            from desktop_support import native_token
            token = native_token(origin, account, fingerprint, save)
            require(digest(token) == fingerprint)
            return token
        import gi
        gi.require_version("Secret", "1")
        from gi.repository import Secret
        attrs = dict(origin=origin, sender=account, fingerprint=fingerprint)
        schema = Secret.Schema.new("org.projectmonitor.Relay.v1", Secret.SchemaFlags.NONE,
                                   {k: Secret.SchemaAttributeType.STRING for k in attrs})
        if save is not None:
            require(Secret.password_store_sync(schema, attrs, Secret.COLLECTION_DEFAULT,
                                               "Project Monitor upload", save, None))
        token = Secret.password_lookup_sync(schema, attrs, None)
        require(digest(token) == fingerprint)
        return token
    except Exception:
        raise DeliveryError("Native credential store unavailable or credential mismatch") from None


def prompt():
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            code = getpass.getpass("One-time relay enrollment code: ")
        except (EOFError, getpass.GetPassWarning):
            raise DeliveryError("Private terminal required") from None
    require(re.fullmatch("[a-f0-9]{48}", code))
    return code


class ChatRejected(DeliveryError):
    """Only a fixed status category can leave this process."""


class ChatThrottled(DeliveryError):
    """The relay refused the write before acquiring the device lease."""


class ChoiceRefused(DeliveryError):
    """The website answered. 404: it does not know this request. 409: it has newer settings."""

    def __init__(self, status):
        super().__init__("Folder choice refused")
        self.status = status


class LinkRefused(DeliveryError):
    """The website refuses a note that names its chat."""


class DesktopSenderConflict(DeliveryError):
    pass


class BrowserPairingUnconfirmed(DeliveryError):
    """The existing enrollment requires a separate recovery check."""


def request(origin, action, secret, data, before=None):
    connection = None
    try:
        host = validate(origin).removeprefix("https://")
        require(action in ("check", "enroll", "upload", "settings", "ack", "chat-check", "chat",
                           "auto-check", "auto-chat", "chat-status", "folder-choice",
                           "attachment", "pair-status", "connect-project", "allow-future-discussion"))
        require(re.fullmatch("[0-9a-f]{48}" if action in ("enroll","pair-status") else "[0-9a-f]{64}", secret))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_default_certs()
        if sys.platform == "darwin" and not context.cert_store_stats()["x509_ca"]:
            paths = ssl.get_default_verify_paths()
            if (not paths.capath and paths.openssl_cafile_env not in os.environ and
                    paths.openssl_capath_env not in os.environ):
                context.load_verify_locations(cafile="/etc/ssl/cert.pem")
        # A person waits for the answer to a choice.
        connection = http.client.HTTPSConnection(host, timeout=10 if action == "folder-choice" else 60, context=context)
        connection.debuglevel = 0
        body = encode(data).encode("utf-8")
        require(len(body) <= (720000 if action == "attachment" else 98304))
        connection.connect()
        if before:
            before()
        connection.request("POST", "/v1/" + action, body=body,
                           headers={"Authorization": "Bearer " + secret, "Content-Type": "application/json"})
        response = connection.getresponse()
        if action == "check" and response.status == 403:
            return None
        if action == "auto-chat" and response.status == 429:
            raise ChatThrottled("Chat delivery rate limited")
        if action == "auto-chat" and response.status != 200:
            raise ChatRejected({400:"invalid_upload", 403:"access_denied", 409:"upload_conflict",
                                413:"relay_limit"}.get(response.status, "relay_error"))
        if action == "folder-choice" and response.status != 200:
            raise ChoiceRefused(response.status)
        if action == "upload" and response.status == 400 and data.get("source"):
            raise LinkRefused("Note link refused")
        require(response.status == 200)
        limit = 32768 if action == "settings" else 1024
        raw = response.read(limit + 1)
        require(len(raw) <= limit)
        result = json.loads(raw, object_pairs_hook=codex_note._unique)
        require(isinstance(result, dict))
        return result
    except (ChatThrottled, ChatRejected, ChoiceRefused, LinkRefused):
        raise
    except Exception:
        raise DeliveryError("Relay request unavailable or unconfirmed") from None
    finally:
        if connection is not None:
            with suppress(Exception):
                connection.close()


def destination(origin, account):
    return ("relay-v1", validate(origin), account)


def pair(origin, *, automatic=False, check=None, browser=None, cancel=None):
    """Desktop-initiated enrollment. Only a digest crosses the manual approval channel."""
    validate(origin)
    require(browser is not None or (sys.stdin.isatty() and sys.stdout.isatty()))
    def check_cancel():
        if cancel is not None and cancel.is_set():
            raise DeliveryError("Pairing cancelled")
    check_cancel()
    with sender.registry() as db:
        require(db is not None and db.execute("SELECT 1 FROM projects LIMIT 1").fetchone())
        account = sender.sender_id(db)
        if check is not None:
            check(db)
        tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "destination" in tables:
            require(db.execute("SELECT pin FROM destination").fetchall() in
                    ([], [(encode(destination(origin, account)),)]))
        if "relay" in tables:
            require(db.execute("SELECT 1 FROM relay LIMIT 1").fetchone() is None)
    # No database lock during the operator's review. Never print the invitation.
    code = secrets.token_hex(24)
    fingerprint = hashlib.sha256(code.encode("ascii")).hexdigest()
    browser_approved = False
    if automatic or browser is not None:
        if browser is not None:
            browser(account+"."+fingerprint)
        else:
            print("In", origin+"/settings", "choose Pair computer. Approve only this request:")
            print(account+"."+fingerprint, flush=True)
        for _ in range(90):
            check_cancel()
            if check is None:
                state = request(origin, "pair-status", code, {"sender":account})
            else:
                with sender.registry() as db:
                    require(db is not None and sender.sender_id(db) == account)
                    check(db)
                    state = request(origin, "pair-status", code, {"sender":account})
            require(set(state)=={"ready"} and type(state["ready"]) is bool)
            if state["ready"]:
                if browser is not None:
                    check_cancel()
                    browser(None)
                    browser_approved = True
                break
            if cancel is None:
                time.sleep(10)
            elif cancel.wait(10):
                check_cancel()
        else:
            raise DeliveryError("Pairing timed out")
    else:
        print("Relay:", origin, "Sender:", account)
        print("Pairing request fingerprint:", fingerprint)
        try:
            answer = input("After the operator approves this fingerprint, type PAIR to continue: ")
        except (EOFError, KeyboardInterrupt):
            raise DeliveryError("Pairing cancelled") from None
        require(answer == "PAIR")
    if not browser_approved:
        check_cancel()
    if check is None:
        enroll(origin, pairing=(account, code))
    else:
        enroll(origin, pairing=(account, code), check=check)


def enroll(origin, *, pairing=None, check=None):
    """Bind only the registered login. A lost response can be checked without a second invitation."""
    validate(origin)
    with sender.registry() as db:
        require(db is not None and db.execute("SELECT 1 FROM projects LIMIT 1").fetchone())
        account = sender.sender_id(db)
        if check is not None:
            check(db)
        if pairing:
            require(account == pairing[0])
        pin = encode(destination(origin, account))
        db.execute("CREATE TABLE IF NOT EXISTS destination (id INTEGER PRIMARY KEY, pin TEXT NOT NULL)")
        require(db.execute("SELECT pin FROM destination").fetchall() in ([], [(pin,)]))
        db.execute("CREATE TABLE IF NOT EXISTS relay (id INTEGER PRIMARY KEY, origin TEXT NOT NULL, "
                   "fingerprint TEXT NOT NULL, confirmed INTEGER NOT NULL)")
        previous = db.execute("SELECT origin,fingerprint,confirmed FROM relay WHERE id=1").fetchone()
        if pairing:
            require(previous is None)
        if previous:
            require(previous[0] == origin)
            token = keyring(origin, account, previous[1])
            result = request(origin, "check", token, {})
            if result is not None:
                require(result == {"sender": account})
                db.execute("UPDATE relay SET confirmed=1 WHERE id=1")
                db.execute("INSERT OR IGNORE INTO destination VALUES (1,?)", (pin,))
                return
        code = pairing[1] if pairing else prompt()
        token = secrets.token_hex(32)
        fingerprint = digest(token)
        require(keyring(origin, account, fingerprint, save=token) == token)
        # Keep only the non-secret lookup data on disk before dispatch.
        db.execute("INSERT OR REPLACE INTO relay VALUES (1,?,?,0)", (origin, fingerprint))
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        require(sender.sender_id(db) == account and
                db.execute("SELECT pin FROM destination").fetchall() in ([], [(pin,)]) and
                db.execute("SELECT origin,fingerprint,confirmed FROM relay WHERE id=1").fetchone()
                == (origin, fingerprint, 0))
        if check is not None:
            check(db)
        result = request(origin, "enroll", code, {"sender": account, "token_hash": fingerprint})
        require(result == {"sender": account})
        db.execute("UPDATE relay SET confirmed=1 WHERE id=1")
        db.execute("INSERT OR IGNORE INTO destination VALUES (1,?)", (pin,))


class Relay:
    def __init__(self, origin, account, fingerprint, version):
        self.version = version
        self.destination = destination(origin, account)
        self.origin, self.account, self.fingerprint = origin, account, fingerprint

    def deliver(self, path, data, guard, before_create, *, source=None):
        require(PATH.fullmatch(path) and path.split("/")[2] == self.account)
        require(isinstance(data, bytes) and 0 < len(data) <= 65536)
        guard()
        token = keyring(self.origin, self.account, self.fingerprint)
        expected = blob_id(data)
        envelope = {"path": path, "content": data.decode("utf-8"), "version": self.version}
        if source:
            envelope["source"] = source
        try:
            result = request(self.origin, "upload", token, envelope, before_create)
        except LinkRefused:
            if source["client"] != "antigravity":
                raise
            del envelope["source"]  # an older website that came back does not know the app
            result = request(self.origin, "upload", token, envelope, before_create)
        require(result == {"sha": expected, "path": path})
        guard()
        return expected


def policies(response, account):
    require(set(response) == {"sender", "routes"} and response["sender"] == account)
    require(isinstance(response["routes"], list) and len(response["routes"]) <= 100)
    result = {}
    for item in response["routes"]:
        require(isinstance(item, dict) and set(item) == {
            "project", "workspace", "version", "enabled", "detail", "minutes"})
        name = sender.notes.slug(item["project"])
        require(name not in result and isinstance(item["workspace"], str) and
                re.fullmatch("[a-f0-9]{24}", item["workspace"]))
        require(all(type(item[k]) is int for k in ("enabled", "detail", "minutes", "version")))
        require(item["enabled"] in (0, 1) and item["detail"] in (0, 1) and
                1 <= item["minutes"] <= 10080 and 1 <= item["version"] < 2**53)
        result[name] = item
    return result


def paired(db):
    """The website that this login is bound to, and the name of its key. None without a finished pairing."""
    if db is None or not table_exists(db, "relay") or not table_exists(db, "destination"):
        return None
    row = db.execute("SELECT origin,fingerprint FROM relay WHERE id=1 AND confirmed=1").fetchone()
    pin = [(encode(destination(row[0], sender.sender_id(db))),)] if row else None
    return row if row and db.execute("SELECT pin FROM destination").fetchall() == pin else None


def linked(db, project):
    """That website, if this folder is connected with it."""
    found = paired(db) if project else None
    return found if found and joined(db, project, found[0], sender.sender_id(db)) else None


def scoped_project(db, scope):
    """Resolve an explicitly pinned timer inside the same transaction as the pass."""
    url, account, alias, workspace = scope
    require(sender.sender_id(db) == account)
    require(db.execute("SELECT origin,confirmed FROM relay").fetchall() == [(validate(url), 1)])
    require(db.execute("SELECT pin FROM destination").fetchall() == [(encode(destination(url, account)),)])
    project = db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects WHERE alias=?",
                         (sender.notes.slug(alias),)).fetchone()
    require(project and (project[0], project[3]) == (alias, workspace))
    schedule = db.execute("SELECT version,last_pass FROM relay_schedule WHERE workspace=?", (workspace,)).fetchone()
    require(schedule and all(type(n) is int for n in schedule) and schedule[0] > 0 and schedule[1] >= 0)
    # Acknowledging settings creates a schedule with last_pass=0. This is
    # immediately due, but only an explicit join can authorize the first tick.
    if schedule[1] == 0:
        require(joined(db, project, url, account))
    return project


def timer_identity(project, origin, account, fingerprint):
    alias, root, label, workspace, _, discussion = project
    return encode([destination(origin, account), fingerprint, alias, root, label, workspace, discussion])


def joined(db, project, origin, account):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='timer_projects'").fetchone():
        return False
    fingerprint, = db.execute("SELECT fingerprint FROM relay WHERE id=1 AND confirmed=1 AND origin=?",
                              (origin,)).fetchone()
    return db.execute("SELECT identity FROM timer_projects WHERE workspace=?", (project[3],)).fetchone() == (
        timer_identity(project, origin, account, fingerprint),)


def table_exists(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def basic_identity(db, project, scope):
    origin, account, _, _ = scope
    row = db.execute("SELECT fingerprint FROM relay WHERE id=1 AND confirmed=1 AND origin=?",
                     (origin,)).fetchone()
    require(row is not None and isinstance(row[0], str) and re.fullmatch("[0-9a-f]{64}", row[0]))
    fingerprint, = row
    return timer_identity(project, origin, account, fingerprint)


def basic_registration(db, project, scope, *, installed=False):
    """Verify exclusive local registration, enrollment and the independent saved job pin."""
    require(sys.platform == "darwin" and db is not None)
    origin, account, alias, workspace = scope
    require(sender.sender_id(db) == account and (project[0], project[3], project[5]) == (alias, workspace, 0))
    root = Path(project[1])
    require(root.is_absolute() and root.resolve() == root)
    require(db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects").fetchall() == [project])
    job = table_exists(db, "desktop_job")
    basic = table_exists(db, "desktop_basic_job")
    require(job == basic and (not installed or basic))
    if basic:
        require(db.execute("SELECT id,alias,workspace FROM desktop_job").fetchall() == [(1, alias, workspace)])
        require(db.execute("SELECT id,identity FROM desktop_basic_job").fetchall() ==
                [(1, basic_identity(db, project, scope))])
    if table_exists(db, "timer_projects"):
        grants = db.execute("SELECT workspace,identity FROM timer_projects").fetchall()
    else:
        grants = []
    if grants or installed or basic:
        require(grants == [(workspace, basic_identity(db, project, scope))])
    return project


def basic_timer_project(db, scope, *, installed=True):
    project = scoped_project(db, scope)
    basic_registration(db, project, scope, installed=installed)
    require(joined(db, project, *scope[:2]))
    return project


def basic_workspace(pub, host, account, project):
    """No local chat-sharing grants; no mutation of pause, sharing or chat controls."""
    require(not any(pub.control(control) for control in
                    (sender.CHAT_GRANT, sender.AUTO_GRANT, sender.AUTO_WINDOW, sender.EXTRA_GRANT)))
    stopped = sender.sharing_stopped(pub, account, project)
    if not stopped:
        sender.ready(pub, host, project[2], project[3])
    return not stopped


def timer_projects(db, scope):
    """Keep the installed unit's original pin. Add only explicit grants on the same pairing."""
    require(not table_exists(db, "desktop_basic_job"))
    first = scoped_project(db, scope)
    # A legacy systemd route can predate explicit enrollment. Native desktop
    # jobs always have a saved anchor and an exact grant, even after success.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='desktop_job'").fetchone():
        require(db.execute("SELECT id,alias,workspace FROM desktop_job").fetchall() == [(1, *scope[2:])])
        require(joined(db, first, *scope[:2]))
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='timer_projects'").fetchone():
        return [first]
    origin, account, _, workspace = scope
    fingerprint, = db.execute("SELECT fingerprint FROM relay WHERE id=1").fetchone()
    rows = db.execute("SELECT p.alias,p.root,p.label,p.origin,p.baseline,p.discussion,t.identity "
                      "FROM timer_projects t JOIN projects p ON p.origin=t.workspace "
                      "WHERE t.workspace<>? ORDER BY p.alias", (workspace,))
    return [first] + [row[:-1] for row in rows
                      if row[-1] == timer_identity(row[:-1], origin, account, fingerprint)]


def elapsed(last, seconds):
    """Is it time again? Also after the clock of the computer was set back behind the last time."""
    return not 0 <= time.time() - last < seconds


def acknowledge(db, project, policy, origin, token, *, off=True):
    """Confirm just the settings version. Never count a check-in as a delivery. off: also for a folder that is off."""
    name, folder, label, workspace, _, consent = project
    require(policy and policy["project"] == name and policy["workspace"] == workspace)
    with sender.workspace(Path(folder) / sender.STATE, lock_timeout=3) as (pub, host):
        stopped, paused = sender.sharing_stopped(pub, sender.sender_id(db), project), pub.control("paused") == "yes"
        require(off and paused or not (stopped or paused))
        chosen, seen = sender.choice(pub), encode([policy["enabled"], policy["minutes"]])
        if pub.control(sender.SEEN) != seen:
            pub.set_control(sender.SEEN, seen)
    minutes = (chosen or {}).get("minutes") or policy["minutes"]
    db.execute("CREATE TABLE IF NOT EXISTS relay_schedule (workspace TEXT PRIMARY KEY, "
               "version INTEGER NOT NULL, last_pass INTEGER NOT NULL)")
    version = policy["version"]
    old_version, last = db.execute("SELECT version,last_pass FROM relay_schedule WHERE workspace=?",
                                   (workspace,)).fetchone() or (0, 0)
    require(version >= old_version and consent in (0, 1))
    discussion = bool(consent and policy["detail"])
    ack = dict(project=name, workspace=workspace, version=version, effective=int(discussion))
    require(request(origin, "ack", token, ack) == {"version": version})
    db.execute("INSERT OR REPLACE INTO relay_schedule VALUES (?,?,?)", (workspace, version, last))
    return dict(enabled=bool(policy["enabled"]), minutes=minutes, discussion=discussion,
                version=version, due=elapsed(last, 60 * minutes))


def send_basic_once(scope):
    """A Mac basic job can use only the original single route and summary transport."""
    with sender.registry() as db:
        require(db is not None)
        project = basic_timer_project(db, scope)
        origin, account, name, workspace = scope
        with sender.workspace(Path(project[1]) / sender.STATE) as (pub, host):
            if not basic_workspace(pub, host, account, project):
                return {name: {"sharing_stopped": True}}
        fingerprint, = db.execute("SELECT fingerprint FROM relay WHERE id=1").fetchone()
        token = keyring(origin, account, fingerprint)
        routes = policies(request(origin, "settings", token, {}), account)
        require(set(routes) == {name})
        info = acknowledge(db, project, routes[name], origin, token)
        require(not info["discussion"])
        if info["enabled"] and info["due"]:
            inbox = Relay(origin, account, fingerprint, info["version"])
            stats = sender.process(account, project, inbox, standard_only=True)
            require(not stats.pop("discussion", False))
            info.update(stats)
            if not any(stats.get(key) for key in ("blocked", "unconfirmed", "pending", "sharing_stopped")):
                db.execute("UPDATE relay_schedule SET last_pass=? WHERE workspace=?",
                           (int(time.time()), workspace))
        return {name: info}


def send_once(*, settings_only=False, scope=None, require_desktop=False, only=None, allow_paused=False):
    """One outbound check. A local launcher controls whether and when this runs.

    only is the root of one folder that is due at once. allow_paused lets it send the last chats
    after its recording was stopped.
    """
    import conversation_hooks as hooks
    import folder_mode
    results = {}
    drains = []
    # Existing desktop services have a four-minute timeout. Leave headroom
    # for an in-flight HTTPS request and persist unfinished work across ticks.
    deadline = time.monotonic() + 165 if scope is not None or only is not None else float("inf")
    with sender.registry(wait=sender.WAIT) as db:
        require(db is not None)
        account = sender.sender_id(db)
        if require_desktop:
            require(scope is not None and table_exists(db, "desktop_job"))
        if scope is not None:
            projects = timer_projects(db, scope)
        else:
            projects = db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects "
                                  "WHERE ? IS NULL OR root=? ORDER BY alias", (only and str(only),) * 2)
        # A change of the bar does not wait for this pass. Every step below looks at the folder again.
        # Closed folders do not check in. An entirely stopped login needs no secret.
        # A folder that is off sends only its choice, until the website knows it.
        active, untold = [], []
        for project in projects:
            try:
                with sender.workspace(Path(project[1]) / sender.STATE, lock_timeout=3) as (pub, host):
                    off = sender.sharing_stopped(pub, account, project)
                    if pub.control("paused") == "yes":
                        off = off or not allow_paused
                    else:
                        sender.finish_save(pub, host)
                    hooks.sweep(Path(project[1]))
                    if off:
                        results[project[0]] = {"sharing_stopped": True}
                    else:
                        active.append(project)
                    now = folder_mode.Status(pub, db, project)
                    now.close(pub)
                    if now.untold and not allow_paused:
                        untold.append((project, now.untold))
            except sender.ERRORS:
                results[project[0]] = {"unavailable": True}
        if not active and not untold:
            return results
        found = paired(db)
        require(found)
        origin, fingerprint = found
        token = keyring(origin, account, fingerprint)
        for project, mode in untold:
            try:
                folder_mode.tell(db, project, origin, token, mode)
            except ChoiceRefused:
                continue  # only this folder
            except sender.ERRORS:
                break  # no answer. The next check tries again
        if not active:
            return results
        routes = policies(request(origin, "settings", token, {}), account)
        for project in active:
            name, workspace = project[0], project[3]
            try:
                info = acknowledge(db, project, routes.get(name), origin, token, off=allow_paused)
            except sender.ERRORS:
                results[name] = {"unavailable": True}
                continue
            version, discussion = info["version"], info["discussion"]
            results[name] = info
            try:
                automatic = sync_automatic(project, account, origin, token, version,
                                           discussion and info["enabled"], allow_paused=allow_paused)
                if automatic:
                    info["automatic"] = "ready"
            except sender.ERRORS:
                automatic = False
                info["automatic"] = "unavailable"
            if settings_only or not info["enabled"]:
                continue
            # Poll and pin the chat queue before touching any summary. A summary
            # retry never moves the chat deadline, even for an empty pass.
            if automatic:
                plan_chats(db, drains, project, account, origin, token, info, due=only is not None,
                           allow_paused=allow_paused)
            if not info["due"] and only is None:
                continue
            summary_clear = False
            try:
                inbox = Relay(origin, account, fingerprint, version)
                def source_for(look, slot, rev):
                    try:
                        source = look(lambda pub: source_link(pub, project, slot, rev, automatic))
                        if source and not automatic:
                            state = request(origin, "chat-check", token,
                                            dict(project=name, workspace=workspace, version=version))
                            if state != dict(archive=1, version=version):
                                return None
                        return source
                    except sender.ERRORS:
                        # An optional thread link cannot change the signed summary.
                        return None
                stats = sender.process(account, project, inbox, standard_only=not discussion, source_for=source_for,
                                       allow_paused=allow_paused)
                stats.pop("discussion")
                info.update(stats)
                summary_clear = not (stats["blocked"] or stats.get("unconfirmed") or stats.get("pending"))
                if summary_clear:
                    db.execute("UPDATE relay_schedule SET last_pass=? WHERE workspace=?",
                               (int(time.time()), workspace))
            except sender.ERRORS:
                info["unavailable"] = True
            if discussion:
                try:
                    receipt = deliver_exchange(project, account, origin, token, version)
                    if receipt:
                        info["archive"] = receipt
                except sender.ERRORS:
                    info["archive"] = "unconfirmed"
                    info["unconfirmed"] = True
                if summary_clear and not info.get("unconfirmed"):
                    try:
                        import chat_extras
                        extra = chat_extras.deliver(project, account, origin, token, version)
                        if extra:
                            info["attachment"] = extra
                    except sender.ERRORS:
                        info["attachment"] = "unconfirmed"
                        info["unconfirmed"] = True
    # Release the registry between pages, especially while waiting for the
    # device rate window. Every continuation rechecks the original pins.
    drain_chats(drains, scope, deadline)
    return results


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def thread_id(workspace, chat):
    return _sha(encode(["thread-v1", workspace, chat]))[:32]


def source_link(pub, project, slot, rev, automatic):
    """Only an attributed summary and its own consented hook thread can be linked."""
    import conversation_hooks as hooks
    label, _ = codex_note._assignment(pub, slot, rev)
    if not label or not codex_note.LABEL.fullmatch(label):
        return None
    client = label.split("-")[0]
    workspace = project[3]
    thread = thread_id(workspace, label)
    # No reads of questions, answers, other clients or transcript files.
    approved = pub.control("archive/v1/thread/" + thread) == hooks.enrollment(pub)
    if not (approved or automatic):
        return None
    # A website that does not know Antigravity yet refuses the link, and with it this note and all behind it.
    if client == "antigravity" and not (approved or pub.control(TAKEN + client)):
        return None
    with hooks.store(Path(project[1])) as history:
        if not hooks.configured(history, client):
            return None
        if not approved:
            stamp = hooks.automatic_stamp(pub)
            if not stamp or not history.execute(
                    "SELECT 1 FROM turns t JOIN controls c ON c.key='auto-start/'||t.seq "
                    "JOIN controls r ON r.key='registration/'||t.seq "
                    "WHERE t.client=? AND t.chat=? AND r.value=? AND t.question IS NOT NULL "
                    "AND julianday(t.asked)>=julianday(?/1000.0,'unixepoch') LIMIT 1",
                    (client, label, hooks.enrollment(pub), int(pub.control(sender.AUTO_WINDOW)))).fetchone():
                return None
    return dict(client=client, thread=thread)


class AgentNotice(DeliveryError):
    """A previously sealed exchange contains a filtered machine-generated notice."""


class CrossSessionNotice(AgentNotice):
    """A machine-only prompt whose previous manual grant can be verified."""

    def __init__(self, grant):
        super().__init__("Automated notification")
        self.grant = grant


class ChatBlocked(DeliveryError):
    """A sealed chat cannot be released. Leave the recording untouched."""


class ChatTooLarge(ChatBlocked):
    """A sealed chat above a size limit. It stays on the desktop."""


def exchange(pub, host, account, project, origin, selection, *, automatic=None, allow_paused=False):
    """Resolve only the chosen complete turn, with both locks held by the caller."""
    import conversation_hooks as hooks
    alias, folder, label, workspace, _, discussion = project
    sender.ready(pub, host, label, workspace, allow_paused=allow_paused)
    require(discussion == 1 and not sender.sharing_stopped(pub, account, project))
    root = Path(folder)
    require(hooks.project(root) == pub.root)
    with hooks.store(root) as db:
        require(selection == "latest" or selection in hooks.CONFIG or type(selection) is int and selection > 0)
        number = selection if type(selection) is int else None
        source = selection if selection in hooks.CONFIG else None
        row = db.execute("SELECT seq,client,chat,asked,question,answered,reply FROM turns "
                         "WHERE reply IS NOT NULL AND (? IS NULL OR seq=?) AND (? IS NULL OR client=?) "
                         "ORDER BY answered DESC, seq DESC LIMIT 1",
                         (number, number, source, source)).fetchone()
        if automatic and row is None:
            raise ChatBlocked("seal_changed")
        require(row is not None)
        seq, client, chat, asked, question, answered, answer = row
        if automatic:
            require(hooks.automatic_stamp(pub)==automatic)
            if hooks.configured(db, "auto-pending/"+automatic+"/"+str(seq)) != hooks.fingerprint(automatic, *row):
                raise ChatBlocked("seal_changed")
        require(client in hooks.CONFIG and hooks.configured(db, client) and
                hooks.configured(db, "registration/" + str(seq)) == hooks.enrollment(pub))
        cross_session = hooks.cross_session_prompt(client, question)
        # An earlier client also sealed prompts that no person wrote.
        if (automatic and hooks.human_text(client, question) is None) or any(
                isinstance(v, str) and hooks.NOTICE.match(v) for v in (question, answer)):
            raise AgentNotice("Automated notification")
        # An earlier client sealed text as it came. The website refuses some of its characters.
        question, answer = hooks.clean(question), hooks.clean(answer)
        if not (hooks.allowed(question) and hooks.allowed(answer)):
            raise ChatBlocked("content_filter")
    asked, answered = hooks.instant(asked), hooks.instant(answered)
    answered = max(asked, answered)  # the clock of the computer can be set back during a turn
    thread = thread_id(workspace, chat)
    item = _sha(encode(["exchange-v1", workspace, thread, seq, asked]))
    payload, checksum = chat_payload(workspace, alias, thread, item, client, asked, answered, question, answer)
    approval = _sha(encode([account, origin, payload, hooks.enrollment(pub), pub.control("pause-epoch")]))
    if cross_session:
        raise CrossSessionNotice([seq, approval])
    return [seq, approval], payload, checksum


def chat_payload(workspace, alias, thread, item, client, asked, answered, question, answer):
    """The private viewer and both local sources use the same canonical Markdown."""
    payload = dict(workspace=workspace, project=alias, thread=thread, item=item, client=client,
                   asked=asked, answered=answered, question=question, answer=answer)
    def indent(value):
        return "    " + value.replace("\n", "\n    ")
    markdown = (f"# {client} · {thread}\n\n## Question · {asked}\n\n" + indent(question)
                + f"\n\n## Answer · {answered}\n\n" + indent(answer) + "\n")
    if len(markdown.encode()) > 65536:
        raise ChatTooLarge("markdown_limit")
    if len(encode(payload).encode()) > 98000:
        raise ChatTooLarge("payload_limit")
    return payload, _sha(markdown)


def review_exchange(root, choice):
    """Offline. Never hold a project or registry lock while waiting for a human."""
    import conversation_hooks as hooks
    def review(approved=None):
        with sender.registry() as db:
            require(db is not None)
            account = sender.sender_id(db)
            project = db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects WHERE root=?",
                                 (str(root),)).fetchone()
            require(project is not None)
            with sender.workspace(root / sender.STATE, lock_timeout=3,
                                  allow_unbound=choice in ("status", "cancel")) as (pub, host):
                pending = pub.control(sender.CHAT_GRANT)
                if choice in ("status", "cancel"):
                    if pending and choice == "cancel":
                        pub.set_control(sender.CHAT_GRANT, "")
                        pending = None
                    count, = pub.db.execute("SELECT COUNT(*) FROM controls "
                                            "WHERE key GLOB 'archive/v1/receipt/*'").fetchone()
                    print(json.dumps({"project": project[0], "queued": bool(pending), "verified_count": count,
                                      "verified": pub.control("archive/v1/last") is not None}))
                    return
                require(not pending and sys.stdin.isatty() and sys.stdout.isatty())
                origin, = db.execute("SELECT origin FROM relay WHERE confirmed=1").fetchone()
                require(db.execute("SELECT pin FROM destination").fetchall() ==
                        [(encode(destination(origin, account)),)])
                selection = choice if choice in ("latest", *hooks.CONFIG) else int(choice)
                grant, data, expected = exchange(pub, host, account, project, origin, selection)
                require(not pub.control("archive/v1/receipt/" + data["item"]))
                if approved is None:
                    print("Private archive for administrators at", origin)
                    print("Review the exact exchange below. Approved text may be sent at the next eligible check.")
                    print(json.dumps(data, indent=2, ensure_ascii=True))
                    return grant
                require(grant == approved)
                pub.set_control(sender.CHAT_GRANT, encode(grant))
                print("Queued one exchange locally. No upload performed.")
    grant = review()
    if grant:
        if input("Type SHARE to approve this exchange, or press Enter to cancel. ") == "SHARE":
            review(grant)
        else:
            print("Cancelled.")


def deliver_exchange(project, account, origin, token, version):
    """One separately reviewed, immutable exchange. No implicit selection or backfill."""
    with sender.workspace(Path(project[1]) / sender.STATE) as (pub, host):
        pending = pub.control(sender.CHAT_GRANT)
        if not pending:
            return None
        grant = json.loads(pending)
        require(isinstance(grant, list) and len(grant) == 2 and type(grant[0]) is int)
        def checked():
            require(pub.control(sender.CHAT_GRANT) == pending)
            current, payload, expected = exchange(pub, host, account, project, origin, grant[0])
            require(current == grant)
            return payload, expected
        try:
            data, expected = checked()
        except CrossSessionNotice as notice:
            # Retire only a matching historical grant, before any request.
            require(notice.grant == grant and pub.control(sender.CHAT_GRANT) == pending)
            pub.set_control(sender.CHAT_GRANT, "")
            return None
        scope = dict(project=project[0], workspace=project[3], version=version)
        state = request(origin, "chat-check", token, scope)
        require(type(state.get("archive")) is int and type(state.get("version")) is int)
        if state == dict(version=version, archive=0):
            return "waiting"
        require(state == dict(version=version, archive=1))
        result = request(origin, "chat", token, dict(data, version=version), checked)
        checked()
        require(result == {"item": data["item"], "digest": expected})
        import conversation_hooks as hooks
        with pub.db:
            pub.db.executemany("INSERT OR REPLACE INTO controls VALUES (?,?)", [
                ("archive/v1/receipt/" + data["item"], expected),
                ("archive/v1/thread/" + data["thread"], hooks.enrollment(pub)),
                ("archive/v1/last", data["item"]), (sender.CHAT_GRANT, "")])
        return "verified"


def auto_identity(pub, host, account, project, origin, *, allow_paused=False):
    import conversation_hooks as hooks
    _, folder, label, workspace, _, discussion = project
    sender.ready(pub, host, label, workspace, allow_paused=allow_paused)
    require(discussion == 1 and not sender.sharing_stopped(pub, account, project))
    root = Path(folder)
    require(hooks.project(root) == pub.root)
    with hooks.store(root) as db:
        return consent_identity(pub, db, account, project, origin)


def consent_identity(pub, history, account, project, origin):
    """What a chat consent is given for. Another website, folder, registration, pause or app ends it."""
    import conversation_hooks as hooks
    alias, folder, _, workspace, _, _ = project
    clients = {c: hooks.configured(history, c) for c in hooks.CONFIG if hooks.configured(history, c)}
    require(clients and all(hooks.installed(Path(folder), c, cmd, from_timer=True) for c, cmd in clients.items()))
    return hooks.fingerprint(origin, account, alias, workspace, folder, hooks.enrollment(pub),
                             pub.control("pause-epoch"), clients), list(clients)


def automatic_consent(root, choice):
    """One local decision, never made by a remote switch. No network or transcript reads."""
    import conversation_hooks as hooks
    import folder_mode
    require(choice in ("enable", "disable", "status"))

    def apply(confirmation=None):
        with sender.registry() as db:
            require(db is not None)
            account = sender.sender_id(db)
            project = db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects WHERE root=?",
                                 (str(root),)).fetchone()
            require(project is not None)
            with sender.workspace(root / sender.STATE, lock_timeout=3,
                                  allow_unbound=choice in ("status", "disable")) as (pub, host):
                if choice == "disable":
                    pub.set_control(sender.AUTO_GRANT, "")
                    pub.set_control(sender.AUTO_WINDOW, "")
                    pub.set_control(sender.EXTRA_GRANT, "")
                    print("Automatic sharing off. Pending attachment cancelled. Individual chat reviews unchanged.")
                    return
                origin, = db.execute("SELECT origin FROM relay WHERE confirmed=1").fetchone()
                require(db.execute("SELECT pin FROM destination").fetchall() == [(encode(destination(origin, account)),)])
                if choice == "status":
                    armed = False
                    pending = 0
                    try:
                        identity, _ = auto_identity(pub, host, account, project, origin)
                        armed = (pub.control(sender.AUTO_GRANT) or "").startswith(identity+"/")
                    except sender.ERRORS:
                        pass
                    stamp = hooks.automatic_stamp(pub) if armed else None
                    if stamp:
                        with hooks.store(root) as history:
                            pending, = history.execute("SELECT count(*) FROM controls WHERE key GLOB ?",
                                                      ("auto-pending/"+stamp+"/*",)).fetchone()
                    count, = pub.db.execute("SELECT count(*) FROM controls WHERE key GLOB 'archive/v2/receipt/*'").fetchone()
                    print(json.dumps(dict(project=project[0], consent=armed, synchronized=bool(stamp),
                                          pending=pending, verified_count=count)))
                    return
                require(sys.stdin.isatty() and sys.stdout.isatty() and not pub.control(sender.CHAT_GRANT))
                identity, clients = auto_identity(pub, host, account, project, origin)
                existing = pub.control(sender.AUTO_GRANT) or ""
                if confirmation is None:
                    if existing.startswith(identity+"/"):
                        print("Already opted in. Check --auto-archive status.")
                        return
                    print("Project:", project[0], "Folder:", root, "Relay:", origin)
                    print("Clients:", ", ".join(clients))
                    print("Once synchronized, future prompts and final replies from this folder are sent")
                    print("automatically to the private archive for all dashboard administrators.")
                    print("No individual review or history import. Filters may miss secrets.")
                    print("Disable with --auto-archive disable. Stored exchanges are retained.")
                    return identity, existing
                require(confirmation == (identity, existing))
                pub.set_control(sender.AUTO_WINDOW, "")
                pub.set_control(sender.AUTO_GRANT, identity+"/"+secrets.token_hex(16))
                folder_mode.remember(folder_mode.Switches(pub.db), "chat")
                print("Local consent saved. Wait for settings synchronization before starting new chats.")

    proposal = apply()
    if proposal and input("Type AUTO to opt in or press Enter to cancel. ") == "AUTO":
        apply(proposal)


def auto_policy(project, origin, token, version):
    scope = dict(project=project[0], workspace=project[3], version=version)
    policy = request(origin, "auto-check", token, scope)
    require(set(policy) == {"version","since"} and type(policy["version"]) is int and
            policy["version"] == version and type(policy["since"]) is int and 0 <= policy["since"] < 2**53)
    return policy["since"]


def consent_stamps(pub):
    """One stamp for each period in which the website allowed chats under the present consent, the open one last."""
    import conversation_hooks as hooks
    grant, present = pub.control(sender.AUTO_GRANT), hooks.automatic_stamp(pub)
    first, *stamps = json.loads(pub.control(sender.STAMPS) or "[null]")
    return [s for s in stamps if grant and first == grant and s != present] + ([present] if present else [])


def opened():
    """Since when chats count by the clock of this computer, for a message that waited in Antigravity."""
    import conversation_hooks as hooks
    return hooks.OPENED, datetime.now(timezone.utc).isoformat()


def set_window(pub, window):
    """Open or close the period in which chats count. The stamp of one that ends is kept, its chats can still wait."""
    if window != pub.control(sender.AUTO_WINDOW):
        stamps = encode([pub.control(sender.AUTO_GRANT), *consent_stamps(pub)])
        with pub.db:
            pub.db.executemany("INSERT OR REPLACE INTO controls VALUES (?,?)",
                               [(sender.AUTO_WINDOW, window), (sender.STAMPS, stamps), opened()])


def sync_automatic(project, account, origin, token, version, enabled, *, allow_paused=False):
    """Ask the website since when chats count. The folder is free for its hooks while the request runs."""
    @contextmanager
    def consent():
        with sender.workspace(Path(project[1]) / sender.STATE, lock_timeout=3) as (pub, host):
            grant = pub.control(sender.AUTO_GRANT)
            if grant and not enabled:
                set_window(pub, "")
            elif grant and not pub.control(sender.AUTO_WINDOW) and (sender.choice(pub) or {}).get("mode") != "chat":
                pass  # Only Chat chosen with the bar opens a period. A consent of version 23 waits for a person.
            elif grant:
                identity, _ = auto_identity(pub, host, account, project, origin, allow_paused=allow_paused)
                if grant.startswith(identity+"/"):
                    yield pub, grant
                    return
                # Pause and hook changes invalidate the prior consent scope.
                # Retire its obsolete window without blocking unrelated summaries.
                # A new local opt-in must create a new grant.
                with pub.db:
                    pub.db.executemany("INSERT OR REPLACE INTO controls VALUES (?, '')",
                                       [(sender.AUTO_GRANT,), (sender.AUTO_WINDOW,)])
            yield pub, None

    with consent() as (_, before):
        pass
    if not before:
        return False
    since = auto_policy(project, origin, token, version)
    with consent() as (pub, grant):
        if grant != before:
            return False
        set_window(pub, str(since) if since else "")
        return bool(since)


CHAT_PAGE = 5
BOUNDARY = "auto-delivery-boundary"
LAST_REQUEST = "auto-last-send-request"
TAKEN = "archive/v2/taken/"  # the last chat of an app that the website has
REFUSED = "archive/v2/refused/"  # the website has refused every chat of this app since
ASIDE, CONFLICT = "auto-aside/", "auto-conflict/"
CONFLICT_PASSES = 3
# On the website the desktop's own reasons stand for a client that stops at such a chat.
ASIDE_REPORT = {"markdown_limit": "size_aside", "payload_limit": "size_aside", "content_filter": "content_aside",
                "seal_changed": "seal_aside", "receipt_conflict": "receipt_aside"}


def chats_set_aside(db, stamp):
    """Chats of the current consent that could not be sent. They wait for a decision on this computer."""
    prefix = ASIDE + (stamp or "") + "/"
    rows = db.execute("SELECT key,value FROM controls WHERE key GLOB ? ORDER BY CAST(substr(key,?) AS INTEGER)",
                      (prefix + "*", len(prefix) + 1)).fetchall() if stamp else []
    found = []
    for key, value in rows:
        reason, seal = json.loads(value)
        found.append(dict(seq=int(key[len(prefix):]), reason=reason, seal=seal))
    return found


def decide_set_aside(db, stamp, seq, *, retry):
    """Put one chat back into the queue with its original seal, or keep it on this computer for good."""
    row = next((r for r in chats_set_aside(db, stamp) if r["seq"] == seq), None)
    require(row is not None)
    db.execute("DELETE FROM controls WHERE key IN (?,?)", (f"{ASIDE}{stamp}/{seq}", f"{CONFLICT}{stamp}/{seq}"))
    if retry:
        db.execute("INSERT INTO controls VALUES (?,?)", (f"auto-pending/{stamp}/{seq}", row["seal"]))


class ChatDrain:
    """One project's due, consent-bound snapshot. Never enumerate native logs."""

    def __init__(self, project, account, origin, token, info, last, allow_paused=False):
        self.project, self.account, self.origin, self.token = project, account, origin, token
        self.allow_paused = allow_paused
        self.root = Path(project[1])
        self.info, self.last, self.version = info, last, info["version"]
        self.cursor = 0
        self.conflicts = self.unknown = False
        self.stage = "local_check"
        self.stamp = None
        self.request_id = None

    @contextmanager
    def local(self, allow_paused=False):
        import conversation_hooks as hooks
        with sender.workspace(self.root / sender.STATE, lock_timeout=3) as (pub, host):
            identity, _ = auto_identity(pub, host, self.account, self.project, self.origin,
                                        allow_paused=allow_paused or self.allow_paused)
            require((pub.control(sender.AUTO_GRANT) or "").startswith(identity+"/"))
            stamp = hooks.automatic_stamp(pub)
            require(stamp and not pub.control(sender.CHAT_GRANT))
            if self.stamp is None:
                self.stamp = stamp
                self.since = int(pub.control(sender.AUTO_WINDOW))
                self.prefix = "auto-pending/" + stamp + "/"
                self.cycle = hooks.fingerprint(stamp, self.version, self.last)
            require(stamp == self.stamp)
            yield pub, host

    def snapshot(self, start=False, requested=False):
        """Use a durable row boundary. Hooks arriving mid-pass stay on their own interval."""
        import conversation_hooks as hooks
        with self.local(), hooks.store(self.root) as db, db:
            pattern = self.prefix+"*"
            if requested:
                # The request and cutoff commit together. A lost completion
                # reply must never turn a retry into a second early send.
                require(self.request_id)
                start = hooks.configured(db, LAST_REQUEST) != self.request_id
                if start:
                    db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)", (LAST_REQUEST, self.request_id))
            if start:
                db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)", (BOUNDARY, self.cycle))
            boundary = db.execute("SELECT rowid FROM controls WHERE key=? AND value=?",
                                  (BOUNDARY, self.cycle)).fetchone()
            page = []
            if boundary:
                page = db.execute("SELECT rowid,key FROM controls WHERE key GLOB ? AND rowid>? AND rowid<? "
                                  "ORDER BY rowid LIMIT ?", (pattern,self.cursor,boundary[0],CHAT_PAGE)).fetchall()
                if not page:
                    db.execute("DELETE FROM controls WHERE key=? AND value=?", (BOUNDARY, self.cycle))
            count, oldest, newest = db.execute(
                "SELECT count(*),min(t.answered),max(t.answered) FROM controls c LEFT JOIN turns t "
                "ON t.seq=CAST(substr(c.key,?) AS INTEGER) WHERE c.key GLOB ?",
                (len(self.prefix)+1, pattern)).fetchone()
            def millis(value):
                return int(datetime.fromisoformat(value).timestamp()*1000) if value else None
            # Remember the newest eligible completion even once its marker has
            # been retired. Never include turns from another consent window.
            latest_key = "auto-latest/"+self.stamp
            captured = hooks.configured(db, latest_key)
            if newest and (not captured or newest > captured):
                captured = newest
                db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)", (latest_key, captured))
            # A chat from before the website's start of sharing, by this computer's clock, stays local.
            # The website accepts no report that names it as the newest.
            if captured and millis(captured) < self.since:
                captured = None
            self.status = dict(project=self.project[0], workspace=self.project[3], version=self.version,
                               since=self.since, pending=count, oldest=millis(oldest), captured=millis(captured))
            self.info["chat_pending"] = count
            waiting = chats_set_aside(db, self.stamp)
            self.info["chat_set_aside"] = len(waiting)
            reason = waiting[0]["reason"] if waiting else None
            self.first_aside = ASIDE_REPORT.get(reason, reason)
            return page

    def settle(self, more, *, poll=False):
        """The state after a check. A chat set aside is reported until someone decides about it."""
        if more:
            return self.report("sending", poll=poll)
        if self.conflicts:
            return self.report("delayed", poll=poll, reason="upload_conflict")
        return self.report("blocked" if self.first_aside else "waiting", poll=poll, reason=self.first_aside)

    def set_aside(self, key, reason):
        """One chat leaves the queue with its seal and the reason. The next one goes on."""
        import conversation_hooks as hooks
        with self.local(), hooks.store(self.root) as db, db:
            seal = hooks.configured(db, key)
            require(seal is not None and db.execute("DELETE FROM controls WHERE key=?", (key,)).rowcount == 1)
            db.execute("INSERT INTO controls VALUES (?,?)",
                       (ASIDE + self.stamp + "/" + key[len(self.prefix):], json.dumps([reason, seal])))

    def refused(self, key, reason):
        """The website answered, and the answer concerns this chat only."""
        import conversation_hooks as hooks
        if reason == "invalid_upload" and self.first:
            # An older website does not know the app. Its chats wait, and each check asks again with another one.
            self.unknown = True
            with self.local() as (pub, _), hooks.store(self.root) as db, db:
                pub.set_control(REFUSED + "antigravity", "yes")
                db.execute("INSERT OR REPLACE INTO controls SELECT key,value FROM controls WHERE key=?", (key,))
            return
        if reason in ("invalid_upload", "relay_limit"):
            if reason == "invalid_upload":
                with self.local() as (pub, _):
                    pub.set_control(TAKEN + "antigravity", "")  # if an older website came back, the next ones wait
            return self.set_aside(key, reason)
        require(reason == "upload_conflict")
        tries = CONFLICT + self.stamp + "/" + key[len(self.prefix):]
        with self.local(), hooks.store(self.root) as db, db:
            count = int(hooks.configured(db, tries) or 0) + 1
            db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)", (tries, str(count)))
        if count >= CONFLICT_PASSES:
            return self.set_aside(key, reason)
        self.conflicts = True

    def report(self, state, *, poll=False, reason=None):
        # Only a regular, scoped sender pass may pick up the one supported
        # request. Optional status failures never advance a delivery receipt.
        try:
            def check():
                with self.local():
                    pass
            data = dict(self.status, state=state)
            if reason:
                data["reason"] = reason
                self.info["chat_reason"] = reason
            if poll or self.request_id:
                data["request_id"] = "" if poll else self.request_id
            result = request(self.origin, "chat-status", self.token, data, check)
            if poll and "request_id" in result:
                request_id = result["request_id"]
                require(isinstance(request_id, str) and re.fullmatch("[a-f0-9]{32}", request_id))
                require(result == {k: data[k] for k in ("workspace", "project", "since", "version")} |
                        {"request_id": request_id})
                return request_id
            require(result == {"version": self.version})
        except sender.ERRORS:
            self.info["chat_status_unconfirmed"] = True
        return None

    def pinned(self, db, scope):
        require(db is not None and sender.sender_id(db) == self.account)
        require(db.execute("SELECT origin,fingerprint,confirmed FROM relay WHERE id=1").fetchone()
                == (self.origin, digest(self.token), 1))
        require(db.execute("SELECT pin FROM destination").fetchall() ==
                [(encode(destination(self.origin, self.account)),)])
        require(db.execute("SELECT s.version,c.last_pass FROM relay_schedule s "
                           "JOIN relay_chat_schedule c USING(workspace) WHERE workspace=?",
                           (self.project[3],)).fetchone() == (self.version, self.last))
        if scope is not None:
            require(self.project in timer_projects(db, scope))
        else:
            require(db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects WHERE alias=?",
                               (self.project[0],)).fetchone() == self.project)

    def send_item(self, key):
        import conversation_hooks as hooks
        self.stage = "local_check"
        seq = int(key[len(self.prefix):])
        def checked(pub, host, allow_paused=False):
            return exchange(pub, host, self.account, self.project, self.origin, seq, automatic=self.stamp,
                            allow_paused=allow_paused or self.allow_paused)

        def retire(sent=False):
            """The chat leaves the queue. Once the website has it, its words leave this computer in the same step."""
            with hooks.store(self.root) as db, db:
                require(db.execute("DELETE FROM controls WHERE key=?", (key,)).rowcount == 1)
                if sent:
                    hooks.forget(db, [(seq,)])

        with self.local() as (pub, host):
            try:
                grant, data, expected = checked(pub, host)
            except AgentNotice:
                retire()  # Only after validation of the original seal.
                return
            # By this computer's clock the question came before the website confirmed sharing.
            # The consent does not cover it, and the website would refuse it. It stays local.
            if int(datetime.fromisoformat(data["asked"].replace("Z","+00:00")).timestamp()*1000) < self.since:
                retire()
                return
            self.first = data["client"] == "antigravity" and not pub.control(TAKEN + data["client"])
            if self.first and self.unknown:
                return
            item = data["item"]
            receipt = pub.control("archive/v1/receipt/"+item)
            if receipt is not None:
                if receipt != expected:
                    raise ChatBlocked("receipt_conflict")
                retire(sent=True)
                return

        # Let hooks record while HTTPS is in flight. Reopen the workspace
        # immediately before dispatch and before acknowledging this exact seal.
        def before():
            with self.local() as (pub, host):
                require(checked(pub, host)[0] == grant and not pub.control("archive/v1/receipt/"+item))
        self.stage = "policy_check"
        require(auto_policy(self.project, self.origin, self.token, self.version) == self.since)
        self.stage = "upload_unconfirmed"
        result = request(self.origin, "auto-chat", self.token, dict(data, version=self.version), before)
        self.stage = "receipt_mismatch"
        require(result == {"item": item, "digest": expected})
        self.stage = "save_receipt"
        # The website has the chat, also if recording was stopped meanwhile.
        with self.local(allow_paused=True) as (pub, host):
            require(checked(pub, host, allow_paused=True)[0] == grant)
            with pub.db:
                pub.db.executemany("INSERT OR REPLACE INTO controls VALUES (?,?)", [
                    ("archive/v1/receipt/"+item, expected), ("archive/v2/receipt/"+item, expected),
                    ("archive/v1/last", item), (TAKEN + data["client"], item), (REFUSED + data["client"], "")])
            retire(sent=True)
            self.info["auto_verified"] += 1

    def page(self, scope, deadline):
        import conversation_hooks as hooks
        with sender.registry(wait=sender.WAIT) as db:
            self.pinned(db, scope)
            # snapshot and each dispatch recheck the workspace and consent.
            self.stage = "local_check"
            for rowid, key in self.snapshot():
                if time.monotonic() >= deadline:
                    break
                try:
                    self.send_item(key)
                except ChatBlocked as exc:
                    self.set_aside(key, exc.args[0])
                except ChatRejected as exc:
                    # Pairing, permission and trouble on the website concern every chat. Stop and try later.
                    if exc.args[0] not in ("invalid_upload", "relay_limit", "upload_conflict"):
                        raise
                    self.refused(key, exc.args[0])
                self.cursor = rowid
            self.stage = "local_check"
            more = bool(self.snapshot())
            if not more:
                with self.local():
                    hooks.sweep(self.root)
            self.settle(more)
            return more

    def delay(self, scope, reason):
        self.info["unconfirmed"] = True
        with suppress(*sender.ERRORS):
            with sender.registry(wait=sender.WAIT) as db:
                self.pinned(db, scope)
                self.snapshot()
                self.report("delayed", reason=reason)


def plan_chats(db, drains, project, account, origin, token, info, *, due=False, allow_paused=False):
    try:
        # Seed from the existing deadline once, preserving any in-flight
        # boundary across upgrades. Manual requests never reset this clock.
        workspace = project[3]
        db.execute("CREATE TABLE IF NOT EXISTS relay_chat_schedule "
                   "(workspace TEXT PRIMARY KEY, last_pass INTEGER NOT NULL)")
        db.execute("INSERT OR IGNORE INTO relay_chat_schedule SELECT workspace,last_pass "
                   "FROM relay_schedule WHERE workspace=?", (workspace,))
        last, = db.execute("SELECT last_pass FROM relay_chat_schedule WHERE workspace=?", (workspace,)).fetchone()
        now = int(time.time())
        start = due or elapsed(last, 60 * info["minutes"])
        task = ChatDrain(project, account, origin, token, info, now if start else last, allow_paused)
        more = bool(task.snapshot(start))
        if start:
            db.execute("UPDATE relay_chat_schedule SET last_pass=? WHERE workspace=?", (now, workspace))
        task.request_id = task.settle(more, poll=True)
        if task.request_id:
            more = bool(task.snapshot(requested=True))
            task.settle(more)
            info["chat_request"] = "received"
        if start or more or task.request_id:
            info["auto_verified"] = 0
            if more:
                drains.append(task)
    except sender.ERRORS:
        info["unconfirmed"] = True


def drain_chats(drains, scope, deadline):
    """Round-robin among due projects. Only an explicit 429 is retried here."""
    retries = 0
    tasks = tuple(drains)
    previous = 0
    while drains:
        current, drains = drains, []
        for index, task in enumerate(current):
            if time.monotonic() >= deadline:
                for rest in current[index:] + drains:
                    rest.delay(scope, "time_budget")
                return
            try:
                if task.page(scope, deadline):
                    drains.append(task)
                    time.sleep(.15)  # a choice of a person that waits for the registry goes first
            except ChatThrottled:
                # Shared device budget resets at the next UTC minute. Never
                # sleep with a project or registry locked. Bound repeated 429s.
                delivered = sum(t.info["auto_verified"] for t in tasks)
                if delivered > previous:
                    retries = 0
                    previous = delivered
                wait = 62 - time.time() % 60
                drains = current[index+1:] + drains + [task]
                if retries >= 2 or time.monotonic()+wait >= deadline:
                    for rest in drains:
                        rest.delay(scope, "rate_limit")
                    return
                retries += 1
                time.sleep(wait)
                break
            except ChatRejected as exc:
                task.delay(scope, exc.args[0])
            except sender.ERRORS:
                task.delay(scope, task.stage)


def github_fingerprint(root):
    """A grouping hint only. Read the exact checkout's local origin, without contacting GitHub."""
    from desktop_support import git_command, same_root

    def git(*args):
        command, env = git_command()
        return subprocess.run([*command, *args], executable=command[0], cwd=root, env=env,
                              stdin=subprocess.DEVNULL, **no_console(),
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=5).stdout
    try:
        if (not root.is_absolute() or root != root.resolve() or
                not (root / ".git").exists() or (root / ".git").is_symlink()):
            return None
        if not same_root(git("rev-parse", "--show-toplevel"), root):
            return None
        raw = git("config", "--local", "--no-includes", "--null", "--get-all", "remote.origin.url")
        if raw.count(b"\0") != 1 or not raw.endswith(b"\0"):
            return None
        url = raw[:-1].decode("ascii").lower()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, UnicodeError):
        return None
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com(?::22)?/)"
                         r"([a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?)/([a-z0-9._-]{1,104})/?", url)
    if not match:
        return None
    owner, repo = match.groups()
    repo = repo.removesuffix(".git")
    if not repo or repo in (".", "..") or len(repo) > 100 or "--" in owner:
        return None
    return hashlib.sha256(f"project-monitor:github:v1:{owner}/{repo}".encode("ascii")).hexdigest()


def _connect_route(origin, token, row, join_timer, match_github=False, *, account=None):
    data = dict(project=row[0], workspace=row[3], discussion=row[5])
    registration = dict(data, start_hourly=1) if join_timer else dict(data)
    if match_github:
        require(account is not None)
        root = Path(row[1])
        with sender.workspace(root / sender.STATE, lock_timeout=3) as (pub, host):
            def guard():
                sender.joinable(pub, host, account, row)
            guard()
            registration["github_fingerprint"] = github_fingerprint(root)
            guard()
            result = request(origin, "connect-project", token, registration, guard)
            guard()
    else:
        result = request(origin, "connect-project", token, registration)
    require(type(result.get("enabled")) is int and result["enabled"] in (0, 1) and
            result == dict(data, enabled=result["enabled"]))
    return registration, result


def connect_project(root, origin, *, join_timer=False, match_github=False, setup_discussion=None,
                    ensure_sender=False, setup_basic=None, browser_pairing=None, cancel=None, gui_guard=None):
    """Register metadata. Only an explicit Setup request may start the sender."""
    validate(origin)
    require(not ensure_sender or (join_timer and (setup_discussion is not None or setup_basic is not None
                                                  or browser_pairing is not None)))
    if setup_basic is not None:
        require(sys.platform == "darwin" and join_timer and ensure_sender and
                setup_discussion is None and not match_github)
    browser_approved = False
    def preflight(db):
        if ensure_sender and setup_basic is None:
            import project_timer
            if project_timer.PLATFORM in ("darwin", "win32"):
                import desktop_jobs
                try:
                    desktop_jobs.check_sender(db, (origin, account, row[0], row[3]),
                                              project_timer.HERE / "project_timer.py", project_timer.PLATFORM)
                except Exception:  # Includes platform-specific COM failures.
                    raise DesktopSenderConflict("Could not verify this login's background sender.") from None
    def lookup(db):
        require(db is not None)
        if not browser_approved and cancel is not None and cancel.is_set():
            raise DeliveryError("Pairing cancelled")
        if gui_guard is not None:
            gui_guard(db)
        account = sender.sender_id(db)
        project = db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects WHERE root=?",
                             (str(root),)).fetchone()
        require(project is not None)
        if setup_discussion is not None:
            require(project[0] == setup_discussion and root == root.resolve())
        if setup_basic is not None:
            require(project[0] == setup_basic and root == root.resolve())
            scope = (origin, account, project[0], project[3])
            basic_registration(db, project, scope)
            pins = db.execute("SELECT pin FROM destination").fetchall() if table_exists(db, "destination") else []
            expected_pin = [(encode(destination(origin, account)),)]
            require(pins in ([], expected_pin))
            if table_exists(db, "relay"):
                pair_rows = db.execute("SELECT id,origin,fingerprint,confirmed FROM relay").fetchall()
                require(len(pair_rows) <= 1)
                if pair_rows:
                    pair_id, paired_origin, fingerprint, confirmed = pair_rows[0]
                    require(pair_id == 1 and paired_origin == origin and confirmed in (0, 1) and
                            isinstance(fingerprint, str) and re.fullmatch("[0-9a-f]{64}", fingerprint))
                    if confirmed:
                        require(pins == expected_pin)
            import project_timer
            project_timer.check_basic_sender(scope)
        with sender.workspace(root / sender.STATE, lock_timeout=3) as (pub, host):
            sender.joinable(pub, host, account, project)
            if setup_basic is not None:
                require(basic_workspace(pub, host, account, project))
        return account, project
    with sender.registry(wait=sender.WAIT) as db:
        account, row = lookup(db)
        table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='relay'").fetchone()
        paired = table and db.execute("SELECT 1 FROM relay").fetchone()
        if browser_pairing is not None and paired:
            if db.execute("SELECT 1 FROM relay WHERE confirmed=0").fetchone():
                raise BrowserPairingUnconfirmed("Previous pairing is unconfirmed")
        preflight(db)
    if not paired:
        if browser_pairing is not None:
            def check_pairing(db):
                require(lookup(db) == (account, row))
                preflight(db)
            def pairing_display(value):
                nonlocal browser_approved
                if value is None:
                    browser_approved = True
                browser_pairing(value)
            pair(origin, automatic=True, check=check_pairing, browser=pairing_display, cancel=cancel)
        elif not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise SystemExit("First pairing needs this command in your own interactive terminal.")
        elif setup_basic is None:
            pair(origin, automatic=True)
        else:
            def check_pairing(db):
                require(lookup(db) == (account, row))
            pair(origin, automatic=True, check=check_pairing)
    if setup_discussion is not None and not row[5]:
        # Reconcile an interrupted opt-in before the strict connect call, which
        # otherwise rejects a newer remote permission and a still-basic desktop.
        allow_future_discussion(root, origin, setup_target=(account, row), start_hourly=join_timer)
        row = (*row[:5], 1)
    with sender.registry(wait=sender.WAIT) as db:
        require(lookup(db) == (account, row))
        preflight(db)
        require(db.execute("SELECT pin FROM destination").fetchall() == [(encode(destination(origin, account)),)])
        pairing = db.execute("SELECT fingerprint FROM relay WHERE id=1 AND confirmed=1 AND origin=?", (origin,)).fetchone()
        require(pairing is not None)
        key, = pairing
        token = keyring(origin, account, key)
        if setup_basic is not None:
            existing_routes = policies(request(origin, "settings", token, {}), account)
            require(set(existing_routes) <= {row[0]})
            if row[0] in existing_routes:
                require(existing_routes[row[0]]["workspace"] == row[3])
        registration, result = _connect_route(origin, token, row, join_timer, match_github, account=account)
        if join_timer:
            routes = policies(request(origin, "settings", token, {}), account)
            if setup_basic is not None:
                require(set(routes) == {row[0]})
            policy = routes.get(row[0])
            require(lookup(db) == (account, row))
            info = acknowledge(db, row, policy, origin, token)
            db.execute("CREATE TABLE IF NOT EXISTS timer_projects (workspace TEXT PRIMARY KEY, identity TEXT NOT NULL)")
            db.execute("INSERT OR REPLACE INTO timer_projects VALUES (?,?)",
                       (row[3], timer_identity(row, origin, account, key)))
            if ensure_sender:
                import project_timer
                require(lookup(db) == (account, row))
                try:
                    scope = (origin, account, row[0], row[3])
                    if setup_basic is None:
                        timer_status = project_timer.ensure_sender(db, scope)
                    else:
                        timer_status = project_timer.ensure_sender(db, scope, basic_only=True)
                except sender.ERRORS:
                    raise SystemExit("Sender setup incomplete. Check the login scheduler, paired Python, "
                                     "checkout and existing Project Monitor job. Retry Setup without "
                                     "unregistering. No manual send was attempted.") from None
    if match_github:
        print("GitHub matching hint registered. Grouping needs administrator review." if
              registration["github_fingerprint"] else "GitHub matching unavailable. Use manual grouping.")
    if join_timer:
        print("Dashboard registration verified.", timer_status if ensure_sender else
              "Joined the desktop sender. No timer started.",
              "Interval:", info["minutes"], "minutes. Sharing", "on." if info["enabled"] else "off.",
              "No notes or conversations sent.")
    else:
        print("Dashboard registration verified. Uploads", "already on." if result["enabled"] else "off.",
              "No notes or conversations sent. Refresh the dashboard.")


def allow_future_discussion(root, origin, *, setup_target=None, start_hourly=False):
    """Apply a private terminal decision or a folder-scoped, explicit Setup grant."""
    validate(origin)
    require(root == root.resolve())
    if setup_target is None:
        require(sys.stdin.isatty() and sys.stdout.isatty())

    @contextmanager
    def target(db):
        require(db is not None)
        account = sender.sender_id(db)
        project = db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects WHERE root=?",
                             (str(root),)).fetchone()
        require(project and sender.notes.slug(project[0]) == project[0] and project[5] in (0, 1))
        relay = db.execute("SELECT fingerprint FROM relay WHERE id=1 AND confirmed=1 AND origin=?",
                           (origin,)).fetchone()
        require(relay and db.execute("SELECT pin FROM destination").fetchall() ==
                [(encode(destination(origin, account)),)])
        fingerprint, = relay
        require(re.fullmatch("[0-9a-f]{64}", fingerprint))
        joined = None
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='timer_projects'").fetchone():
            joined = db.execute("SELECT identity FROM timer_projects WHERE workspace=?", (project[3],)).fetchone()
            require(joined is None or joined == (timer_identity(project, origin, account, fingerprint),))
        with sender.workspace(root / sender.STATE, lock_timeout=3) as (pub, host):
            sender.ready(pub, host, project[2], project[3])
            require(not sender.sharing_stopped(pub, account, project))
            if not project[5]:
                require(not any(pub.control(k) for k in (sender.CHAT_GRANT, sender.EXTRA_GRANT,
                                                        sender.AUTO_GRANT, sender.AUTO_WINDOW)))
                # Atomic multi-file commits require on-disk rollback journals.
                for connection in (db, pub.db):
                    mode, = connection.execute("PRAGMA journal_mode").fetchone()
                    require(mode in ("delete", "truncate", "persist") and
                            connection.execute("PRAGMA synchronous").fetchone()[0] >= 2)
            yield (account, project, fingerprint, joined, pub.control("scope"),
                   pub.control("pause-epoch"), pub.control(sender.CHAT_EPOCH)), pub

    with sender.registry() as db, target(db) as (proposal, _):
        account, project, fingerprint, joined = proposal[:4]
        if setup_target is not None:
            require((account, project) == setup_target and project[5] == 0)
        if project[5]:
            print("Discussion is already allowed locally. If the dashboard disagrees, review the registration "
                  "with your administrator. No changes made.")
            return

    alias, workspace = project[0], project[3]
    if setup_target is None:
        print(f"Project {alias} in {root}\nDashboard {origin}")
        print("Allow dashboard administrators to include the question and discussion in detailed summaries "
              "for new investigations only. Existing and pending investigations stay basic.")
        print("This updates the folder permission on the dashboard and computer. Sharing settings and timing "
              "stay unchanged. Automatic sharing of actual chats requires separate consent.")
        try:
            answer = input("Type ALLOW to confirm or press Enter to cancel. ")
        except (EOFError, KeyboardInterrupt):
            answer = ""
        if answer != "ALLOW":
            print("Cancelled. No changes made.")
            return

    # No locks during confirmation. Keep the workspace available to capture during HTTPS.
    # A lost response leaves the local limit in place. Repeating this command reconciles it.
    with sender.registry() as db:
        with target(db) as (current, _):
            require(current == proposal)
        token = keyring(origin, account, fingerprint)
        policy = policies(request(origin, "settings", token, {}), account).get(alias)
        previous = None
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='relay_schedule'").fetchone():
            previous = db.execute("SELECT version FROM relay_schedule WHERE workspace=?", (workspace,)).fetchone()
        if policy is None and setup_target is not None:
            # A local-only registration may never have reached the dashboard.
            # Link it as basic first. Never recreate a previously synced route.
            require(previous is None and joined is None)
            with target(db) as (current, _):
                require(current == proposal)
            _connect_route(origin, token, project, start_hourly)
            policy = policies(request(origin, "settings", token, {}), account).get(alias)
        require(policy and policy["workspace"] == workspace)
        version = policy["version"]
        require(previous is None or previous[0] <= version)
        with target(db) as (current, _):
            require(current == proposal)
        scope = dict(project=alias, workspace=workspace, version=version)
        reply = request(origin, "allow-future-discussion", token, scope)
        require(isinstance(reply, dict) and type(reply.get("version")) is int and
                version <= reply["version"] <= version + 1 and reply["version"] < 2**53 and
                type(reply.get("discussion")) is int and
                reply == dict(scope, version=reply["version"], discussion=1))

        with target(db) as (current, pub):
            require(current == proposal)
            # One transaction across the registry and the verified, locked publisher.
            # Only read note references. Protect every slot, including unsent ones and
            # anything created while the permission change was in flight.
            slots = [slot for slot, _ in sender.slots(pub)]
            db.execute("ATTACH DATABASE ? AS publisher", (str(pub.root / "publisher.sqlite"),))
            db.executemany("INSERT OR REPLACE INTO publisher.controls VALUES (?, '1')",
                           ((f"{sender.ORIGIN}/{account}/{alias}/{slot}/standard",) for slot in slots))
            db.execute("INSERT OR REPLACE INTO publisher.controls VALUES (?,?)",
                       (sender.CHAT_EPOCH, secrets.token_hex(16)))
            require(db.execute("UPDATE publisher.controls SET value=? WHERE key=? AND value=?",
                               (sender.registration(account, alias, 1, False), sender.REGISTRATION,
                                sender.registration(account, alias, 0, False))).rowcount == 1)
            require(db.execute("UPDATE projects SET discussion=1 WHERE root=? AND alias=? AND origin=? AND discussion=0",
                               (str(root), alias, workspace)).rowcount == 1)
            if joined:
                updated = timer_identity((*project[:5], 1), origin, account, fingerprint)
                require(db.execute("UPDATE timer_projects SET identity=? WHERE workspace=? AND identity=?",
                                   (updated, workspace, joined[0])).rowcount == 1)
            db.commit()
    print("Future discussion permission saved. Refresh Projects. No notes or chats sent.")


def follow_chat_settings(root, origin, alias, clients):
    """Explicit per-folder Setup grant. Sync only this policy. No enrollment, send or timer."""
    import folder_mode
    validate(origin)
    import conversation_hooks as hooks
    require(clients in hooks.CLIENTS)
    with sender.registry() as db:
        require(db is not None)
        account = sender.sender_id(db)
        project = db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects WHERE root=?",
                             (str(root),)).fetchone()
        require(project and project[0] == alias and project[5] == 1)
        require(db.execute("SELECT pin FROM destination").fetchall() == [(encode(destination(origin, account)),)])
        key = db.execute("SELECT fingerprint FROM relay WHERE id=1 AND confirmed=1 AND origin=?", (origin,)).fetchone()
        require(key)
        with sender.workspace(root / sender.STATE, lock_timeout=3) as (pub, host):
            identity, installed = auto_identity(pub, host, account, project, origin)
            require(clients == ",".join(installed) and not pub.control(sender.CHAT_GRANT))
            token = keyring(origin, account, key[0])
            policy = policies(request(origin, "settings", token, {}), account).get(alias)
            require(policy and policy["workspace"] == project[3])
            version = policy["version"]
            previous = db.execute("SELECT last_pass,version FROM relay_schedule WHERE workspace=?",
                                  (project[3],)).fetchone() if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='relay_schedule'").fetchone() else None
            require(not previous or version >= previous[1])
            since = auto_policy(project, origin, token, version) if policy["enabled"] and policy["detail"] else 0
            require(auto_identity(pub, host, account, project, origin) == (identity, installed))
            grant = pub.control(sender.AUTO_GRANT) or ""
            if not grant.startswith(identity+"/"):
                grant = identity+"/"+secrets.token_hex(16)
            with pub.db:
                pub.db.executemany("INSERT OR REPLACE INTO controls VALUES (?,?)",
                                   [(sender.AUTO_GRANT, grant), (sender.AUTO_WINDOW, str(since) if since else ""), opened()])
                folder_mode.remember(folder_mode.Switches(pub.db), "chat")
            print(json.dumps(dict(project=alias, clients=installed, consent=True,
                                  synchronized=bool(since), version=version)))
