"""Off, Summary or Chat, and the interval of a folder. Both are chosen on this computer.

The mode is read from the switches that the hooks and the sender obey: the pause, the registration
and the consent for chats. A change is one save over both stores of the folder, so a program that is
ended in between leaves the old mode or the new one. It needs only the lock of the folder. The sender
looks at the switches again before every step, so a change counts at once, also while it runs.
"""
from contextlib import closing, contextmanager, nullcontext, suppress
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time

import conversation_hooks as hooks
import daily_line
import github_sender as sender
import relay_sender as relay
from codex_note import ENROLLMENT
from labpilot.engine import encode

MODES = ("off", "summary", "chat")
SHORTEST, HOUR, LONGEST = 5, 60, 10080  # minutes between two sendings
QUEUES = ("auto-pending/", relay.ASIDE, relay.CONFLICT)


class Refused(ValueError):
    """A few words for the person. They hold no private data."""


class Switches:
    """The controls of a folder as one connection sees them, within a save or for reading only."""

    def __init__(self, db, table="controls"):
        self.db, self.table = db, table

    def control(self, key):
        row = self.db.execute(f"SELECT value FROM {self.table} WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    @property
    def project(self):
        return json.loads(self.control("scope"))[1]

    def set(self, values):
        self.db.executemany(f"INSERT OR REPLACE INTO {self.table} VALUES (?,?)", values.items())


class Status:
    """What the switches of a folder say now.

    pub gives the controls of the folder, db is the registry or a copy of it. history opens the
    conversation store for a caller that has it open already, or that must not take a lock.
    """

    def __init__(self, pub, db, project, history=None):
        self.linked = relay.linked(db, project)
        self.choice = sender.choice(pub) or {}
        allowed, minutes = json.loads(pub.control(sender.SEEN) or "[1,null]")
        self.minutes = self.choice.get("minutes") or minutes or HOUR
        self.unchecked = False  # the settings of an app cannot be read, or its hook is missing
        self.consented = self.covered(pub, db, project, history or (
            lambda: hooks.store(Path(project[1]), allow_unbound=True)))
        self.periods = relay.consent_stamps(pub) if self.consented else []

        self.mode, self.pending = "summary", ""
        if pub.control("paused") == "yes":
            self.mode = "off"
        elif project and sender.sharing_stopped(pub, sender.sender_id(db), project):
            self.mode, self.pending = "off", "recording"
        elif self.consented and pub.control(sender.AUTO_WINDOW):
            self.mode = "chat"
        elif self.consented and self.choice.get("mode") == "chat":
            # Without the choice this is a consent from version 23 that the website does not confirm.
            self.mode, self.pending = "chat", "website"

        self.untold = self.news(allowed)
        self.site = ""
        if self.linked and self.mode != "off" and not allowed:
            self.site = "paused"
        elif self.linked and self.choice.get("mode") == self.mode:
            self.site = self.choice["site"]
        elif self.untold:
            self.site = "unsent"

    def covered(self, pub, db, project, history):
        """Does a chat consent cover exactly this folder, its connection and its apps?"""
        grant = pub.control(sender.AUTO_GRANT)
        if not grant or not self.linked or project[5] != 1:
            return False
        with history() as chats:
            try:
                identity, _ = relay.consent_identity(pub, chats, sender.sender_id(db), project, self.linked[0])
            except sqlite3.Error:
                raise
            except sender.ERRORS:
                # An app can be writing its settings right now. That does not withdraw a consent.
                self.unchecked = True
                return True
        return grant.startswith(identity + "/")

    def news(self, allowed):
        """The mode that the website has to hear now, or None."""
        if not self.linked or not self.choice:
            return None
        if self.mode == "off" and self.consented:
            return None  # Off was chosen, and the question about the chats that wait is still open.
        if self.choice["mode"] != self.mode:
            return self.mode
        if self.choice["site"] == "unknown":
            return self.mode if relay.elapsed(self.choice["asked"], 3600) else None
        return self.mode if self.choice["site"] or (self.pending and allowed) else None

    def close(self, pub):
        """Hooks keep words while the window for chats is open. It closes with the consent, also when the apps
        or the pause were changed outside the window, or a change was cut off."""
        if not self.consented and pub.control(sender.AUTO_WINDOW):
            relay.set_window(pub, "")

    def texts(self, pub, chats):
        """Chats that wait with their period, chats set aside, and exchanges whose words nothing needs any more."""
        def marked(kind):
            return {int(key.rsplit("/", 1)[1]): stamp for stamp in self.periods for key, in
                    chats.execute("SELECT key FROM controls WHERE key GLOB ?", (f"{kind}{stamp}/*",))}
        waiting, aside = marked("auto-pending/"), marked(relay.ASIDE)
        needed = {*waiting, *aside}
        if self.periods:
            needed |= {seq for seq, in hooks.uncovered(chats)}  # they wait for their reply
        # A person sent these by hand, in the terminal. The next check needs them.
        needed |= {json.loads(pub.control(sender.CHAT_GRANT) or "[0]")[0],
                   json.loads(pub.control(sender.EXTRA_GRANT) or "[[0]]")[0][0]}
        old = {seq for seq, in chats.execute("SELECT seq FROM turns WHERE question>'' OR reply>''")} - needed
        return waiting, aside, old

    def shown(self):
        return dict(mode=self.mode, pending=self.pending, minutes=self.minutes, site=self.site)


def registered(db, root):
    return db and db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects WHERE root=?",
                             (str(root),)).fetchone()


