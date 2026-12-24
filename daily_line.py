"""One plain progress sentence per chat and day, written by the agent at the end of a reply.

The message hook asks for it, the reply hook reads the marked line, and the five-minute check
saves it as a note. No model call and no command. State lies in the controls of the
conversation store under daily/<day>/<chat>. A fault here only means that no sentence is asked
or read. The hooks of the apps must never notice it.
"""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import sqlite3
from zoneinfo import ZoneInfo

import codex_note
from labpilot import notes
from single_user import check_folder, file_identity, FOLDER_BINDING, record_draft, workspace

PREFIX, LEFT_OFF = "daily/", "daily-left-off"
QUESTION = "Daily progress"
FIRST, AGAIN, TRIES, KEPT = 3, timedelta(hours=2), 4, 14  # message, pause, requests, days
# Facts instead of commands: an app can show text that reads like an injected order.
ASK = ("This project keeps a daily progress log. This chat has no current entry for today. An entry is one line "
       "at the very end of a reply, written as \"Progress today: \" and one plain English sentence of at most 300 "
       "characters on what was done today and what came out. It holds no names, file paths, links, code or private "
       "details. It is separate from the milestone notes and needs no command.")
MARK = re.compile(r"[\s>*_`#-]*progress today[*_`\s]*[:：][*_`\s]*(?P<line>\S.*)", re.I)
# A figure name or a path never leaves the computer. "+/- 0.1", 12/23/2026, runs/day and units such as W/m/K are neither.
LOCAL = re.compile(r"(?i)\w\.(?:png|jpe?g|svg|gif|mp4|pdf|tiff?|eps|webp|bmp|fig|emf)(?![a-z0-9])|(?<![\w.])(?:~|\.{1,2})?/[\w.]"
                   r"|[\w.-]{4,}/[\w.-]+/|[\w.-]+/[\w.-]{4,}/|[\w.-]+/[\w.-]+/(?=[\d._-]*[a-z])[\w.-]{4,}"
                   r"|(?<![\w.])(?:src|lib|bin|tmp|usr|var|etc|opt|mnt|doc)/[\w.-]"
                   r"|(?<![\w.])(?:data|docs|runs?|results?|figs?|figures?|plots?|scripts?|notebooks?|outputs?|logs?|configs?|"
                   r"checkpoints?|models?|tests?|cases?|images?|img|build|dist)/(?=[\w.-]*[\d_])[\w.-]"
                   r"|\w/[\w-]+\.[a-z]{1,5}(?![a-z])|\\[\w.-]+\\")
# Methods or materials in a row, such as RANS/LES/DNS or H2O/NaCl/KCl, only look like a path.
NAMES = re.compile(r"(?<![\w./~-])[A-Z][a-z0-9-]*[A-Z0-9][\w-]*(?:/[A-Z][a-z0-9-]*[A-Z0-9][\w-]*)+(?![\w/]|\.\w)")
# An answer without a sentence, or the form of the request itself, for example quoted in a code block.
NOTHING = re.compile(r"(?i)\W*(?:none(?: yet)?|n/?a|nothing(?: yet)?|sentence|one plain english sentence\b.*)?\W*")
WRITTEN = re.compile(r"Written (\S+Z), UTC[+-]\d{4}\. (claude|codex|antigravity), chat ([0-9a-f]{8})\.")


def zone():
    return ZoneInfo("America/Indiana/Indianapolis")  # the day of all notes, whatever the computer's zone


def day_of(now):
    return now.astimezone(zone()).date().isoformat()


def states(db, chat="????????????????????*"):
    """(day, chat, state) of every stored day, oldest first."""
    rows = db.execute("SELECT key,CAST(value AS BLOB) FROM controls WHERE key GLOB ? ORDER BY key",
                      (PREFIX + "????-??-??/" + chat,)).fetchall()
    found = []
    for key, value in rows:
        try:
            found.append((*key.split("/")[1:], dict(json.loads(value))))
        except (ValueError, TypeError):
            if not chat.endswith("*"):
                raise       # This chat is not asked: the mark of a private message may be lost with the row.
    return found


def load(db, day, chat):
    return next((state for found, _, state in states(db, chat) if found == day), {})


