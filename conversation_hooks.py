"""Optional client hooks. Only the submitted prompt and final answer enter a local store.
Antigravity names them in no event. Its transcript is read for them, and only when an answer ends.

Their words are kept only for a chat that a consent covers, until the website has them.
"""
from contextlib import closing, contextmanager, suppress
from datetime import datetime, timezone
import hashlib
from itertools import combinations
import json
import os
from pathlib import Path
import re
from desktop_support import check_owner, git_command, hook_command, same_root
import sqlite3
import stat
import subprocess
import sys

import agy_hooks
from codex_note import ENROLLMENT, _ready, _unique, session_label
from labpilot.localgit import no_console
from labpilot.engine import _open_state, encode
from single_user import check_folder, file_identity, FOLDER_BINDING, workspace

CONFIG = {"claude": ".claude/settings.local.json", "codex": ".codex/hooks.json", "antigravity": agy_hooks.CONFIG}
CLIENTS = tuple(",".join(apps) for n in (1, 2, 3) for apps in combinations(CONFIG, n))  # every choice, in one order
PROMPT, STOP = "UserPromptSubmit", "Stop"
DB = ".project-monitor/conversations.sqlite"
# A message of Antigravity can be older than its event. Since when it is recorded, and since when chats count.
BEGAN, OPENED = "began/antigravity", "archive/v2/opened"
MAX_INPUT = 1024 * 1024
CLEAN = "clean/v1"  # the installation that left the file with no words but those of its rows
# Match only a machine envelope at the beginning. Keep ordinary questions
# that quote a tag or discuss tasks. Keep this pattern in sync with the archive viewer.
NOTICE = re.compile(r"^[\s\ufeff]*(?:<|&lt;)[ \t]*(?:task[-_ ](?:notification|update|board|list|result|status|id)|(?:sub[-_ ]?agent|agent)[-_ ](?:notification|message|update)|teammate[-_ ]message|system[-_ ]reminder|tool[-_ ]result|local-command-(?:stdout|stderr)|command-(?:name|message))(?=[\s/>]|&gt;)", re.I)
CLAUDE_CROSS_SESSION_OPEN = re.compile(
    r'\s*<cross-session-message from="local_[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-'
    r'[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}" from-name="[^"<>\x00-\x1f\x7f]+">')
CLAUDE_CROSS_SESSION_BOUNDARY = re.compile(r"(?P<close></cross-session-message>\s*)|</?cross-session-message")
# Blocks that an app puts in front of a person's words. Complete blocks are removed
# from the start of a prompt. Session envelopes are not in this list, because a
# person can add text to one.
MACHINE = ("system-reminder", "task-notification", "local-command-caveat", "local-command-stdout",
           "local-command-stderr", "command-name", "command-message", "command-args")