@contextmanager
def look(root):
    """The status of a folder and its controls, with what the registry held after its last save."""
    with sender.registry_copy() as db, \
            sender.workspace(root / sender.STATE, lock_timeout=3, allow_unbound=True) as (pub, _):
        yield Status(pub, db, registered(db, root)), pub


def peek(root):
    """The same for the live view. It only reads, takes no lock, and gives up after 0.2 seconds."""
    root, end = Path(root), time.monotonic() + .2

    def reading(path):
        return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=max(0, end - time.monotonic())))
    try:
        registry = sender.registry_path()
        with reading(root / sender.STATE / "publisher.sqlite") as notes, \
                reading(registry) if registry else nullcontext() as db:
            return Status(Switches(notes), db, registered(db, root), lambda: reading(root / hooks.DB)).shown()
    except sender.ERRORS:
        return None


# The choice and the website

def remember(pub, mode, minutes=None):
    """Keep the choice next to the switches. The website hears a new one with the next request."""
    old = sender.choice(pub) or {}
    # None: a folder from version 23 whose interval on the website was not read yet.
    minutes = minutes or old.get("minutes") or json.loads(pub.control(sender.SEEN) or "[1,null]")[1]
    if (old.get("mode"), old.get("minutes")) != (mode, minutes):
        pub.set({sender.CHOICE: encode(dict(mode=mode, minutes=minutes, site="unsent", asked=0))})
    if mode != "chat":
        # The website can never raise a folder above its choice.
        pub.set({key: "" for key in (sender.AUTO_GRANT, sender.AUTO_WINDOW, sender.EXTRA_GRANT, sender.CHAT_GRANT)})


def tell(db, project, origin, token, mode):
    """Send this mode and the interval, and keep the answer. None: the bar was moved, or an older website."""
    name, folder, _, workspace, _, _ = project
    folder = Path(folder) / sender.STATE
    version, = db.execute("SELECT version FROM relay_schedule WHERE workspace=?", (workspace,)).fetchone()
    with sender.workspace(folder, lock_timeout=3, allow_unbound=True) as (pub, _):
        before = sender.choice(pub)
        if Status(pub, db, project).untold != mode:
            return None
    chosen = dict(before, mode=mode)

    def settings():
        policy = relay.policies(relay.request(origin, "settings", token, {}), sender.sender_id(db)).get(name)
        if not policy or policy["workspace"] != workspace:
            raise relay.ChoiceRefused(409)  # it concerns this folder only
        chosen["minutes"] = chosen["minutes"] or max(SHORTEST, policy["minutes"])
        return policy["version"]

    def ask(version):
        return relay.request(origin, "folder-choice", token, dict(
            project=name, workspace=workspace, version=version, mode=mode, minutes=chosen["minutes"]))
    try:
        if chosen["minutes"] is None:
            version = settings()
        try:
            answer = ask(version)
        except relay.ChoiceRefused as refusal:
            if refusal.status != 409:
                raise
            answer = ask(settings())  # Something was changed on the website. Its folder may be in the trash.
        relay.require(set(answer) == {"version", "enabled", "mode", "minutes"} and answer["enabled"] in (0, 1) and
                      type(answer["version"]) is int and version <= answer["version"] < 2**53 and
                      answer["minutes"] == chosen["minutes"] and answer["mode"] in (mode, "summary"))
        site = "" if answer["mode"] == mode else "lowered"
    except relay.ChoiceRefused as refusal:
        if refusal.status != 404:
            raise
        answer, site = None, "unknown"
    with sender.workspace(folder, lock_timeout=3, allow_unbound=True) as (pub, _), pub.db:
        if sender.choice(pub) == before:  # otherwise the bar was moved meanwhile, and the website hears that next
            Switches(pub.db).set({sender.CHOICE: encode(dict(chosen, site=site, asked=int(time.time())))})
        if answer:
            Switches(pub.db).set({sender.SEEN: encode([answer["enabled"], answer["minutes"]])})
    if answer:
        db.execute("UPDATE relay_schedule SET version=? WHERE workspace=?", (answer["version"], workspace))
    return answer


