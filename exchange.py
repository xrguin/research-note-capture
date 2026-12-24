"""The status of the day, exchanged between the computers that work on the same GitHub repository.

With the five-minute check, and once a minute while the window is open, this computer sends its own status of a
folder and keeps what the website returns about the other computers. A status is built from named fields only: the
name of the computer, the app, times of work, the goal and the notes of the day. Nothing is copied from a record.
Every text is screened first, because one text that the website refuses makes it refuse the whole status.

The copies are data of other computers. They lie in the cache folder of the app, one file per folder, and are
checked again each time they are read. Reading them (others, days) uses no network.
"""
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import functools
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata

import codex_note
import conversation_hooks as hooks
import daily_line
import figures
import github_sender as sender
import gui_actions as gui
import live_feed
import relay_sender as relay
from labpilot import notes

BUDGET = 10             # seconds that the requests of one run may take together
REQUEST_SECONDS = 5
MINUTE = 60
OLDER_SECONDS = 86400   # an older website is asked again after a day
KEEP_SECONDS = 30 * 86400       # as long as the Research page shows a day
IDLE_SECONDS = 900      # a status older than this counts as idle
SKEW_SECONDS = 120      # a clock that differs less from the website's is left alone
MAX_ANSWER = 4 * 1024 * 1024
LAST_TIME = 4102444800  # 2100, far beyond any real time
APPS = ("claude", "codex", "antigravity")
MOST_CHATS = 20         # of one computer and day. The website takes no more.

# The rules of the website for the texts of a status (validateField), so that nothing is sent that it refuses.
WEBSITE = re.compile(
    r"(?:password|access[_ -]?token|api[_ -]?key|authorization)\s*[:=]|bearer\s+\S+|-----BEGIN|"
    r"(?:gh[pousr]_|github_pat_|sk-)[A-Za-z0-9_-]{8,}|PRIVATE[_-]MARKER|FAKE[_-]SECRET|SECRET[_-]MARKER|"
    r"@[\w.-]+\.[a-z]{2,}|/home/|/Users/|[a-z]:\\|(?:assistant|system|user)\s*:|~~~|[<>`]|!\[|\]\(|"
    r"@(?:here|channel|everyone)(?![A-Za-z0-9_])|://|www\.", re.I)
JOINERS = "\u200c\u200d\u2060\ufeff\u180e"
# What never travels although the website would take it: a path, the name of a file or a host, an option of a command.
LOCAL = re.compile(
    daily_line.LOCAL.pattern + r"|\\\\\w|(?<!\S)-(?:-[a-z]|[a-z]\w+(?!\S))|(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?!\.?\d)|\w@[a-z][\w-]|"
    r"(?<![\w.])(?:[a-z][\w-]*\.){2,}[a-z]{2,}(?!\w)|[\w-]\.(?:com|org|net|edu|gov|io|ai|dev|local|lan|internal)(?!\w)|"
    r"[\w-]{2}\.[cfhmr](?!\w)|[\w-]\.(?:py|ipynb|f90|cc|cpp|hpp|cu|jl|sh|zsh|bat|ps1|m?js|ts|json|toml|ya?ml|ini|cfg|txt|"
    r"[ct]sv|dat|log|np[yz]|mat|h5|hdf5|nc|vt[kup]|pkl|pth?|ckpt|onnx|sqlite|db|tex|bib|md|docx?|xlsx?|pptx?|zip|tar|t?gz|"
    r"tiff?|eps|webp|bmp|heic|mov|avi|webm|stl|step|msh|inp|odb|f(?:77|95|03|08|or)|cxx|hxx|java|xml|html?|conf|slurm|pbs|"
    r"out|err|vsdx|mkv|parquet|safetensors|mph|cae|cas|cgns|foam|igs|iges|stp|dxf|dwg|sld(?:prt|asm|drw)|3mf|obj|ods|7z|bz2|xz)(?!\w)")

RUNNING = threading.Lock()
READ = {}               # copy file -> (its signature, what it holds), for a window that asks every two seconds


class Older(Exception):
    """The website does not know the request."""


