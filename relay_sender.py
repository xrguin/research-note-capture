"""Explicit opt-in HTTPS relay for the existing shared sender. No GitHub login."""
import getpass
import hashlib
import http.client
import json
from pathlib import Path
import re
import secrets
import ssl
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
        require(action in ("check", "enroll", "upload", "settings", "ack"))
        require(re.fullmatch("[0-9a-f]{48}" if action == "enroll" else "[0-9a-f]{64}", secret))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_default_certs()
        connection = http.client.HTTPSConnection(host, timeout=60, context=context)
        connection.debuglevel = 0
        body = encode(data).encode("utf-8")
        require(len(body) <= 98304)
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


def pair(origin):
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

    def deliver(self, path, data, guard, before_create):
        require(PATH.fullmatch(path) and path.split("/")[2] == self.account)
        require(isinstance(data, bytes) and 0 < len(data) <= 65536)
        guard()
        token = keyring(self.origin, self.account, self.fingerprint)
        expected = blob_id(data)
        result = request(self.origin, "upload", token, {"path": path, "content": data.decode("utf-8"),
                         "version": self.version},
                         before_create)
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


def send_once(*, settings_only=False, scope=None):
    """One outbound check. A local launcher controls whether and when this runs."""
    results = {}
    with sender.registry() as db:
        require(db is not None)
        account = sender.sender_id(db)
        if scope is not None:
            projects = [scoped_project(db, scope)]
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
        db.execute("CREATE TABLE IF NOT EXISTS relay_schedule (workspace TEXT PRIMARY KEY, "
                   "version INTEGER NOT NULL, last_pass INTEGER NOT NULL)")
        for project in active:
            name, _, _, workspace, _, consent = project
            policy = routes.get(name)
            if not policy or policy["workspace"] != workspace:
                results[name] = {"unavailable": True}
                continue
            version = policy["version"]
            old_version, last = db.execute("SELECT version,last_pass FROM relay_schedule WHERE workspace=?",
                                           (workspace,)).fetchone() or (0, 0)
            require(version >= old_version and consent in (0, 1))
            discussion = bool(consent and policy["detail"])
            ack = dict(project=name, workspace=workspace, version=version, effective=int(discussion))
            require(request(origin, "ack", token, ack) == {"version": version})
            db.execute("INSERT OR REPLACE INTO relay_schedule VALUES (?,?,?)", (workspace, version, last))
            due = time.time() >= last + 60 * policy["minutes"]
            info = dict(enabled=bool(policy["enabled"]), minutes=policy["minutes"],
                        discussion=discussion, version=version, due=due)
            results[name] = info
            if settings_only or not info["enabled"] or not due:
                continue
            try:
                inbox = Relay(origin, account, fingerprint, version)
                stats = sender.process(account, project, inbox, standard_only=not discussion)
                stats.pop("discussion")
                info.update(stats)
                if not (stats["blocked"] or stats.get("unconfirmed")):
                    db.execute("UPDATE relay_schedule SET last_pass=? WHERE workspace=?",
                               (int(time.time()), workspace))
            except sender.ERRORS:
                info["unavailable"] = True
    return results