def announce(root):
    """Tell the website right after a change. Without an answer the next check does it."""
    with suppress(*sender.ERRORS), sender.registry(wait=sender.WAIT) as db:
        project = registered(db, root)
        with sender.workspace(root / sender.STATE, lock_timeout=3, allow_unbound=True) as (pub, _):
            now = Status(pub, db, project)
        if now.untold:
            account, (origin, fingerprint) = sender.sender_id(db), now.linked
            token = relay.keyring(origin, account, fingerprint)
            answer = tell(db, project, origin, token, now.untold)
            if answer and answer["enabled"] and answer["mode"] == "chat":
                relay.sync_automatic(project, account, origin, token, answer["version"], True)


# What a person can do

@contextmanager
def together(root):
    """One save over the chats and the notes of a folder. It happens completely or not at all."""
    os.umask(0o077)
    with hooks.store(root, create=True, allow_unbound=True) as chats:
        chats.execute("ATTACH DATABASE ? AS notes", (str(root / sender.STATE / "publisher.sqlite"),))
        with chats:
            chats.execute("BEGIN IMMEDIATE")
            yield chats, Switches(chats, "notes.controls")


def change(root, db, project, mode, *, delete=False):
    """Make the mode real. If chats wait, return their number and change nothing, except that Off ends the recording."""
    with sender.workspace(root / sender.STATE, lock_timeout=3, allow_unbound=mode == "off") as (pub, _):
        relay.require(mode == "off" or pub.control(ENROLLMENT) == "enabled")
        with together(root) as (chats, notes):
            if mode != "off" and root in HALTED:
                return 0
            now = Status(notes, db, project, lambda: nullcontext(chats))
            waiting, aside, _ = now.texts(notes, chats)
            if mode != "chat":
                if (waiting or aside) and not delete:
                    if mode == "off":
                        notes.set({"paused": "yes"})
                        remember(notes, "chat")  # until the chats are sent or deleted
                    return len(waiting) + len(aside)
                hooks.forget(chats, [(seq,) for seq in (*waiting, *aside)] + hooks.uncovered(chats))
                chats.executemany("DELETE FROM controls WHERE key GLOB ?",
                                  [(f"{kind}{stamp}/*",) for kind in QUEUES for stamp in now.periods])
                notes.set({sender.CHAT_EPOCH: secrets.token_hex(16)})
            if mode == "off" or now.mode == "off":
                hooks.close_questions(chats)
            if mode == "off":
                notes.set({"pause-epoch": secrets.token_hex(16)})
            elif now.mode == "off":
                daily_line.left_off(chats)
            notes.set({"paused": "yes" if mode == "off" else "no"})
            if project:
                account = sender.sender_id(db)
                sender.sharing_stopped(notes, account, project)  # refuses a registration of another folder
                notes.set({sender.REGISTRATION: sender.registration(account, project[0], project[5], mode == "off")})
            if mode == "chat":
                if not now.linked or project[5] != 1:
                    raise Refused("Connect this folder first")
                try:
                    identity, _ = relay.consent_identity(notes, chats, account, project, now.linked[0])
                except sender.ERRORS:
                    raise Refused("A hook is missing. Check the recording apps.") from None
                if not (notes.control(sender.AUTO_GRANT) or "").startswith(identity + "/"):
                    hooks.forget(chats, hooks.uncovered(chats))  # also after a change of the apps
                    notes.set({sender.AUTO_GRANT: identity + "/" + secrets.token_hex(16), sender.AUTO_WINDOW: ""})
            remember(notes, mode)
        hooks.sweep(root)
    return 0


