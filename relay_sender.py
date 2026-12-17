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
from contextlib import suppress

import codex_note
import github_sender as sender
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
    """Linux Secret Service, fail closed if missing or locked. No disk fallback."""
    try:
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
        raise DeliveryError("Linux Secret Service unavailable") from None


def prompt():
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            code = getpass.getpass("One-time relay enrollment code: ")
        except (EOFError, getpass.GetPassWarning):
            raise DeliveryError("Private terminal required") from None
    require(re.fullmatch("[a-f0-9]{48}", code))
    return code


def request(origin, action, secret, data, before=None):
    connection = None
    try:
        host = validate(origin).removeprefix("https://")
        require(action in ("check", "enroll", "upload", "settings", "ack", "chat-check", "chat",
                           "auto-check", "auto-chat", "history-check", "history-chat", "history-progress",
                           "native-begin", "native-chat",
                           "attachment", "pair-status", "connect-project"))
        require(re.fullmatch("[0-9a-f]{48}" if action in ("enroll","pair-status") else "[0-9a-f]{64}", secret))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_default_certs()
        connection = http.client.HTTPSConnection(host, timeout=60, context=context)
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
        require(response.status == 200)
        limit = 32768 if action == "settings" else 1024
        raw = response.read(limit + 1)
        require(len(raw) <= limit)
        result = json.loads(raw, object_pairs_hook=codex_note._unique)
        require(isinstance(result, dict))
        return result
    except Exception:
        raise DeliveryError("Relay request unavailable or unconfirmed") from None
    finally:
        if connection is not None:
            with suppress(Exception):
                connection.close()


def destination(origin, account):
    return ("relay-v1", validate(origin), account)


def pair(origin, *, automatic=False):
    """Desktop-initiated enrollment. Only a digest crosses the manual approval channel."""
    validate(origin)
    require(sys.stdin.isatty() and sys.stdout.isatty())
    with sender.registry() as db:
        require(db is not None and db.execute("SELECT 1 FROM projects LIMIT 1").fetchone())
        account = sender.sender_id(db)
        tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "destination" in tables:
            require(db.execute("SELECT pin FROM destination").fetchall() in
                    ([], [(encode(destination(origin, account)),)]))
        if "relay" in tables:
            require(db.execute("SELECT 1 FROM relay LIMIT 1").fetchone() is None)
    # No database lock during the operator's review. Never print the invitation.
    code = secrets.token_hex(24)
    fingerprint = hashlib.sha256(code.encode("ascii")).hexdigest()
    if automatic:
        print("In", origin+"/settings", "choose Pair computer. Approve only this request:")
        print(account+"."+fingerprint, flush=True)
        for _ in range(90):
            state = request(origin, "pair-status", code, {"sender":account})
            require(set(state)=={"ready"} and type(state["ready"]) is bool)
            if state["ready"]:
                break
            time.sleep(10)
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
    enroll(origin, pairing=(account, code))


def enroll(origin, *, pairing=None):
    """Bind only the registered login. A lost response can be checked without a second invitation."""
    validate(origin)
    with sender.registry() as db:
        require(db is not None and db.execute("SELECT 1 FROM projects LIMIT 1").fetchone())
        account = sender.sender_id(db)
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


def scoped_project(db, scope):
    """Resolve an explicitly pinned timer inside the same transaction as the pass."""
    url, account, alias, workspace = scope
    require(sender.sender_id(db) == account)
    require(db.execute("SELECT origin,confirmed FROM relay").fetchall() == [(validate(url), 1)])
    require(db.execute("SELECT pin FROM destination").fetchall() == [(encode(destination(url, account)),)])
    project = db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects WHERE alias=?",
                         (sender.notes.slug(alias),)).fetchone()
    require(project and (project[0], project[3]) == (alias, workspace))
    schedule = db.execute("SELECT last_pass FROM relay_schedule WHERE workspace=?", (workspace,)).fetchone()
    require(schedule and type(schedule[0]) is int and schedule[0] > 0)
    return project


def timer_identity(project, origin, account, fingerprint):
    alias, root, label, workspace, _, discussion = project
    return encode([destination(origin, account), fingerprint, alias, root, label, workspace, discussion])