LEAD = re.compile(r"\s*<(" + "|".join(MACHINE) + r")(?:\s[^<>]*)?>(?:(?!</?\1[\s>]).)*</\1>", re.S)
CODEX_SUGGESTION = "This is an app-generated request for a suggested next user message."
# The privacy rule for chats. The website applies the same text, so keep both alike.
# _SPACES lists every space that JavaScript knows, _START stands in for a word boundary
# and re.A keeps letters to ASCII, so both languages give the same answer. Every search
# is linear or bounded: (?!_MARK) ends a run of marks once, and a digit has to be near.
_START = r"(?<![A-Za-z0-9])"
_SPACES = r"\s\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
_SPACE, _CLOSE, _MARK = f"[{_SPACES}]", rf"[{_SPACES}\"'`*_]", rf"[{_SPACES}\"'“`*_]"
_IS = f"{_CLOSE}*(?:(?:[就改设]?[是为成]{_CLOSE}*)?[:=：]|[就改设]?[是为成]){_MARK}*(?!{_MARK})"
_VALUE, _DIGIT = "[A-Za-z0-9._~+/=:%@!#$&?-]", "{0,200}?[0-9]"
_PASSWORD = _START + "(?:password|passphrase|passwd)"
_BLANK, _NEAR = r"[ \t\u00a0\u3000]", r"[ \t\u00a0\u3000\"'“`*_]"  # on the same line
_AFTER = r"[ \t\u00a0\u3000\"'“`*]"  # what may follow the English word, so that password_hash stays a name
_PLAIN = "[A-Za-z0-9._~+%@!#$&?-]"  # without = : / so that a link or an option such as min_length=12 ends early
_OTHER = rf"[0-9]{{4}}[-.][0-9]|\$[A-Za-z_]|(?:sha|aes|rsa)-?[0-9]|pbkdf2|base64|chacha20|utf8|{_PLAIN}{{0,200}}[(\[]"
CHAT_RULES = (
    # Marks that a person sets
    r"[\[［【](?:private|私密)[\]］】]|" + _START + r"off the record(?![A-Za-z])",
    # Key formats
    "|".join([
        r"-----BEGIN", r"FAKE[_-]SECRET",
        _START + r"gh[pousr]_[A-Za-z0-9]{12,}", _START + r"github_pat_[A-Za-z0-9_]{12,}",
        _START + r"sk-(?=[A-Za-z0-9_-]" + _DIGIT + r")[A-Za-z0-9_-]{12,}", _START + r"xox[abeoprs]-[A-Za-z0-9-]{8,}",
        _START + r"(?:AKIA|ASIA)[A-Z0-9]{16}(?![A-Za-z0-9])", _START + r"AIza[A-Za-z0-9_-]{35}",
        r"(?:(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{10,}|" + _START + r"eyJ[A-Za-z0-9_-]{10,500})\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{6,}",
        _START + f"authorization{_IS}(?:basic|bearer){_SPACE}+[A-Za-z0-9._~+/=-]{{12,}}",
        _START + f"bearer{_SPACE}+(?=[A-Za-z0-9._~+/-]{_DIGIT})[A-Za-z0-9._~+/-]{{12,}}"]),
    # Passwords after a sign, after 是 or 为, and a value with a digit right behind the word
    f"{_PASSWORD}(?:{_BLANK}+is)?{_CLOSE}*[:=：]|(?:{_PASSWORD}|密码|口令){_IS}[!-~]{{4,}}"
    f"|(?:{_START}(?:password|passphrase)(?:{_BLANK}+is)?(?={_AFTER})|密码|口令){_NEAR}*(?!{_NEAR}|{_OTHER})(?={_PLAIN}{_DIGIT}){_PLAIN}{{8,}}",
    # A label with a value that holds a digit
    f"(?:{_START}(?:secret(?:[_ -]?access)?(?:[_ -]?key)?|token|cookie|api[_ -]?key|access[_ -]?token|authorization)|密钥|令牌)"
    f"{_IS}(?:(?:basic|bearer|token){_SPACE}+)?(?={_VALUE}{_DIGIT}){_VALUE}{{10,}}",
)
CHAT_RULE = re.compile("|".join(f"(?:{rule})" for rule in CHAT_RULES), re.I | re.A)
SCHEMA = {"turns": """seq INTEGER PRIMARY KEY, client TEXT NOT NULL, chat TEXT NOT NULL, epoch TEXT,
          turn TEXT, asked TEXT NOT NULL, question TEXT, answered TEXT, reply TEXT,
          UNIQUE(chat, turn)"""}


def require(ok):
    if not ok:
        raise ValueError("Invalid local capture configuration")


def regular(path, private=False):
    info = path.lstat()
    require(path.resolve() == path and stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and check_owner(path, private=private))
    return path


def project(root):
    folder = root / ".project-monitor"
    require(root != Path.home() and root != root.parent and folder.resolve() == folder
            and folder.is_dir() and check_owner(folder, private=True))
    require(regular(folder / ".gitignore").read_bytes() == b"*\n")
    regular(folder / "installed-sha256.json")
    return folder / ".research-notes"


@contextmanager
def store(root, create=False, *, allow_unbound=False, bind_existing=False):
    path = root / DB
    existing = path.exists() or path.is_symlink()
    if existing:
        regular(path, private=True)
    else:
        require(create)
    for suffix in ("-wal", "-shm", "-journal"):
        side = Path(str(path) + suffix)
        if side.exists() or side.is_symlink():
            regular(side, private=True)
    with closing(_open_state(path, "Conversation", encode(["local-hooks-v1", str(root)]), SCHEMA)) as db:
        db.execute("PRAGMA secure_delete=ON")
        identity = fingerprint(file_identity(path))
        stored = configured(db, FOLDER_BINDING)
        if stored is None and (not existing or bind_existing):
            with db:
                db.execute("INSERT INTO controls VALUES (?,?)", (FOLDER_BINDING, identity))
            stored = identity
        require(stored == identity or (stored is None and allow_unbound))
        yield db


def pin(root):
    return hashlib.sha256(os.fsencode(root)).hexdigest()


def command(root, client):
    executable = str(Path(sys.argv[0]).resolve())
    return hook_command([sys.executable, "-I", "-B", executable, "--receive-hook", client, pin(root)],
                        os.name == "nt")


def configured(db, client):
    row = db.execute("SELECT value FROM controls WHERE key=?", (client,)).fetchone()
    return row[0] if row else None