def keep(db, day, chat, state):
    db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)",
               (f"{PREFIX}{day}/{chat}", json.dumps(state, sort_keys=True)))


def off(pub):
    """A paused folder, and one that shares nothing although it still records, is Off."""
    from github_sender import REGISTRATION
    return pub.control("paused") == "yes" or json.loads(pub.control(REGISTRATION) or "[]")[3:] == ["stopped"]


def hook(db, pub, client, chat, event, now=None, private=False):
    """Both hooks, inside their own transaction. Returns the request for the agent, or None.

    private is for Antigravity, where only the reply tells that a message was.
    """
    try:
        now = now or datetime.now(timezone.utc)
        if event.get("hook_event_name") == "UserPromptSubmit":
            return ask(db, client, chat, event, now, off(pub))
        if private:
            silence(db, chat, day_of(now))
        elif not off(pub):
            read(db, chat, event.get("last_assistant_message"), now)
    except Exception:
        pass
    return None


def silence(db, chat, today):
    """The agent knows a private text and no filter can tell what a sentence repeats. None is asked or read today."""
    chats = chat + "*"  # one chat, but a damaged row of it must not keep the mark away
    for day, _, state in states(db, chats):
        if state.pop("open", None):
            keep(db, day, chat, state)
    keep(db, today, chat, dict(load(db, today, chats), private=1))


def left_off(db, now=None):
    """The folder leaves Off, or an app is added to it. Nobody recorded what its chats did before, and a sentence on
    the day would tell it. None is asked or read before tomorrow."""
    for day, chat, state in states(db):
        if state.pop("open", None):
            keep(db, day, chat, state)
    db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)", (LEFT_OFF, day_of(now or datetime.now(timezone.utc))))


def ask(db, client, chat, event, now, silent=False):
    """Called after the message was recorded. silent: the folder shares nothing, but a private message counts later."""
    import conversation_hooks as hooks
    body = hooks.human_text(client, event.get("prompt"))
    if body is None:
        return None  # no person wrote it
    today = day_of(now)
    if not hooks.allowed(hooks.clean(body)):
        return silence(db, chat, today)
    left = db.execute("SELECT value FROM controls WHERE key=?", (LEFT_OFF,)).fetchone()
    if silent or left == (today,):
        return None
    if not left:  # from version 23: its rows do not tell every private message, nor whether it was Off today
        return left_off(db, now)
    for day, _, state in states(db, chat):
        # A request of an earlier day ends once its reply has come.
        if day < today and state.get("open") and db.execute(
                "SELECT 1 FROM turns WHERE chat=? AND answered>?", (chat, state["open"])).fetchone():
            del state["open"]
            keep(db, day, chat, state)
    state = load(db, today, chat)
    row = db.execute("SELECT question FROM turns WHERE chat=? ORDER BY seq DESC LIMIT 1", (chat,)).fetchone()
    # One request for one message, also when the hook runs twice.
    same = hashlib.sha256(json.dumps([event.get("prompt_id"), event.get("turn_id"), body]).encode()).hexdigest()[:16]
    start = datetime.fromisoformat(today).replace(tzinfo=zone()).astimezone(timezone.utc).isoformat()
    # Version 23 kept no mark. A private message has no question, the text of a program an empty time of reply.
    earlier = db.execute("SELECT 1 FROM turns WHERE chat=? AND asked>=? AND question IS NULL AND answered IS NOT ''",
                         (chat, start)).fetchone()
    # The answer to a private message of yesterday came after midnight, or is still to come: today is private too.
    yesterday = (datetime.fromisoformat(today) - timedelta(days=1)).date().isoformat()
    if load(db, yesterday, chat).get("private") and db.execute(
            "SELECT 1 FROM turns AS p WHERE chat=? AND question IS NULL AND asked<? AND NOT EXISTS "
            "(SELECT 1 FROM turns WHERE chat=p.chat AND answered>p.asked AND answered<?)", (chat, start, start)).fetchone():
        return silence(db, chat, today)
    if state.get("private") or earlier or not row or row[0] is None or (
            state.get("open") and state.get("event") == same
            and not db.execute("SELECT 1 FROM turns WHERE chat=? AND answered>?", (chat, state["open"])).fetchone()):
        return None
    if state.get("line"):
        if now - datetime.fromisoformat(state["at"]) < AGAIN or not db.execute(
                "SELECT 1 FROM turns WHERE chat=? AND answered>? AND question IS NOT NULL",
                (chat, state["at"])).fetchone():
            return None
    else:
        count, = db.execute("SELECT count(*) FROM turns WHERE chat=? AND asked>=? AND question IS NOT NULL",
                            (chat, start)).fetchone()
        if count < FIRST:
            return None
    if state.get("tries", 0) >= TRIES:
        return None
    keep(db, today, chat, dict(state, open=now.isoformat(), tries=state.get("tries", 0) + 1, event=same))
    return ASK