class Refused(Exception):
    """This computer may not ask any more."""


class Unreachable(Exception):
    """No answer. The other folders are not tried."""


# ---------------------------------------------------------------- text

def refused(text):
    return (any(unicodedata.category(c)[0] == "C" for c in text) or bool(WEBSITE.search(text))
            or bool(notes.CREDENTIAL.search(text) or notes.UNSAFE.search(text) or hooks.CHAT_RULE.search(text)))


def spaced(text, joiner):
    return "".join(joiner if c in JOINERS else " " if c in "\t\n\r\v\f" or unicodedata.category(c)[0] == "Z" else c
                   for c in text).strip(" ")


def screen(text, limit=320):
    """The text as it may be sent, or None if it must stay here."""
    if not isinstance(text, str):
        return None
    shown = spaced(text, " ")
    # Also without the joiners, which could hide a key from the rules.
    if refused(shown) or refused(spaced(text, "")):
        return None
    shown = shown[:limit].rstrip(" ")
    return None if refused(shown) else shown


def named(text):
    """The text of a goal or a note as other computers may see it, "" if it names something local, None if it must stay."""
    text = screen(text)
    return "" if text and daily_line.local(text, LOCAL) else text


def plain(text, limit=320):
    """A received text as it may be shown: one line without control characters, cut to its limit."""
    if not isinstance(text, str):
        return ""
    return " ".join("".join(" " if unicodedata.category(c)[0] in "CZ" else c for c in text[:limit * 2]).split())[:limit]


# ---------------------------------------------------------------- files in the cache folder

def cache():
    from dashboard import cache_folder      # dashboard imports this module too
    return cache_folder()


def copies():
    return cache() / "exchange"


def file_of(root):
    return copies() / (hashlib.sha256(os.fsencode(os.path.normcase(str(root)))).hexdigest()[:24] + ".json")


def read_json(path):
    """The object in an ordinary file, or {} if there is none or it is damaged."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 4 * MAX_ANSWER:
            return {}
        data = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def write_json(path, data):
    """An interrupted write leaves the old or the new file."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(json.dumps(data, separators=(",", ":")).encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def drop(root):
    """The copies of one folder, for example after it was switched off or removed."""
    try:
        file_of(root).unlink(missing_ok=True)
    except OSError:
        pass


# ---------------------------------------------------------------- the name of this computer

def kind_of_computer():
    return {"darwin": "Mac", "win32": "Windows PC"}.get(sys.platform, "Linux computer")


@functools.lru_cache(maxsize=1)
def system_name():
    """The name the system shows for this computer."""
    name = ""
    try:
        if sys.platform == "darwin":
            name = subprocess.run(["/usr/sbin/scutil", "--get", "ComputerName"], capture_output=True, timeout=2,
                                  check=True).stdout.decode("utf-8").strip()
        elif sys.platform == "win32":
            name = os.environ.get("COMPUTERNAME", "")
        else:
            try:
                found = re.search(r'(?m)^PRETTY_HOSTNAME=(.*)$', Path("/etc/machine-info").read_text("utf-8"))
                name = found[1].strip().strip("\"'") if found else ""
            except OSError:
                pass
            name = name or socket.gethostname().partition(".")[0]
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return screen(name, 40) or kind_of_computer()


def computer():
    """{"name": what the others see, "asked": whether the owner has answered}."""
    name = screen(read_json(cache() / "computer.json").get("name"), 40)
    return {"name": name, "asked": True} if name else {"name": system_name(), "asked": False}


def set_computer_name(text):
    name = screen(text, 41)
    if not name or len(name) > 40:
        raise ValueError("1 to 40 characters, no links or paths.")
    try:
        write_json(cache() / "computer.json", {"name": name})
    except OSError:
        raise ValueError("Could not save the name.") from None
    return "Saved"


# ---------------------------------------------------------------- the own status, from the local stores

def next_day(day, step=1):
    return (date.fromisoformat(day) + timedelta(days=step)).isoformat()