def timer_projects(db, scope):
    """Keep the installed unit's original pin. Add only explicit grants on the same pairing."""
    first = scoped_project(db, scope)
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='timer_projects'").fetchone():
        return [first]
    origin, account, _, workspace = scope
    fingerprint, = db.execute("SELECT fingerprint FROM relay WHERE id=1").fetchone()
    rows = db.execute("SELECT p.alias,p.root,p.label,p.origin,p.baseline,p.discussion,t.identity "
                      "FROM timer_projects t JOIN projects p ON p.origin=t.workspace "
                      "WHERE t.workspace<>? ORDER BY p.alias", (workspace,))
    return [first] + [row[:-1] for row in rows
                      if row[-1] == timer_identity(row[:-1], origin, account, fingerprint)]


def acknowledge(db, project, policy, origin, token):
    """Confirm just the settings version. Never count a check-in as a delivery."""
    name, _, _, workspace, _, consent = project
    require(policy and policy["project"] == name and policy["workspace"] == workspace)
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
    return dict(enabled=bool(policy["enabled"]), minutes=policy["minutes"], discussion=discussion,
                version=version, due=last == 0 or time.time() >= last + 60 * policy["minutes"])


def send_once(*, settings_only=False, scope=None):
    """One outbound check. A local launcher controls whether and when this runs."""
    results = {}
    with sender.registry() as db:
        require(db is not None)
        account = sender.sender_id(db)
        if scope is not None:
            projects = timer_projects(db, scope)
        else:
            projects = db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects ORDER BY alias")
        # The registry lock excludes local stop/resume changes until the pass ends.
        # Closed folders do not check in. An entirely stopped login needs no secret.
        active = []
        for project in projects:
            try:
                with sender.workspace(Path(project[1]) / sender.STATE) as (pub, _):
                    if sender.sharing_stopped(pub, account, project):
                        results[project[0]] = {"sharing_stopped": True}
                    else:
                        active.append(project)
            except sender.ERRORS:
                results[project[0]] = {"unavailable": True}
        if not active:
            return results
        row = db.execute("SELECT origin,fingerprint FROM relay WHERE id=1 AND confirmed=1").fetchone()
        require(row)
        origin, fingerprint = row
        pin = encode(destination(origin, account))
        require(db.execute("SELECT pin FROM destination").fetchall() == [(pin,)])
        token = keyring(origin, account, fingerprint)
        routes = policies(request(origin, "settings", token, {}), account)
        for project in active:
            name, workspace = project[0], project[3]
            try:
                info = acknowledge(db, project, routes.get(name), origin, token)
            except sender.ERRORS:
                results[name] = {"unavailable": True}
                continue
            version, discussion = info["version"], info["discussion"]
            results[name] = info
            try:
                automatic = sync_automatic(project, account, origin, token, version,
                                           discussion and info["enabled"])
                if automatic:
                    info["automatic"] = "ready"
            except sender.ERRORS:
                automatic = False
                info["automatic"] = "unavailable"
            if settings_only or not info["enabled"] or not info["due"]:
                continue
            try:
                inbox = Relay(origin, account, fingerprint, version)
                def source_for(pub, slot, rev):
                    return source_link(pub, project, slot, rev, automatic, origin, token, version)
                stats = sender.process(account, project, inbox, standard_only=not discussion, source_for=source_for)
                stats.pop("discussion")
                info.update(stats)
                if not (stats["blocked"] or stats.get("unconfirmed")):
                    db.execute("UPDATE relay_schedule SET last_pass=? WHERE workspace=?",
                               (int(time.time()), workspace))
                    if discussion and not stats.get("pending"):
                        try:
                            receipt = deliver_exchange(project, account, origin, token, version)
                            if receipt:
                                info["archive"] = receipt
                            if automatic:
                                info["auto_verified"] = deliver_automatic(project, account, origin, token, version)
                                history = deliver_history(project, account, origin, token, version)
                                if history is not None:
                                    info["history"] = history
                        except sender.ERRORS:
                            info["archive"] = "unconfirmed"
                            info["unconfirmed"] = True
                        if not info.get("unconfirmed"):
                            try:
                                import chat_extras
                                extra = chat_extras.deliver(project, account, origin, token, version)
                                if extra:
                                    info["attachment"] = extra
                            except sender.ERRORS:
                                info["attachment"] = "unconfirmed"
                                info["unconfirmed"] = True
            except sender.ERRORS:
                info["unavailable"] = True
    return results


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def thread_id(workspace, chat):
    return _sha(encode(["thread-v1", workspace, chat]))[:32]