def settings(root, client, enable, previous):
    """Own exactly two hook groups. Preserve all other settings, including other hooks."""
    path = root / CONFIG[client]
    if client == "antigravity":
        ours = command(root, client)  # its entry can stand there without a record, if a change was ended halfway
        new = ours if enable else None
        return path, *agy_hooks.settings(path, new, previous or ours), new
    require(not path.parent.is_symlink() and not path.is_symlink())
    if path.parent.exists():
        require(path.parent.is_dir() and check_owner(path.parent))
    old = regular(path).read_bytes() if path.exists() else None
    cfg = {} if old is None else json.loads(old, object_pairs_hook=_unique)
    require(isinstance(cfg, dict))
    hooks = cfg.setdefault("hooks", {})
    require(isinstance(hooks, dict))
    new = command(root, client) if enable else None
    for event in (PROMPT, STOP):
        groups = hooks.get(event, [])
        require(isinstance(groups, list))
        kept, ours = [], [handler(new)] if new else []
        for group in groups:
            require(isinstance(group, dict) and isinstance(group.get("hooks"), list))
            if group == handler(previous or new):  # also without a record, if a change was ended halfway
                kept, ours = kept + ours, []       # in its place, because an approval can depend on it
                continue
            require("--receive-hook" not in json.dumps(group))
            kept.append(group)
        kept += ours
        if kept:
            hooks[event] = kept
        else:
            hooks.pop(event, None)
    if not hooks:
        cfg.pop("hooks")
    data = old if agy_hooks.unchanged(old, cfg) else (json.dumps(cfg, indent=2, ensure_ascii=False) + "\n").encode()
    return path, old, data, new


def handler(cmd):
    return {"hooks": [{"type": "command", "command": cmd, "timeout": 8}]}


def installed(root, client, cmd, *, from_timer=False):
    # A timer runs under a different launcher. Compare the saved handler to the
    # client's actual configuration. The hook itself still checks its exact CLI.
    if not cmd or (not from_timer and cmd != command(root, client)):
        return False
    path = root / CONFIG[client]
    if client == "antigravity":
        return agy_hooks.installed(path, cmd)
    if not path.exists():
        return False
    cfg = json.loads(regular(path).read_bytes(), object_pairs_hook=_unique)
    require(isinstance(cfg, dict) and isinstance(cfg.get("hooks", {}), dict))
    return all(handler(cmd) in cfg.get("hooks", {}).get(kind, []) for kind in (PROMPT, STOP))


def silent(db, clients):
    """The apps without an answered message since their mark was set, each with the time of its last one before."""
    found = {}
    for client in clients:
        last, when = db.execute("SELECT max(seq),asked FROM turns WHERE client=? AND answered>'' "
                                "AND (question IS NOT NULL OR client='antigravity')", (client,)).fetchone()
        mark = configured(db, "setup-start/" + client)
        if last is None or mark is None or last <= int(mark):
            found[client] = when
    return found


def waited_for(root, silent):
    """Those of them whose file has changed since that message. The others have run with the hook that is there."""
    def shown(client, when):
        try:
            return when and datetime.fromisoformat(when).timestamp() > (root / CONFIG[client]).stat().st_mtime
        except (OSError, ValueError):
            return False
    return [client for client, when in silent.items() if not shown(client, when)]


def git_isolation(root, clients, apply, replace):
    """Protect untracked settings with local excludes. Never edit tracked files or the index."""
    def git(*args):
        command, env = git_command()
        result = subprocess.run([*command, *args], executable=command[0], cwd=root, env=env,
                                capture_output=True, timeout=5, **no_console())
        return result

    repo = git("rev-parse", "--show-toplevel")
    if repo.returncode:
        # Some sandboxes mount empty .git placeholders above the project.
        for directory in (root, *root.parents):
            dot = directory / ".git"
            require(not dot.is_symlink() and (not dot.exists() or
                    (directory != root and dot.is_dir() and not any(dot.iterdir()))))
        return
    require(same_root(repo.stdout, root))
    paths = [CONFIG[c] for c in clients] + [DB]
    tracked = git("ls-files", "-z", "--", *paths)
    require(tracked.returncode == 0)
    if tracked.stdout:
        raise SystemExit("Stopped. Git tracks " + os.fsdecode(tracked.stdout).split("\0")[0] + ".")
    missing = []
    for path in paths:
        code = git("check-ignore", "-q", "--", path).returncode
        require(code in (0, 1))
        if code:
            missing.append(path)
    if not missing:
        return
    require(DB not in missing)
    exclude = root / ".git/info/exclude"
    require(exclude.parent.resolve() == exclude.parent and (root / ".git").is_dir())
    print("Local Git exclusions:", ", ".join(missing))
    if apply:
        before = regular(exclude).read_bytes() if exclude.exists() else None
        data = (before or b"") + b"\n" + "".join("/" + name + "\n" for name in missing).encode()
        put(exclude, before, data, replace)
        require(all(git("check-ignore", "-q", "--", p).returncode == 0 for p in missing))