def turns_query(since):
    """The times of the recorded messages. A private message and a message of a program stay out.

    In Antigravity only the reply tells whether a message is private, so it counts from its reply on.
    """
    def query(db):
        rows, last, hidden = [], {}, set()
        for seq, client, chat, asked, private, answered in db.execute(
                "SELECT seq,client,chat,asked,question IS NULL OR client='antigravity' AND coalesce(answered,'')='',"
                "answered FROM turns "
                "WHERE asked>=? OR answered>=? ORDER BY seq", (since, since)):
            if not private or answered != "":       # a message of a program changes nothing here
                (hidden.add if private else hidden.discard)((client, chat))
            if private:
                # The time before it does not run on into the private exchange.
                number = last.get((client, chat))
                if number is not None and rows[number][4] is None:
                    rows[number][4] = rows[number][3]
                continue
            last[client, chat] = len(rows)
            rows.append([seq, client, chat, asked, answered])
        return rows, hidden
    return query


def label_of(root, session):
    try:
        return codex_note.session_label(root / sender.STATE, session[1], session[0])
    except codex_note.CaptureConflict:
        return None


def own_chats(feed, root, day, start, end, now):
    """[{app, at, busy, spans}] in the time of this computer."""
    since = datetime.fromtimestamp(start - 86400, timezone.utc).isoformat()
    rows, hidden = feed.sources.read(root / hooks.DB, "exchange/" + day, turns_query(since)) or ([], set())
    rows = [row for row in rows if (live_feed.epoch(row[3]) or end) < end]
    lab = feed.sources.read(Path.home() / ".research-lab" / "v5" / "live.sqlite3", "lab", live_feed.sessions_query)
    sessions = (lab or ({}, {}))[0].get(os.path.normcase(str(root)), [])
    sessions = [s for s in sessions if (s[1], label_of(root, s)) not in hidden]
    found = []
    for chat in live_feed.chats(rows, root / sender.STATE, sessions, min(now, end), start):
        spans = [[begin, min(finish, end)] for begin, finish in chat["spans"] if begin < end]
        if spans and chat["app"] in APPS:
            found.append(dict(app=chat["app"], at=min(chat["at"], end), busy=bool(chat["busy"]) and now < end,
                              spans=spans[-60:]))
    return found[:MOST_CHATS]


def own_goal(feed, root, day):
    text, steps = live_feed.goal_file(root), live_feed.report_steps(root, day)
    lab = feed.sources.read(Path.home() / ".research-lab" / "v5" / "live.sqlite3", "lab", live_feed.sessions_query)
    seen = (lab or ({}, {}))[1].get(os.path.normcase(str(root)))
    if seen and figures.day_of(seen[2]) == day:
        text = seen[0] or text
        counted = re.match(r"(\d+)/(\d+)", seen[1])
        if counted:
            steps = int(counted[1]), int(counted[2])
    text = named(text)
    if not text:
        return None
    done, of = steps or (0, 0)
    return dict(text=text, done=min(done, of, 10000), of=min(of, 10000))


def notes_query(state):
    """The accepted records of the project, and what the publisher says about their slots."""
    def query(db):
        with closing(sqlite3.connect((state / "publisher.sqlite").as_uri() + "?mode=ro", uri=True, timeout=0)) as pub:
            controls = dict(pub.execute("SELECT key,value FROM controls"))
        found = []
        for body, rev, manual in db.execute("SELECT body,rev,manual FROM records WHERE body IS NOT NULL ORDER BY rowid"):
            data = json.loads(body)
            slot = f'{data["day"]}/{data["id"]}'
            # A held or withdrawn note and one that was edited by hand are not sent by the sender either.
            if manual or controls.get(slot):
                continue
            chat = json.loads(controls.get("capture-chat/" + slot, '[""]'))[0]
            found.append(dict(slot=slot, rev=rev, day=data["day"], at=notes.instant(data["updated"]).timestamp(),
                              made=notes.instant(data["recorded"]).timestamp(),
                              app=str(chat).partition("-")[0],
                              **{name: "" if data[name] in ("None", codex_note.OPEN.get(name)) else data[name]
                                 for name in ("finding", "next", "decision")}))
        return sorted(found, key=lambda note: note["at"])
    return query