def tidy(line):
    line = re.sub(r"[`*_]{1,3}(\S.*?)(?<!\s)[`*_]{1,3}(?!\w)", r"\1", line.strip(" \t*_`"))
    line = line.replace("`", "").replace("->", "to").replace("=>", "to")
    line = re.sub(r"<=?\s*(?=[\d.])", " below ", line)
    line = re.sub(r">=?\s*(?=[\d.])", " above ", line)
    line = " ".join(line.replace("<", " ").replace(">", " ").split())
    return line if len(line) <= 320 else line[:319].rsplit(" ", 1)[0] + "…"


def local(line, rule=LOCAL):
    return bool(rule.search(NAMES.sub(" ", line)))


def usable(line):
    """The chat filter, the rules of a note field, and nothing that names a local file."""
    import conversation_hooks as hooks
    return bool(hooks.allowed(line) and line.isprintable() and line == line.strip() and not notes.CREDENTIAL.search(line)
                and not notes.UNSAFE.search(line) and not local(line) and not re.search(r"(?i)://|www\.", line))


def read(db, chat, reply, now):
    """Read the marked line, only while a request is open. It belongs to the day of the request."""
    if not isinstance(reply, str):
        return
    waiting = [(day, state) for day, _, state in states(db, chat)
               if state.get("open") and day >= day_of(now - timedelta(days=1))]
    lines = [m["line"] for m in (MARK.fullmatch(text[:2000]) for text in reply.strip().splitlines()[-4:]) if m]
    if not waiting or not lines:
        return
    day, state = waiting[-1]
    line = tidy(lines[-1])
    if usable(line) and not NOTHING.fullmatch(line):
        del state["open"]
        keep(db, day, chat, dict(state, line=line, at=now.isoformat(), tries=0, unsent=1))


def second_reply(root, client, event):
    """Another tool made the agent go on. The line may come in this later reply.

    The reply hook of the app records nothing then, so the folder is checked here as it is there.
    """
    try:
        if "progress today" not in str(event.get("last_assistant_message")).lower():
            return  # nothing to read, so no lock is taken
        import conversation_hooks as hooks
        state = hooks.project(root)
        chat = codex_note.session_label(state, client, event.get("session_id"))
        with workspace(state, lock_timeout=3) as (pub, host):
            if pub.control(codex_note.ENROLLMENT) != "enabled" or pub.control("paused") not in (None, "no"):
                return
            with hooks.store(root) as db, db:
                if not hooks.installed(root, client, hooks.configured(db, client)):
                    return
                check_folder(pub)
                if (hooks.configured(db, FOLDER_BINDING) == hooks.fingerprint(file_identity(root / hooks.DB))
                        and not hooks.leave_out(db, chat, hooks.separate_worktree(root, Path(event["cwd"])), False)):
                    hook(db, pub, client, chat, event)
    except Exception:
        pass


def finish(pub, host, day, entry, chat, saving, stamp):
    """Complete a save of this note that was cut off at any step, so that it stays one note."""
    from github_sender import finish_save
    slot = day + "/" + entry
    finish_save(pub, host)  # written to the queue, not yet accepted
    try:
        draft = notes.read_draft(pub.root, day, entry)
    except FileNotFoundError:
        return
    accepted = "SELECT rev,fingerprint FROM queue WHERE slot=? AND accepted=1 ORDER BY rev DESC LIMIT 1"
    last = pub.db.execute(accepted, (slot,)).fetchone()
    mark = hashlib.sha256(draft.encode()).hexdigest()
    if (not last or last[1] != mark) and notes.parse_draft(draft)["finding"] == saving:
        record_draft(pub, host, day, entry, stamp)  # the draft was written, the queue not yet
        last = pub.db.execute(accepted, (slot,)).fetchone()
    if last and last[1] == mark:
        with pub.db:  # accepted, the reference or the chat label not yet
            pub.db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)", ("codex/" + slot, str(last[0])))
            pub.db.execute("INSERT OR IGNORE INTO controls VALUES (?,?)",
                           ("capture-chat/" + slot, json.dumps([chat, last[0]])))