def put(path, old, data, replace):
    """Write a file. None stands for no file, before or after."""
    if old == data:
        return
    if data is None:
        agy_hooks.discard(path, old)
    elif old is None:
        path.parent.mkdir(mode=0o700, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)
    else:
        replace(path, old, data)


def manage(root, mode, selected, replace):
    os.umask(0o077)
    require(selected in (None, *CLIENTS))
    clients = tuple(selected.split(",")) if selected else tuple(CONFIG)
    if not selected and mode in ("preview", "enable"):
        clients = clients[:2]  # as before the third app, which only its name switches on
    state = project(root)
    with workspace(state, lock_timeout=3, allow_unbound=mode in ("status", "disable")) as (pub, host):
        bound = check_folder(pub, allow_unbound=mode in ("status", "disable"))
        if mode == "latest":
            _ready(pub, host)
        elif mode in ("preview", "enable"):
            # Also while the folder is off. Its hooks are there and record nothing.
            require(pub.control(ENROLLMENT) == "enabled")
        path = root / DB
        if mode == "status" and not path.exists() and not path.is_symlink():
            blocked = not bound or bool(host.publication_blocker())
            print(json.dumps({c: dict(configured=False, command_changed=False, blocked=blocked,
                                      prompts=0, answers=0) for c in clients}))
            return
        previous = dict.fromkeys(clients)
        if path.exists() or path.is_symlink():
            with store(root, allow_unbound=mode in ("status", "disable")) as db:
                previous = {c: configured(db, c) for c in clients}
                if mode == "status":
                    status = {}
                    for c in clients:
                        prompts, answers = db.execute(
                            "SELECT count(question),coalesce(sum(question IS NOT NULL AND answered>''),0) FROM turns "
                            "WHERE client=?", (c,)).fetchone()
                        status[c] = dict(configured=installed(root, c, previous[c]),
                                         command_changed=bool(previous[c] and previous[c] != command(root, c)), prompts=prompts,
                                         answers=answers, blocked=not bound or bool(host.publication_blocker()))
                    print(json.dumps(status, sort_keys=True))
                    return
                if mode == "latest":
                    row = db.execute("SELECT chat,asked,question,answered,reply FROM turns WHERE client IN ("
                                     + ",".join("?" * len(clients)) + ") AND reply IS NOT NULL "
                                     "ORDER BY answered DESC LIMIT 1", clients).fetchone()
                    print(json.dumps(dict(zip(("chat", "asked", "question", "answered", "reply"), row))
                                     if row else None))
                    return
                if mode == "disable":
                    # Revoke first, even if the user has edited a hook group.
                    from github_sender import CHAT_GRANT, AUTO_GRANT, AUTO_WINDOW, EXTRA_GRANT
                    pub.set_control(AUTO_GRANT, "")
                    pub.set_control(AUTO_WINDOW, "")
                    pub.set_control(EXTRA_GRANT, "")
                    if pub.control(CHAT_GRANT):
                        pub.set_control(CHAT_GRANT, "")
                    with db:
                        db.executemany("DELETE FROM controls WHERE key=?", [(c,) for c in clients])
                        close_questions(db, clients)
        elif mode == "latest":
            print("null")
            return
        enable = mode != "disable"
        plans = {c: settings(root, c, enable, previous[c]) for c in clients if enable or previous[c]}
        for path, _, _, _ in plans.values():
            print("Project settings:", path.relative_to(root))
        if enable:
            git_isolation(root, clients, mode == "enable", replace)
        if mode == "preview":
            print("Preview only. Times of future chats go into", DB + ". With chat sharing also their text, "
                  "until the website has it.")
            return
        changed = []
        try:
            for path, old, data, _ in plans.values():
                put(path, old, data, replace)
                changed.append((path, old, data))
            if enable:
                with store(root, create=True) as db, db:
                    db.executemany("INSERT OR REPLACE INTO controls VALUES (?,?)",
                                   [(c, plan[3]) for c, plan in plans.items()])
                    # A previous installation is not evidence that this client approved these hooks. Where nothing
                    # changes in its file, the approval stays as well, and the window has nothing to ask for.
                    marker = str(db.execute("SELECT coalesce(max(seq),0) FROM turns").fetchone()[0])
                    for c, (_, old, data, cmd) in plans.items():
                        how = "IGNORE" if old == data and previous[c] == cmd else "REPLACE"
                        db.execute(f"INSERT OR {how} INTO controls VALUES (?,?)", ("setup-start/" + c, marker))
                    new = [c for c in clients if not previous[c]]
                    begin(db, new)
                    if new:
                        import daily_line   # their chats may have had a private message today
                        daily_line.left_off(db)
        except BaseException:
            for path, old, data in reversed(changed):
                if data is None or old is not None or regular(path).read_bytes() == data:
                    put(path, data, old, replace)
            raise
        print("Review hooks in the selected clients before use. No history imported." if enable else
              "Local hooks disabled. Saved turns retained.")