def own_entries(feed, folder, day, skew):
    """The notes of the day that the website may have: newer than the connection of the folder, as recorded."""
    state = folder["root"] / sender.STATE
    found = []
    for note in feed.sources.read(state / "host.sqlite", "exchange", notes_query(state)) or []:
        of = figures.day_of(note["made"] - skew) if skew else note["day"]
        first = folder["baseline"].get(note["slot"])
        if of != day or first and note["rev"] <= first[0]:
            continue        # the sender never sends a note from before the folder was connected
        texts = [named(note[name]) for name in ("finding", "next", "decision")]
        if None in texts or not any(texts):
            continue
        ident = hashlib.sha256(f'exchange-note-v1:{folder["workspace"]}:{note["slot"]}'.encode()).hexdigest()[:16]
        found.append(dict(id=ident, at=note["at"], app=note["app"] if note["app"] in APPS else "",
                          text=texts[0], next=texts[1], decision=texts[2]))
    return found[-40:]


def status_of(feed, folder, day, since, skew, now, name, empty=False):
    """The body of the request. Times are those of the website: the own clock minus its difference.

    empty asks whether this folder may take part, without telling anything about the day.
    """
    root = folder["root"]
    chats, goal, entries = [], None, []
    if not empty:
        start = figures.midnight(day) + skew
        end = figures.midnight(next_day(day)) + skew
        chats = own_chats(feed, root, day, start, end, now)
        goal = own_goal(feed, root, day)
        entries = own_entries(feed, folder, day, skew)

    def at(value):
        return max(1, int(min(value, now) - skew))
    return dict(
        project=folder["project"], workspace=folder["workspace"], version=folder["version"], computer=name, day=day,
        chats=[dict(app=c["app"], at=at(c["at"]), busy=c["busy"],
                    spans=[[at(a), max(at(a), at(b))] for a, b in c["spans"]]) for c in chats],
        goal=goal, entries=[dict(e, at=at(e["at"])) for e in entries], since=since)


# ---------------------------------------------------------------- the answers of others

def count(value, low=0, high=LAST_TIME):
    return type(value) is int and low <= value <= high


def checked(status):
    """A status of another computer with named fields only, each cut to its limit. None if it is damaged."""
    try:
        origin, day, at = status["from"], status["day"], status["at"]
        if not (re.fullmatch("[A-Za-z0-9_-]{1,64}", origin) and date.fromisoformat(day).isoformat() == day
                and count(at, 1)):
            return None
        chats = []
        for chat in status["chats"][:MOST_CHATS]:
            if chat["app"] in (*APPS, "") and count(chat["at"], 1):
                chats.append(dict(app=chat["app"], at=chat["at"], busy=chat["busy"] is True,
                                  spans=[[a, b] for a, b in chat["spans"][:60]
                                         if count(a, 1) and count(b, 1) and a <= b]))
        entries = []
        for entry in status["entries"][:40]:
            texts = {name: plain(entry[name]) for name in ("text", "next", "decision")}
            if count(entry["at"], 1) and any(texts.values()):
                entries.append(dict(id=plain(entry["id"], 16), at=entry["at"],
                                    app=entry["app"] if entry["app"] in APPS else "", **texts))
        goal = status["goal"]
        if goal is not None:
            text = plain(goal["text"])
            goal = (dict(text=text, done=goal["done"], of=goal["of"])
                    if text and count(goal["done"], 0, 10000) and count(goal["of"], goal["done"], 10000) else None)
        return {"from": origin, "computer": plain(status["computer"], 40) or "Another computer", "day": day,
                "at": at, "chats": chats, "goal": goal, "entries": entries}
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        return None


def stored(state, now):
    """The copies of a file that are not older than 30 days, each checked."""
    kept = state.get("statuses")
    kept = kept.values() if isinstance(kept, dict) else []
    skew = state.get("skew") if count(state.get("skew"), -LAST_TIME) else 0
    return [s for s in map(checked, kept) if s and s["at"] >= now - skew - KEEP_SECONDS]