def save_note(root, origin, day, chat):
    """One note per chat and day. A newer sentence revises it."""
    import conversation_hooks as hooks
    with workspace(hooks.project(root), lock_timeout=3) as (pub, host), hooks.store(root) as db:
        state = load(db, day, chat)
        if off(pub) or not state.get("unsent"):
            return 0
        app = chat.split("-")[0]
        if "id" not in state:  # kept, so that connecting the folder later does not start a second note
            if origin:
                from relay_sender import thread_id
                state["id"] = thread_id(origin, chat)[:8]
            else:
                state["id"] = hashlib.sha256(chat.encode()).hexdigest()[:8]
        title = f"{QUESTION} {app} {state['id']}"
        entry = "CX-" + hashlib.sha256(json.dumps([title, QUESTION]).encode()).hexdigest()[:20]
        slot = day + "/" + entry
        at = datetime.fromisoformat(state["at"])
        local = at.astimezone(zone())
        if local.date().isoformat() != day:  # the reply came after midnight
            local = datetime.fromisoformat(day).replace(hour=23, minute=59, tzinfo=zone())
        stamp = local.isoformat(timespec="seconds")
        if pub.control(slot):
            return 0  # held for review
        finish(pub, host, day, entry, chat, state.get("saving"), stamp)
        state["saving"] = state["line"]
        with db:
            keep(db, day, chat, state)
        evidence = f"Written {at.astimezone(timezone.utc):%Y-%m-%dT%H:%M:%SZ}, UTC{at.astimezone():%z}. {app}, chat {state['id']}."
        fields = dict(title=title, question=QUESTION, idea="None", method="None", evidence=evidence,
                      limits="None", finding=state["line"], next="None")
        rev = pub.control("codex/" + slot)
        codex_note.capture(pub, host, "result", f"{slot}/r{rev}" if rev else None,
                           io.BytesIO(json.dumps(fields).encode()), stamp, chat=chat)
        del state["unsent"], state["saving"]
        with db:
            keep(db, day, chat, state)
    return 1


def save(root, origin=None, now=None):
    """Save the new sentences of one folder. origin is its workspace ID, if it is registered."""
    import conversation_hooks as hooks
    path = root / hooks.DB
    if not path.is_file():
        return 0
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        rows = states(db)  # a look without any lock, because most checks find nothing
        limit = day_of((now or datetime.now(timezone.utc)) - timedelta(days=KEPT))
        old = db.execute("SELECT key FROM controls WHERE key GLOB ? AND key<?",
                         (PREFIX + "????-??-??/*", PREFIX + limit)).fetchall()
    if old:
        with workspace(hooks.project(root), lock_timeout=3), hooks.store(root) as db, db:
            db.executemany("DELETE FROM controls WHERE key=?", old)
    saved = 0
    for day, chat, state in rows:
        if state.get("unsent") and day >= limit:
            try:  # the lock is taken for one note at a time, because a hook waits only 3 seconds
                saved += save_note(root, origin, day, chat)
            except Exception:
                pass  # the next check tries again
    return saved


def save_all():
    """Called by the five-minute check before it sends, for every selected folder."""
    saved = 0
    try:
        import gui_actions
        registered, protected, _ = gui_actions.registry_rows()
        for folder in (set(gui_actions.local_rows()) | set(registered)) - protected:
            try:
                saved += save(Path(folder), registered[folder][3] if folder in registered else None)
            except Exception:
                pass
    except Exception:
        pass
    return saved


def read_note(fields):
    """The app, chat and time of a note that holds a daily sentence, else None."""
    match = fields.get("question") == QUESTION and WRITTEN.fullmatch(fields.get("evidence", ""))
    if not match:
        return None
    at = datetime.fromisoformat(match[1].replace("Z", "+00:00")).timestamp()
    return dict(app=match[2], chat=match[3], at=at)