def cross_session_prompt(client, body):
    """Recognize a Claude prompt consisting entirely of machine session envelopes."""
    if client != "claude" or not isinstance(body, str):
        return False
    offset = 0
    while opening := CLAUDE_CROSS_SESSION_OPEN.match(body, offset):
        # The next session tag must close this exact envelope. A nested or
        # malformed tag, or any text between envelopes, is treated as human input.
        boundary = CLAUDE_CROSS_SESSION_BOUNDARY.search(body, opening.end())
        if not boundary or boundary.group("close") is None:
            return False
        offset = boundary.end()
        if offset == len(body):
            return True
    return False


def allowed(body):
    return (isinstance(body, str) and bool(body.strip()) and len(body.encode()) <= 128 * 1024
            and "\x00" not in body and not CHAT_RULE.search(body) and not NOTICE.match(body))


def clean(body):
    """Line ends and characters that the website refuses, and broken halves of a character, fixed before sealing."""
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]", "", body)


def human_text(client, prompt):
    """Remove complete machine blocks in front. None means that no person wrote this prompt."""
    if not isinstance(prompt, str) or (client == "codex" and prompt.lstrip().startswith(CODEX_SUGGESTION)):
        return None
    start = 0
    while block := LEAD.match(prompt, start):
        start = block.end()
    if start:
        prompt = prompt[start:].lstrip()
    # A block that never ends cannot be told from a person's text. It stays unrecorded.
    return None if not prompt.strip() or cross_session_prompt(client, prompt) or NOTICE.match(prompt) else prompt


def instant(raw):
    """The stored time as the website shows it, in UTC with milliseconds."""
    value = datetime.fromisoformat(raw)
    require(value.tzinfo is not None)
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def merged(questions):
    """Several messages that one reply answers. Each later message carries its own time."""
    first, *later = questions
    return first[1] + "".join(f"\n\n[Message {n} · {instant(asked)}]\n{text}"
                              for n, (asked, text) in enumerate(later, 2))


def enrollment(pub):
    # Only future exchanges can become eligible for individual review. A stop or
    # re-registration invalidates earlier eligibility. No native ID leaves this store.
    from github_sender import REGISTRATION, CHAT_EPOCH
    return hashlib.sha256(encode([pub.control(REGISTRATION), pub.control(CHAT_EPOCH)]).encode()).hexdigest()


def fingerprint(*fields):
    return hashlib.sha256(encode(fields).encode("utf-8")).hexdigest()


def automatic_stamp(pub):
    """Only a post-consent policy check can arm future events."""
    from github_sender import AUTO_GRANT, AUTO_WINDOW
    grant, window = pub.control(AUTO_GRANT), pub.control(AUTO_WINDOW)
    if grant and window:
        return fingerprint(grant, window, enrollment(pub), pub.control("pause-epoch"))
    return None


def checkout(folder):
    """The nearest folder with its own .git, and the repository that holds its history."""
    for top in (folder, *folder.parents):
        link = top / ".git"
        if link.is_file():  # a linked worktree or a submodule
            data = top / link.read_text(encoding="utf-8").removeprefix("gitdir:").strip()
            common = data / "commondir"  # only a linked worktree has it
            return top, data / common.read_text(encoding="utf-8").strip() if common.is_file() else data
        if link.is_dir():
            return top, link
    return None, None


def separate_worktree(root, cwd):
    """Is the app working in another worktree of the project's repository?

    The Claude app starts such a chat with CLAUDE_PROJECT_DIR and the hooks of the main
    folder. Only the working directory names the worktree. Consent covers the selected folder.
    """
    (home, own), (here, shared) = checkout(root), checkout(cwd.resolve())
    return bool(home and here) and not here.samefile(home) and shared.samefile(own)


def forget(db, rows):
    """Delete the words of these exchanges. Their times stay, and a private one stays private."""
    db.executemany("UPDATE turns SET question=CASE WHEN question IS NOT NULL THEN '' END,reply=NULL WHERE seq=?",
                   [(row[0],) for row in rows])
    if rows:
        db.execute("DELETE FROM controls WHERE key=?", (CLEAN,))


def installation():
    """Setup gives every installation a number. Its folder has the same name in all versions. Without Setup: the folder."""
    here = Path(__file__).resolve().parent
    try:
        return str(json.loads((here / "installed.json").read_bytes())["instance"])
    except (OSError, ValueError, KeyError, TypeError):
        return here.name