def others(root, day=None):
    """The statuses of the other computers of this folder, of one day or of all, in the time of this computer.

    No network. Damaged or hostile files give nothing, never an error.
    """
    try:
        path, now = file_of(root), time.time()
        info = path.stat()
        signature = info.st_ino, info.st_mtime_ns, info.st_size
        if READ.get(path, (None,))[0] != signature:
            state = read_json(path)
            READ[path] = signature, state.get("skew") if count(state.get("skew"), -LAST_TIME) else 0, stored(state, now)
        _, skew, found = READ[path]
        found = [s for s in found if s["at"] >= now - skew - KEEP_SECONDS]
        # Two computers may have the same name, also the name of this one.
        mine = {live_feed.this_computer().casefold(), "this computer"}
        if found:
            mine.add(computer()["name"].casefold())
        labels, used = {}, {}
        for status in sorted(found, key=lambda s: s["from"]):
            if status["from"] not in labels:
                name = status["computer"]
                if name.casefold() in mine:
                    name += " (other)"
                used[name.casefold()] = number = used.get(name.casefold(), 0) + 1
                labels[status["from"]] = name if number == 1 else f"{name} {number}"
        result = []
        for status in found:
            if day and status["day"] != day:
                continue
            name, start = labels[status["from"]], figures.midnight(status["day"])

            def local(value):
                return min(max(value + skew, start - 86400), start + 2 * 86400)
            at = local(status["at"])
            fresh = now - (status["at"] + skew) <= IDLE_SECONDS
            goal = status["goal"]
            result.append({
                "from": status["from"], "computer": name, "day": status["day"], "at": at, "goal": goal,
                "chats": [dict(app=c["app"], computer=name, busy=fresh and c["busy"], doing="",
                               # A chat at work gives the time of its question, and its last piece runs on.
                               at=local(max([c["at"], *(end for _, end in c["spans"])])), other=True,
                               spans=[[local(a), local(b)] for a, b in c["spans"]]) for c in status["chats"]],
                "entries": [dict(e, at=local(e["at"]), computer=name) for e in status["entries"]]})
        return sorted(result, key=lambda s: (s["computer"].casefold(), s["day"]))
    except Exception:       # a copy must never break the window
        return []


def days(root):
    """The days for which there is something of another computer."""
    return sorted({s["day"] for s in others(root) if s["chats"] or s["entries"]})


# ---------------------------------------------------------------- the request