def source_link(pub, project, slot, rev, automatic, origin, token, version):
    """Only an attributed summary and its own consented hook thread can be linked."""
    import conversation_hooks as hooks
    label, _ = codex_note._assignment(pub, slot, rev)
    if not label or not re.fullmatch(r"(claude|codex)-[0-9a-f]{16}", label):
        return None
    client = label.split("-")[0]
    workspace = project[3]
    thread = thread_id(workspace, label)
    # No reads of questions, answers, other clients or transcript files.
    approved = pub.control("archive/v1/thread/" + thread) == hooks.enrollment(pub)
    if not (approved or automatic):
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
    if not automatic:
        state = request(origin, "chat-check", token, dict(project=project[0], workspace=workspace, version=version))
        if state != dict(archive=1, version=version):
            return None
    return dict(client=client, thread=thread)


def exchange(pub, host, account, project, origin, selection, *, automatic=None):
    """Resolve only the chosen complete turn, with both locks held by the caller."""
    import conversation_hooks as hooks
    alias, folder, label, workspace, _, discussion = project
    sender.ready(pub, host, label, workspace)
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
        require(row is not None)
        seq, client, chat, asked, question, answered, answer = row
        if automatic:
            require(hooks.automatic_stamp(pub)==automatic)
            require(hooks.configured(db, "auto-pending/"+automatic+"/"+str(seq)) ==
                    hooks.fingerprint(automatic, *row))
        require(client in hooks.CONFIG and hooks.configured(db, client) and
                hooks.configured(db, "registration/" + str(seq)) == hooks.enrollment(pub))
        require(hooks.allowed(question) and hooks.allowed(answer))
    def instant(raw):
        value = datetime.fromisoformat(raw)
        require(value.tzinfo is not None)
        return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    asked, answered = instant(asked), instant(answered)
    require(asked <= answered)
    for body in (question, answer):
        require(not re.search(r"[\x00-\x08\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069]", body))
    thread = thread_id(workspace, chat)
    item = _sha(encode(["exchange-v1", workspace, thread, seq, asked]))
    payload, checksum = chat_payload(workspace, alias, thread, item, client, asked, answered, question, answer)
    approval = _sha(encode([account, origin, payload, hooks.enrollment(pub), pub.control("pause-epoch")]))
    return [seq, approval], payload, checksum


def chat_payload(workspace, alias, thread, item, client, asked, answered, question, answer):
    """The private viewer and both local sources use the same canonical Markdown."""
    payload = dict(workspace=workspace, project=alias, thread=thread, item=item, client=client,
                   asked=asked, answered=answered, question=question, answer=answer)
    def indent(value):
        return "    " + value.replace("\n", "\n    ")
    markdown = (f"# {client} · {thread}\n\n## Question · {asked}\n\n" + indent(question)
                + f"\n\n## Answer · {answered}\n\n" + indent(answer) + "\n")
    require(len(markdown.encode()) <= 65536 and len(encode(payload).encode()) <= 98000)
    return payload, _sha(markdown)


def review_exchange(root, choice):
    """Offline. Never hold a project or registry lock while waiting for a human."""
    def review(approved=None):
        with sender.registry() as db:
            require(db is not None)
            account = sender.sender_id(db)
            project = db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects WHERE root=?",
                                 (str(root),)).fetchone()
            require(project is not None)
            with sender.workspace(root / sender.STATE, lock_timeout=3) as (pub, host):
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
                selection = choice if choice in ("latest", "claude", "codex") else int(choice)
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
        data, expected = checked()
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


def auto_identity(pub, host, account, project, origin):
    import conversation_hooks as hooks
    alias, folder, label, workspace, _, discussion = project
    sender.ready(pub, host, label, workspace)
    require(discussion == 1 and not sender.sharing_stopped(pub, account, project))
    root = Path(folder)
    require(hooks.project(root) == pub.root)
    with hooks.store(root) as db:
        clients = {c: hooks.configured(db, c) for c in hooks.CONFIG if hooks.configured(db, c)}
        require(clients and all(hooks.installed(root, c, cmd, from_timer=True) for c, cmd in clients.items()))
    return hooks.fingerprint(origin, account, alias, workspace, folder, hooks.enrollment(pub),
                             pub.control("pause-epoch"), clients), sorted(clients)