def sweep(root):
    """Write the file anew after words were deleted, and once after every upgrade. The caller holds the folder lock.

    SQLite moves rows between its pages and leaves the old copies in the gaps, also with secure_delete.
    Version 23 left copies as well, also if it was put back for a while. A sweep that fails or is cut off
    is repeated by the next check.
    """
    version = installation()
    with suppress(OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
        if (root / DB).exists():
            with store(root, allow_unbound=True) as db:
                if configured(db, CLEAN) != version:
                    db.execute("VACUUM")
                    with db:
                        db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)", (CLEAN, version))


def uncovered(db):
    """Open questions whose words were kept for a consent that ends now."""
    return db.execute("SELECT seq FROM turns WHERE answered IS NULL AND question>'' AND EXISTS "
                      "(SELECT 1 FROM controls WHERE key='auto-start/'||seq)").fetchall()


def close_questions(db, clients=tuple(CONFIG)):
    """Recording ends or begins. No later reply joins these questions, but a private one still keeps its reply here."""
    forget(db, uncovered(db))
    db.executemany("UPDATE turns SET answered='' WHERE client=? AND answered IS NULL AND question IS NOT NULL",
                   [(c,) for c in clients])
    begin(db, clients)


def begin(db, clients):
    """What a person typed into Antigravity before this moment is not kept, also if its answer comes later."""
    if "antigravity" in clients:
        db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)", (BEGAN, datetime.now(timezone.utc).isoformat()))


def leave_out(db, chat, away, prompt):
    """A chat that began in a separate worktree stays out, wherever its working directory moves.

    Only the first message marks a chat. A chat of the selected folder is recorded also while
    the app works in a worktree, for example after a cd. The owner decided so on 21 December.
    """
    key = "worktree-chat/" + chat
    if away and prompt and not db.execute("SELECT 1 FROM turns WHERE chat=?", (chat,)).fetchone():
        db.execute("INSERT OR IGNORE INTO controls VALUES (?,'')", (key,))
    if configured(db, key) is None:
        return False
    # A question whose reply is given in the worktree stays without it.
    db.execute("UPDATE turns SET answered='' WHERE chat=? AND answered IS NULL", (chat,))
    return True


def adopt(db, chat, prompt):
    """The first event of this version in a chat closes the questions that an earlier client left open.

    Their replies were lost, and an earlier client stored a notice like a private message, without
    text. A reply that arrives now still answers the latest question, the turn that ran during the update.
    """
    key = "chat-v23/" + chat
    if configured(db, key) is None:
        rows = db.execute("SELECT seq FROM turns WHERE chat=? AND answered IS NULL ORDER BY seq", (chat,)).fetchall()
        db.executemany("UPDATE turns SET answered='' WHERE seq=?", rows if prompt else rows[:-1])
        db.execute("INSERT INTO controls VALUES (?,'')", (key,))


def unanswered(db, chat):
    """The open questions of a chat since its last reply."""
    return db.execute("SELECT seq,asked,question,epoch,turn FROM turns WHERE chat=? AND answered IS NULL AND seq>"
                      "coalesce((SELECT max(seq) FROM turns WHERE chat=? AND answered>''),0) ORDER BY seq",
                      (chat, chat)).fetchall()


def fill_in(db, pub, chat, event):
    """Give an exchange of Antigravity its words when its reply comes, as if its events had brought them.

    True if one of its messages is private, or if nobody can tell. Every message since the last reply is
    read for that, because one private message keeps the exchange here, also one from before the last Off
    and one whose event never came. What the chat consent covers goes into the first row that it covers.
    A message can have waited for its turn, so its own time counts: all of an exchange have to be from
    after the last Off, and those that are sent from after the consent began to count.
    """
    client, stamp, event["last_assistant_message"] = "antigravity", automatic_stamp(pub), None
    waiting = unanswered(db, chat)
    rows = [(int(turn.split("@")[0]) if turn else None, seq, asked) for seq, asked, _, epoch, turn in waiting
            if epoch == pub.control("pause-epoch")]
    if not rows:
        return any(row[2] is None for row in waiting)  # a private row stays open over an Off
    steps, others = [row[0] for row in rows], []
    answered, = db.execute("SELECT max(answered) FROM turns WHERE chat=? AND answered>''", (chat,)).fetchone()
    talk = agy_hooks.dialogue(event, None if None in steps else min(steps), steps[-1], answered, others)
    typed, others = ([(step, asked, clean(text)) for step, asked, words in messages
                      if (text := human_text(client, words)) is not None] for messages in (talk[0] if talk else [], others))
    secret = any(not allowed(text) for *_, text in others)
    if talk and not typed and not secret:
        return False
    private = secret or not talk or not allowed("\n".join(text for *_, text in typed))
    # Also back from private: an event can name the message before its own.
    db.executemany("UPDATE turns SET question=? WHERE seq=?", [(None if private else "", row[0]) for row in waiting])

    def since(moment, messages):
        return bool(moment) and all(datetime.fromisoformat(asked) >= datetime.fromisoformat(moment)
                                    for _, asked, _ in messages)
    if private or not since(configured(db, BEGAN), typed):
        return private
    event["last_assistant_message"] = talk[1]
    covered = [row for row in rows if stamp and row[0] is not None and
               configured(db, "auto-start/" + str(row[1])) == fingerprint(stamp, client, chat, row[2], "")]
    own = [message for message in typed if covered and message[0] >= covered[0][0]]
    if own and since(pub.control(OPENED), own):
        _, seq, asked = covered[0]
        question = merged([(asked, own[0][2]), *(message[1:] for message in own[1:])])
        db.execute("UPDATE turns SET question=? WHERE seq=?", (question, seq))
        db.executemany("INSERT OR REPLACE INTO controls VALUES (?,?)", [
            ("registration/" + str(seq), enrollment(pub)),
            ("auto-start/" + str(seq), fingerprint(stamp, client, chat, asked, question))])
        db.executemany("UPDATE turns SET answered='' WHERE seq=?", [row[1:2] for row in covered[1:]])
    return False