@functools.lru_cache(maxsize=1)
def trusted():
    """Once per program: reading the certificates took half of the processor time of a request."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    if sys.platform == "darwin" and not context.cert_store_stats()["x509_ca"]:
        context.load_verify_locations(cafile="/etc/ssl/cert.pem")
    return context


def hang_up(connected):
    try:
        connected.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def post(origin, token, body, seconds):
    """(status, answer, the time of the website). Raises Unreachable without an answer."""
    connection = guard = None
    try:
        connection = http.client.HTTPSConnection(relay.validate(origin).removeprefix("https://"), timeout=seconds,
                                                 context=trusted())
        connection.connect()
        guard = threading.Timer(seconds, hang_up, (connection.sock,))
        guard.daemon = True
        guard.start()
        connection.request("POST", "/v1/exchange",
                           body=json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                           headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        response = connection.getresponse()
        when = response.getheader("Date")
        raw = response.read(MAX_ANSWER + 1) if response.status == 200 else b""
        answer = json.loads(raw) if raw and len(raw) <= MAX_ANSWER else None
        try:
            when = parsedate_to_datetime(when).timestamp() if when else None
        except (TypeError, ValueError):
            when = None
        return response.status, answer if isinstance(answer, dict) else None, when
    except Exception:
        raise Unreachable from None
    finally:
        if guard is not None:
            guard.cancel()
        if connection is not None:
            connection.close()


def registry():
    """The connected folders and the pairing, read without the lock of the sender.

    None if nothing is connected. Raises if the registry cannot be read, and then nothing is deleted.
    """
    path = Path.home() / ".project-monitor-sender" / "registry.sqlite"
    if not path.exists():
        return None
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        paired = gui.pin_for(db)
        if not paired or gui.exclusive_registry(db):
            return None
        account = sender.sender_id(db)
        folders = []
        for row in db.execute("SELECT " + gui.FIELDS + " FROM projects").fetchall():
            if not relay.joined(db, row, paired[0], account):
                continue
            version = None
            if relay.table_exists(db, "relay_schedule"):
                version = db.execute("SELECT version FROM relay_schedule WHERE workspace=?", (row[3],)).fetchone()
            baseline = json.loads(row[4])
            folders.append(dict(root=Path(row[1]), project=row[0], workspace=row[3],
                                version=version[0] if version else None,
                                baseline=baseline if isinstance(baseline, dict) else {}))
        return dict(origin=paired[0], fingerprint=paired[1], account=account, folders=folders)


def forget(state):
    """What the website no longer allows. The next question asks for everything again."""
    for name in ("statuses", "present", "closed", "told"):
        state.pop(name, None)
    state["since"] = 0


def keep(state, answer, now):
    """Apply one answer. True if a folder appeared that was not named before."""
    present = [p for p in answer["present"] if isinstance(p, str)][:200]
    before = state.get("present")
    fresh = any(p not in before for p in present) if isinstance(before, list) else bool(present)
    kept = {f'{s["from"]} {s["day"]}': s for s in stored(state, now)}
    for status in map(checked, answer["status"]):
        if status:
            kept[f'{status["from"]} {status["day"]}'] = status
    state["statuses"] = {k: s for k, s in kept.items() if s["from"] in present}
    state["present"] = present
    return fresh


def one_folder(feed, folder, pairing, token, common, name, deadline, check, idle, peek):
    """Send the status of one folder, and yesterday's when it changed since it was sent, and keep what comes back."""
    path = file_of(folder["root"])
    state = read_json(path)
    state["tried"] = time.time()
    retried = False
    try:
        for _ in range(8):
            left = deadline - time.monotonic()
            if left <= .2:
                return
            now, skew = time.time(), common.get("skew", 0)
            today = figures.day_of(now - skew)
            yesterday = next_day(today, -1)
            empty = state.get("allowed") is not True
            day, closing_day = today, False
            since = state.get("since") if count(state.get("since")) else 0
            if not empty and (check or not str(state.get("closed")).startswith(yesterday)):
                body = status_of(feed, folder, yesterday, since, skew, now, name)
                # Its goal is the one of now, so it does not count as a change.
                ended = hashlib.sha256(json.dumps([body["chats"], body["entries"]]).encode()).hexdigest()[:16]
                ended, was = yesterday + " " + ended, str(state.get("closed"))
                # Also when nothing is left of it, if the others were told something on that day.
                if was != ended and (body["chats"] or body["entries"] or was.startswith(yesterday)
                                     or state.get("told") == yesterday):
                    day, closing_day = yesterday, True
                else:
                    state["closed"] = ended
            if not closing_day:
                body = status_of(feed, folder, day, since, skew, now, name, empty)
            answered = post(pairing["origin"], token, body, min(REQUEST_SECONDS, left))
            status, answer, website = answered
            if website is not None:
                measured = int(time.time() - website)
                measured = measured if abs(measured) > SKEW_SECONDS else 0
                changed = abs(measured - skew) > SKEW_SECONDS
                if changed or not measured:
                    common["skew"] = measured
                state["skew"] = common.get("skew", 0)
                if changed and status in (200, 400) and not retried:
                    retried = True
                    continue        # again, with the times and the day of the website
            if status == 404:
                raise Older
            if status == 403:
                raise Refused
            if status == 409:
                # The folder or its version is unknown to the website, as after a move to Project Trash. The
                # check has just read the version, so it counts there. The window may only be ahead of the check.
                if check:
                    forget(state)
                    state["allowed"] = False
                return
            if status != 200 or not answer or type(answer.get("allowed")) is not bool:
                return
            if not answer["allowed"]:
                forget(state)
                state["allowed"] = False
                return
            if not (isinstance(answer.get("present"), list) and isinstance(answer.get("status"), list)
                    and count(answer.get("at"))):
                return
            # A folder that newly takes part may have older days: ask for them from the start.
            again = keep(state, answer, now) and since > 0
            state["since"] = 0 if again else answer["at"]
            state["allowed"] = True
            if closing_day:
                state["closed"] = ended
            elif body["chats"] or body["entries"]:
                state["told"] = day
            if not (empty or closing_day or again or answer.get("more") is True):
                return
    finally:
        choice = peek(folder["root"])
        if idle() and choice and choice["mode"] != "off":      # it may have been switched off or removed meanwhile
            write_json(path, state)
            if (peek(folder["root"]) or choice)["mode"] == "off":       # or just while this was written
                drop(folder["root"])