def automatic_consent(root, choice):
    """One local decision, never made by a remote switch. No network or transcript reads."""
    import conversation_hooks as hooks
    require(choice in ("enable", "disable", "status"))

    def apply(confirmation=None):
        with sender.registry() as db:
            require(db is not None)
            account = sender.sender_id(db)
            project = db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects WHERE root=?",
                                 (str(root),)).fetchone()
            require(project is not None)
            with sender.workspace(root / sender.STATE, lock_timeout=3) as (pub, host):
                if choice == "disable":
                    pub.set_control(sender.AUTO_GRANT, "")
                    pub.set_control(HISTORY_PERMISSION, "")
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
                    access = history_access(pub) if armed else None
                    print(json.dumps(dict(project=project[0], consent=armed, synchronized=bool(stamp),
                                          history_allowed=bool(access), admin_history_allowed=access == "admins",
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


def sync_automatic(project, account, origin, token, version, enabled):
    with sender.workspace(Path(project[1]) / sender.STATE) as (pub, host):
        grant = pub.control(sender.AUTO_GRANT)
        if not grant:
            return False
        if not enabled:
            pub.set_control(sender.AUTO_WINDOW, "")
            return False
        identity, _ = auto_identity(pub, host, account, project, origin)
        require(grant.startswith(identity+"/"))
        since = auto_policy(project, origin, token, version)
        window = str(since) if since else ""
        if window != pub.control(sender.AUTO_WINDOW):
            pub.set_control(sender.AUTO_WINDOW, window)
        return bool(since)


HISTORY_PERMISSION = "archive/history/permission"
HISTORY_PROGRESS = "archive/history/progress"


def history_access(pub):
    """An untagged grant predates administrator requests and stays owner-only."""
    grant = pub.control(sender.AUTO_GRANT)
    permission = pub.control(HISTORY_PERMISSION)
    if grant and permission:
        digest = _sha(grant)
        if permission == digest:
            return "owner"
        if permission == "admins/" + digest:
            return "admins"
    return None


def deliver_history(project, account, origin, token, version):
    """Process one bounded page of an authorized history request. Never inspect native app logs."""
    import conversation_hooks as hooks
    root = Path(project[1])
    scope = dict(project=project[0], workspace=project[3], version=version)
    with sender.workspace(root / sender.STATE) as (pub, host):
        grant = pub.control(sender.AUTO_GRANT)
        access = history_access(pub)
        if not access:
            return None
        check_scope = dict(scope, admin_history=True) if access == "admins" else scope
        stamp = hooks.automatic_stamp(pub)

        def ready():
            identity, clients = auto_identity(pub, host, account, project, origin)
            require(grant.startswith(identity + "/") and pub.control(sender.AUTO_GRANT) == grant and
                    history_access(pub) == access and stamp and
                    hooks.automatic_stamp(pub) == stamp and not pub.control(sender.CHAT_GRANT))
            return clients

        clients = ready()
        job = request(origin, "history-check", token, check_scope)
        if job == {"job": None}:
            return None
        require(set(job) == {"job", "start", "cutoff"} and isinstance(job["job"], str) and
                re.fullmatch(r"(?:admin-)?[a-f0-9]{32}", job["job"]) and
                (access == "admins" or not job["job"].startswith("admin-")) and type(job["start"]) is int and
                type(job["cutoff"]) is int and 0 <= job["start"] < job["cutoff"] < 253402300799999 and
                job["start"] in (0, job["cutoff"] - 604800000))
        key = hooks.fingerprint(job, stamp, scope)
        progress = json.loads(pub.control(HISTORY_PROGRESS) or "{}")
        if progress.get("key") != key:
            progress = dict(key=key, cursor=0, verified=0, existing=0, skipped=0)
        require(all(type(progress[k]) is int and progress[k] >= 0
                    for k in ("cursor", "verified", "existing", "skipped")))
        # Registration and consent epochs exclude old identities, pauses and local stops.
        # Use the server cutoff for replies as well as prompts, including on restarts.
        def limit(ms):
            return datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds")
        with hooks.store(root) as db:
            rows = db.execute(
                "SELECT seq,client FROM turns t JOIN controls r ON r.key='registration/'||t.seq "
                "WHERE seq>? AND r.value=? AND epoch IS ? AND question IS NOT NULL AND reply IS NOT NULL "
                "AND substr(asked,1,23)>=? AND substr(answered,1,23)<=? ORDER BY seq LIMIT 101",
                (progress["cursor"], hooks.enrollment(pub), pub.control("pause-epoch"),
                 limit(job["start"]), limit(job["cutoff"]))).fetchall()
        sent = 0
        for seq, client in rows[:100]:
            if sent >= 5:
                break
            def checked():
                require(client in ready())
                return exchange(pub, host, account, project, origin, seq)
            ready()
            receipt = None
            try:
                approval, data, expected = checked()
            except DeliveryError:
                # Policy/identity failures stop the job. An ineligible pair stays local.
                ready()
                progress["skipped"] += 1
            else:
                item = data["item"]
                seen = pub.control("archive/v1/receipt/" + item)
                if seen is not None:
                    require(seen == expected)
                    progress["existing"] += 1
                else:
                    require(request(origin, "history-check", token, check_scope) == job)
                    def recheck():
                        require(checked()[0] == approval)
                    result = request(origin, "history-chat", token, dict(data, version=version, job=job["job"]), recheck)
                    recheck()
                    require(result == {"item": item, "digest": expected})
                    receipt = [("archive/v1/receipt/" + item, expected),
                               ("archive/v1/thread/" + data["thread"], hooks.enrollment(pub)),
                               ("archive/v1/last", item)]
                    progress["verified"] += 1
                    sent += 1
            progress["cursor"] = seq
            with pub.db:
                pub.db.executemany("INSERT OR REPLACE INTO controls VALUES (?,?)",
                                   (receipt or []) + [(HISTORY_PROGRESS, encode(progress))])
        done = not rows or progress["cursor"] == rows[-1][0]
        ready()
        counts = {k: progress[k] for k in ("verified", "existing", "skipped")}
        ack = request(origin, "history-progress", token, dict(scope, job=job["job"], done=done, **counts))
        require(ack == {"job": job["job"], "done": done})
        return dict(counts, done=done)


def deliver_automatic(project, account, origin, token, version):
    """Bounded batch. Only sealed turns from the current consent period are candidates."""
    import conversation_hooks as hooks
    root = Path(project[1])
    sent = 0
    with sender.workspace(root / sender.STATE) as (pub, host):
        stamp = hooks.automatic_stamp(pub)
        require(stamp and not pub.control(sender.CHAT_GRANT))
        since = int(pub.control(sender.AUTO_WINDOW))
        prefix = "auto-pending/"+stamp+"/"
        with hooks.store(root) as db:
            candidates = db.execute("SELECT key FROM controls WHERE key GLOB ? ORDER BY rowid LIMIT 5",
                                    (prefix+"*",)).fetchall()
        for key, in candidates:
            seq = int(key[len(prefix):])

            def checked():
                identity, _ = auto_identity(pub, host, account, project, origin)
                require((pub.control(sender.AUTO_GRANT) or "").startswith(identity+"/"))
                require(not pub.control(sender.CHAT_GRANT) and hooks.automatic_stamp(pub) == stamp)
                return exchange(pub, host, account, project, origin, seq, automatic=stamp)

            grant, data, expected = checked()
            require(int(datetime.fromisoformat(data["asked"].replace("Z","+00:00")).timestamp()*1000) >= since)
            item = data["item"]
            receipt = pub.control("archive/v1/receipt/"+item)
            if receipt is None:
                require(auto_policy(project, origin, token, version) == since)
                result = request(origin, "auto-chat", token, dict(data, version=version), checked)
                require(checked()[0] == grant and result == {"item": item, "digest": expected})
                with pub.db:
                    pub.db.executemany("INSERT OR REPLACE INTO controls VALUES (?,?)", [
                        ("archive/v1/receipt/"+item, expected), ("archive/v2/receipt/"+item, expected),
                        ("archive/v1/last", item)])
                sent += 1
            else:
                require(receipt == expected)
            with hooks.store(root) as db, db:
                db.execute("DELETE FROM controls WHERE key=?", (key,))
    return sent


def github_fingerprint(root):
    """A grouping hint only. Read the exact checkout's local origin, without contacting GitHub."""
    if not (root / ".git").exists() or (root / ".git").is_symlink():
        return None
    env = {"PATH": os.defpath, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}

    def git(*args):
        return subprocess.run(["git", *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=5).stdout
    try:
        if git("rev-parse", "--show-toplevel") != os.fsencode(root) + b"\n":
            return None
        raw = git("config", "--local", "--no-includes", "--null", "--get-all", "remote.origin.url")
        if raw.count(b"\0") != 1 or not raw.endswith(b"\0"):
            return None
        url = raw[:-1].decode("ascii").lower()
    except (OSError, subprocess.SubprocessError, UnicodeError):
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


def connect_project(root, origin, *, join_timer=False, match_github=False):
    """Register metadata. Setup can also join this folder to an existing timer."""
    validate(origin)
    def lookup(db):
        require(db is not None)
        account = sender.sender_id(db)
        project = db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects WHERE root=?",
                             (str(root),)).fetchone()
        require(project is not None)
        with sender.workspace(root / sender.STATE, lock_timeout=3) as (pub, host):
            sender.ready(pub, host, project[2], project[3])
            require(not sender.sharing_stopped(pub, account, project))
        return account, project
    with sender.registry() as db:
        account, row = lookup(db)
        table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='relay'").fetchone()
        paired = table and db.execute("SELECT 1 FROM relay").fetchone()
    if not paired:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise SystemExit("First pairing needs this command in your own interactive terminal.")
        pair(origin, automatic=True)
    with sender.registry() as db:
        require(lookup(db) == (account, row))
        require(db.execute("SELECT pin FROM destination").fetchall() == [(encode(destination(origin, account)),)])
        key, = db.execute("SELECT fingerprint FROM relay WHERE id=1 AND confirmed=1 AND origin=?", (origin,)).fetchone()
        data = dict(project=row[0],workspace=row[3],discussion=row[5])
        registration = dict(data, start_hourly=1) if join_timer else dict(data)
        if match_github:
            registration["github_fingerprint"] = github_fingerprint(root)
        token = keyring(origin, account, key)
        result = request(origin, "connect-project", token, registration)
        require(type(result.get("enabled")) is int and result["enabled"] in (0,1) and
                result == dict(data, enabled=result["enabled"]))
        if join_timer:
            policy = policies(request(origin, "settings", token, {}), account).get(row[0])
            require(lookup(db) == (account, row))
            info = acknowledge(db, row, policy, origin, token)
            db.execute("CREATE TABLE IF NOT EXISTS timer_projects (workspace TEXT PRIMARY KEY, identity TEXT NOT NULL)")
            db.execute("INSERT OR REPLACE INTO timer_projects VALUES (?,?)",
                       (row[3], timer_identity(row, origin, account, key)))
    if match_github:
        print("GitHub matching hint registered. Grouping needs administrator review." if
              registration["github_fingerprint"] else "GitHub matching unavailable. Use manual grouping.")
    if join_timer:
        print("Dashboard registration verified. Joined the desktop sender. No timer started.",
              "Interval:", info["minutes"], "minutes. Sharing", "on." if info["enabled"] else "off.",
              "No notes or conversations sent.")
    else:
        print("Dashboard registration verified. Uploads", "already on." if result["enabled"] else "off.",
              "No notes or conversations sent. Refresh the dashboard.")


def follow_chat_settings(root, origin, alias, clients, *, allow_history=False, allow_admin_history=False):
    """Explicit per-folder Setup grant. Sync only this policy. No enrollment, send or timer."""
    validate(origin)
    require(not (allow_history and allow_admin_history))
    require(clients in ("claude", "codex", "claude,codex"))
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
            fresh = not grant.startswith(identity+"/")
            if fresh:
                grant = identity+"/"+secrets.token_hex(16)
            with pub.db:
                pub.db.executemany("INSERT OR REPLACE INTO controls VALUES (?,?)",
                                   [(sender.AUTO_GRANT, grant), (sender.AUTO_WINDOW, str(since) if since else "")])
                if allow_history or allow_admin_history or fresh:
                    permission = "admins/" + _sha(grant) if allow_admin_history else _sha(grant) if allow_history else ""
                    pub.db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)", (HISTORY_PERMISSION, permission))
            access = history_access(pub)
            print(json.dumps(dict(project=alias, clients=installed, consent=True,
                                  history_allowed=bool(access), admin_history_allowed=access == "admins",
                                  synchronized=bool(since), version=version)))