def record(db, client, chat, event, epoch, registration, stamp=None):
    """A reply answers every open question of its chat since the last reply.

    An open question has no answer time. An empty answer time closes a row that no
    reply may join: machine text, and messages that became part of an earlier row.
    A question that is NULL is private, and keeps its whole exchange on this computer.
    An empty question had words that were not kept, because no chat consent that the
    website has confirmed covers them. The exchange then has its times only.
    """
    native = event.get("turn_id")
    if client == "codex":
        require(isinstance(native, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", native))
    now = datetime.now(timezone.utc).isoformat()
    if event["hook_event_name"] == PROMPT:
        body = human_text(client, event.get("prompt"))
        question = clean(body) if body is not None else None
        question = question if allowed(question) else None
        turn = hashlib.sha256(native.encode()).hexdigest() if client == "codex" else None
        if client == "antigravity":
            # The event can name the message before its own. A private one counts, until fill_in has read them all.
            question = None if body is not None and question is None else ""
            body, turn = "", f"{native}@{now}" if native is not None else None
        last = db.execute("SELECT question,answered,epoch,asked FROM turns WHERE chat=? ORDER BY seq DESC LIMIT 1",
                          (chat,)).fetchone()
        kept = question if stamp or question is None else ""
        # The same event can arrive twice. An open row with the same text already holds it. Without a text its time tells.
        if last and last[1] is None and last[2] == epoch and (question and last[0] == question or
                client == "antigravity" and kept == last[0]
                and 0 <= (datetime.fromisoformat(now) - datetime.fromisoformat(last[3])).total_seconds() < 2):
            return
        while turn and db.execute("SELECT 1 FROM turns WHERE chat=? AND turn=?", (chat, turn)).fetchone():
            turn = hashlib.sha256(turn.encode()).hexdigest()  # another message in the same turn
        row = db.execute("INSERT INTO turns(client,chat,turn,asked,question,epoch,answered) VALUES (?,?,?,?,?,?,?)",
                         (client, chat, turn, now, kept, epoch, "" if body is None else None))
        if kept:
            db.execute("INSERT INTO controls VALUES (?,?)", ("registration/" + str(row.lastrowid), registration))
        if kept or stamp and client == "antigravity":
            db.execute("INSERT INTO controls VALUES (?,?)", (
                "auto-start/" + str(row.lastrowid), fingerprint(stamp, client, chat, now, question or "")))
        return
    waiting = unanswered(db, chat)
    # What is sent goes into the first row below. No other row needs its words any longer.
    forget(db, [row for row in waiting if configured(db, "auto-start/" + str(row[0])) is not None])
    db.executemany("UPDATE turns SET answered='' WHERE seq=?", [(seq,) for seq, *_ in waiting])
    # A private message keeps its exchange local, also one from before a pause.
    private = any(row[2] is None for row in waiting)
    before, waiting = waiting, [row for row in waiting if row[3] == epoch]
    if not waiting:
        # A private message from before a pause ends here too. Without a time it would look like a program's.
        db.executemany("UPDATE turns SET answered=asked WHERE seq=? AND question IS NULL", [row[:1] for row in before])
        return
    covered = [] if private or not stamp else [
        row for row in waiting if configured(db, "auto-start/"+str(row[0])) == fingerprint(stamp, client, chat, *row[1:3])]
    # Only questions under the current consent join an exchange that can be sent.
    joined = covered or waiting
    seq, asked = joined[0][:2]
    answer = event.get("last_assistant_message")
    reply = clean(answer) if isinstance(answer, str) else None
    question = merged([row[1:3] for row in covered]) if covered else None
    # Check the text as it would be sent, and the messages joined without their time lines,
    # so that a label in one message and its value in the next count as one credential.
    if question is None or not (allowed(question) and allowed("\n".join(row[2] for row in joined)) and allowed(reply)):
        db.execute("UPDATE turns SET answered=? WHERE seq=?", (now, seq))
        return
    db.execute("UPDATE turns SET question=?,answered=?,reply=? WHERE seq=?", (question, now, reply, seq))
    seal = fingerprint(stamp, seq, client, chat, asked, question, now, reply)
    db.execute("INSERT INTO controls VALUES (?,?)", ("auto-pending/"+stamp+"/"+str(seq), seal))


def session_folder(client, cwd, *, windows=os.name == "nt"):
    """Where the session began.

    Claude Code reports that folder in CLAUDE_PROJECT_DIR, and its working directory moves.
    Codex reports the session folder as the working directory. It ignores the variable, which
    a run started by a Claude session can inherit.
    """
    given = os.environ.get("CLAUDE_PROJECT_DIR", "") if client == "claude" else ""
    if windows and re.match(r"/[A-Za-z](?:/|$)", given):
        given = given[1] + ":" + (given[2:] or "/")  # the same folder as Git Bash writes it
    return given or cwd


def project_root(client, expected, cwd):
    """The pin inside the hook command names the project. Walk up from where the session began."""
    folder = Path(session_folder(client, cwd))
    require(folder.is_absolute())
    folder = folder.resolve()
    for root in (folder, *folder.parents):
        if pin(root) == expected:
            return root
        # Another checkout, such as a worktree inside the project folder.
        require(not (root / ".git").exists() and not (root / ".git").is_symlink())
    raise ValueError("Invalid local capture configuration")


def translated(event, expected):
    """The folder and an event of Antigravity in the words of the other two apps. Two times None if it brings nothing."""
    kind = {agy_hooks.MESSAGE: PROMPT, agy_hooks.REPLY: STOP}.get(agy_hooks.happened(event))
    root = next((folder for folder in agy_hooks.workspaces(event) if pin(folder) == expected), None)
    if not kind or not root:
        return None, None
    return root, dict(event, hook_event_name=kind, session_id=event.get("conversationId"),
                      cwd=event["cwd"] if agy_hooks.usable(event.get("cwd")) else str(root), prompt=event.get("lastUserInput"),
                      turn_id=agy_hooks.first_step(event))


def receive(client, expected):
    """Called only by a project hook. No model calls or uploads, and no transcript reads except in fill_in.
    The only context it gives an app is the request for the daily sentence."""
    os.umask(0o077)
    require(client in CONFIG and re.fullmatch("[0-9a-f]{64}", expected))
    raw = sys.stdin.buffer.read(MAX_INPUT + 1)
    require(len(raw) <= MAX_INPUT)
    event = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    require(isinstance(event, dict))
    if client == "antigravity":
        root, event = translated(event, expected)
        if not root:
            return print("{}")
    else:
        require(isinstance(event.get("cwd"), str))
        root = project_root(client, expected, event["cwd"])
    here = Path(__file__).resolve().parent
    require(not (here == root or here in root.parents or root in here.parents))
    kind = event.get("hook_event_name")
    require(kind in (PROMPT, STOP))
    try:
        import daily_line  # without it no sentence is asked, and nothing else changes
    except Exception:
        daily_line = None
    context = None
    main = not event.get("agent_id") and not event.get("agent_type")
    if daily_line and main and kind == STOP and event.get("stop_hook_active"):
        daily_line.second_reply(root, client, event)
    if main and not event.get("stop_hook_active"):
        state = project(root)
        chat = session_label(state, client, event.get("session_id"))
        with workspace(state, lock_timeout=3) as (pub, host):
            if pub.control(ENROLLMENT) == "enabled" and pub.control("paused") in (None, "no"):
                with store(root) as db, db:
                    if installed(root, client, configured(db, client)):
                        check_folder(pub)
                        require(configured(db, FOLDER_BINDING) == fingerprint(file_identity(root / DB)))
                        adopt(db, chat, kind == PROMPT)
                        if not leave_out(db, chat, separate_worktree(root, Path(event["cwd"])), kind == PROMPT):
                            private = client == "antigravity" and kind == STOP and fill_in(db, pub, chat, event)
                            record(db, client, chat, event, pub.control("pause-epoch"), enrollment(pub),
                                   automatic_stamp(pub))
                            if daily_line:
                                context = daily_line.hook(db, pub, client, chat, event, private=private)
                if pub.pending():
                    # The message is safe. Now finish a note whose program was ended while it saved.
                    from github_sender import ERRORS, finish_save
                    with suppress(*ERRORS):
                        finish_save(pub, host)
    if client == "antigravity":
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": context}}]} if context else {}))
    elif kind == STOP:
        print("{}")
    elif context:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": PROMPT, "additionalContext": context}}))