def exchange_all(deadline, idle, peek, check):
    common_path = copies() / "computer-state.json"
    pairing = registry()
    watched, files = [], {common_path.name}
    for folder in (pairing or {}).get("folders", ()):
        choice = peek(folder["root"])
        if choice and choice["mode"] == "off":
            continue        # Off neither sends nor receives, and keeps nothing
        files.add(file_of(folder["root"]).name)
        if choice and folder["version"] and folder["root"].is_dir() and folder["root"].resolve() == folder["root"]:
            watched.append(folder)
    try:
        found = list(copies().iterdir())
    except OSError:
        found = []
    for path in found:
        try:
            if path.name not in files and (path.suffix == ".json" or time.time() - path.stat().st_mtime > MINUTE):
                path.unlink(missing_ok=True)
            elif path != common_path:
                state = read_json(path)
                kept = stored(state, time.time())
                if len(kept) != len(state.get("statuses") or ()):
                    write_json(path, dict(state, statuses={f'{s["from"]} {s["day"]}': s for s in kept}))
        except (OSError, TypeError):    # a damaged file, or one that another program has open: the others go on
            continue
    if not watched:
        return
    common = read_json(common_path)
    if not count(common.get("skew", 0), -LAST_TIME):
        common.pop("skew")
    older = common.get("older")
    if count(older) and 0 <= time.time() - older < OLDER_SECONDS:
        return
    name = computer()["name"]
    token = relay.keyring(pairing["origin"], pairing["account"], pairing["fingerprint"])
    feed = live_feed.Feed()
    watched.sort(key=lambda f: read_json(file_of(f["root"])).get("tried") or 0)
    try:
        for folder in watched:
            if time.monotonic() >= deadline or not idle():
                break
            state = {} if check else read_json(file_of(folder["root"]))
            if state.get("allowed") is False or state.get("allowed") and not state.get("present"):
                continue        # not allowed, or nobody else takes part: asked with each check only
            try:
                one_folder(feed, folder, pairing, token, common, name, deadline, check, idle, peek)
            except (Older, Refused, Unreachable):
                raise
            except Exception:       # one folder that cannot be read does not stop the others
                continue
        common.pop("older", None)
    except Older:
        common["older"] = int(time.time())
        for folder in pairing["folders"]:
            drop(folder["root"])
    except Refused:
        for folder in pairing["folders"]:
            drop(folder["root"])
    except Unreachable:
        pass
    finally:
        if idle():
            write_json(common_path, common)


def run(budget=BUDGET, idle=lambda: True, peek=live_feed.peek, check=True):
    """One exchange for every connected folder that is not Off. Never raises.

    check is False for the runs in between the five-minute checks, while the window is open.
    """
    if not RUNNING.acquire(blocking=False):
        return
    try:
        exchange_all(time.monotonic() + budget, idle, peek, check)
    except Exception:       # nothing here may disturb the sending or the window
        pass
    finally:
        RUNNING.release()


def after_check():
    """The part of the five-minute check, with a time limit of its own for everything."""
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(BUDGET + 5)


def every_minute(done, idle, first=2):
    """While the window is open, until done is set."""
    while not done.wait(first):
        first = MINUTE
        if idle():
            run(idle=idle, check=False)