def choose(root, mode, waiting=None):
    """Move the bar. Returns a few words, or the question what happens to the chats that wait."""
    if mode not in MODES or waiting not in (None, "send", "delete"):
        raise Refused("Choose Off, Summary or Chat")
    if waiting == "send":
        if mode == "off":  # Recording ends before the last chats are sent.
            with sender.workspace(root / sender.STATE, lock_timeout=3, allow_unbound=True) as (pub, _):
                pub.set_control("paused", "yes")
        with suppress(*sender.ERRORS):
            relay.send_once(only=root, allow_paused=LastChats(root))
    with sender.registry_copy() as db:
        project = registered(db, root)
        left = change(root, db, project, mode, delete=waiting == "delete")
        if left and waiting is None:
            return {"ask": {"waiting": left}}
    if not left:
        announce(root)
    with look(root) as (now, _):
        if left:
            raise Refused("Could not send. The folder stays " + ("off." if now.mode == "off" else "on Chat."))
        if now.mode == "off":
            return "The folder is off"
        if now.site == "paused":
            return "Paused on the website"
        if now.mode == "summary":
            return "Summary is on" if now.linked else "Notes stay on this computer"
        return ("Chats are stopped on the website" if now.site == "lowered" else
                "Chat waits for the website" if now.pending else "Chat is on")


HALTED = set()  # folders switched off while the window still worked on an earlier click, which must not undo it


class LastChats:
    """May the chats that wait still be sent although the recording ended? True until a person clicks Off meanwhile."""

    def __init__(self, root):
        self.root = root

    def __bool__(self):
        return self.root not in HALTED


def halt(root):
    """Off, while the window still works on another click. Recording and sending end now.

    So does all else that needs no answer, because the window can be closed before it chooses Off again. That
    asks about the chats that wait and tells the website, which hears it from the next check otherwise.
    """
    HALTED.add(root)
    with sender.workspace(root / sender.STATE, lock_timeout=3, allow_unbound=True) as (pub, _):
        pub.set_control("paused", "yes")
    with suppress(*sender.ERRORS), sender.registry_copy() as db:
        change(root, db, registered(db, root), "off")


def set_interval(root, minutes):
    if type(minutes) is not int or not SHORTEST <= minutes <= LONGEST:
        raise Refused("Choose 5 minutes to 7 days")
    with look(root) as (now, pub), pub.db:
        remember(Switches(pub.db), now.choice.get("mode") or now.mode, minutes)
    announce(root)
    return f"Every {minutes} minutes"


def send_now(root):
    """One pass for this folder, whatever its interval says."""
    with sender.registry_copy() as db:
        project = registered(db, root)
        if not relay.linked(db, project):
            raise Refused("Connect this folder first")
    try:
        done = relay.send_once(only=root)[project[0]]
    except sender.SenderBusy:
        raise Refused("The sender is busy. Try again.") from None
    except sender.ERRORS:
        raise Refused("Could not send. The next check tries again.") from None
    if done.get("sharing_stopped"):
        raise Refused("The folder is off")
    if done.get("enabled") is False:
        raise Refused("Paused on the website")
    if done.get("automatic") == "unavailable" or any(
            done.get(key) for key in ("unavailable", "unconfirmed", "blocked", "pending")):
        raise Refused("Not everything was sent. The next check tries again.")
    sent = [f"{number} {name}{'' if number == 1 else 's'}" for number, name in
            ((done.get("verified", 0), "note"), (done.get("auto_verified", 0), "chat")) if number]
    if not sent:
        with look(root) as (_, pub):
            if pub.control(relay.REFUSED + "antigravity"):
                return "Chats of Antigravity wait for the website"
    return "Sent " + " and ".join(sent) if sent else "Nothing to send"


def clear_text(root, count):
    """Delete words that nothing needs any more, but only as many as the person was shown."""
    with look(root) as (now, pub), hooks.store(root, allow_unbound=True) as chats:
        _, _, old = now.texts(pub, chats)
        if type(count) is not int or count != len(old):
            raise Refused("The number changed. Look again.")
        with chats:
            hooks.forget(chats, [(seq,) for seq in old])
        hooks.sweep(root)
    return f"Deleted {count} old text{'' if count == 1 else 's'}"
