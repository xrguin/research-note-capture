"""Optional client hooks. Only the submitted prompt and final answer enter a local store."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from desktop_support import check_owner, git_command, hook_command, same_root
import stat
import subprocess
import sys

from codex_note import ENROLLMENT, _ready, _unique, session_label
from labpilot.localgit import no_console
from labpilot.engine import _open_state, encode
from single_user import check_folder, file_identity, FOLDER_BINDING, workspace

CONFIG = {"codex": ".codex/hooks.json", "claude": ".claude/settings.local.json"}
PROMPT, STOP = "UserPromptSubmit", "Stop"
DB = ".project-monitor/conversations.sqlite"
MAX_INPUT = 1024 * 1024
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
        kept = []
        for group in groups:
            require(isinstance(group, dict) and isinstance(group.get("hooks"), list))
            if previous and group == handler(previous):
                continue
            require("--receive-hook" not in json.dumps(group))
            kept.append(group)
        if new:
            kept.append(handler(new))
        if kept:
            hooks[event] = kept
        else:
            hooks.pop(event, None)
    if not hooks:
        cfg.pop("hooks")
    return path, old, (json.dumps(cfg, indent=2, ensure_ascii=False) + "\n").encode(), new


def handler(cmd):
    return {"hooks": [{"type": "command", "command": cmd, "timeout": 8}]}


def installed(root, client, cmd, *, from_timer=False):
    # A timer runs under a different launcher. Compare the saved handler to the
    # client's actual configuration. The hook itself still checks its exact CLI.
    if not cmd or (not from_timer and cmd != command(root, client)):
        return False
    path = root / CONFIG[client]
    if not path.exists():
        return False
    cfg = json.loads(regular(path).read_bytes(), object_pairs_hook=_unique)
    require(isinstance(cfg, dict) and isinstance(cfg.get("hooks", {}), dict))
    return all(handler(cmd) in cfg.get("hooks", {}).get(kind, []) for kind in (PROMPT, STOP))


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
    require(tracked.returncode == 0 and not tracked.stdout)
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
    if old is None:
        path.parent.mkdir(mode=0o700, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)
    elif old != data:
        replace(path, old, data)


def manage(root, mode, selected, replace):
    os.umask(0o077)
    clients = (selected,) if selected else tuple(CONFIG)
    state = project(root)
    with workspace(state, lock_timeout=3, allow_unbound=mode in ("status", "disable")) as (pub, host):
        bound = check_folder(pub, allow_unbound=mode in ("status", "disable"))
        if mode in ("preview", "enable", "latest"):
            _ready(pub, host)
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
                        prompts, answers = db.execute("SELECT count(question),count(reply) FROM turns "
                                                     "WHERE client=?", (c,)).fetchone()
                        status[c] = dict(configured=installed(root, c, previous[c]),
                                         command_changed=bool(previous[c] and previous[c] != command(root, c)), prompts=prompts,
                                         answers=answers, blocked=not bound or bool(host.publication_blocker()))
                    print(json.dumps(status, sort_keys=True))
                    return
                if mode == "latest":
                    row = db.execute("SELECT chat,asked,question,answered,reply FROM turns "
                                     "WHERE client IN (?,?) AND reply IS NOT NULL ORDER BY answered DESC LIMIT 1",
                                     (clients[0], clients[-1])).fetchone()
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
                        db.executemany("UPDATE turns SET answered='' WHERE client=? AND answered IS NULL",
                                       [(c,) for c in clients])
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
            print("Preview only. Future prompts and final answers will be plaintext in", DB)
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
                    # A previous installation is not evidence that this client approved these hooks.
                    marker = str(db.execute("SELECT coalesce(max(seq),0) FROM turns").fetchone()[0])
                    db.executemany("INSERT OR REPLACE INTO controls VALUES (?,?)",
                                   [("setup-start/" + c, marker) for c in clients])
        except BaseException:
            for path, old, data in reversed(changed):
                if old is None:
                    if regular(path).read_bytes() == data:
                        path.unlink()
                else:
                    replace(path, data, old)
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


def record(db, client, chat, event, epoch, registration, stamp=None):
    """A reply answers every open question of its chat since the last reply.

    An open question has no answer time. An empty answer time closes a row that no
    reply may join: machine text, and messages that became part of an earlier row.
    A question without text is private, and keeps its whole exchange on this computer.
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
        last = db.execute("SELECT question,answered,epoch,turn FROM turns WHERE chat=? ORDER BY seq DESC LIMIT 1",
                          (chat,)).fetchone()
        # The same event can arrive twice. An open row with the same text already holds it.
        if last and body is not None and last[1] is None and last[0] == question and last[2] == epoch and question:
            return
        while turn and db.execute("SELECT 1 FROM turns WHERE chat=? AND turn=?", (chat, turn)).fetchone():
            turn = hashlib.sha256(turn.encode()).hexdigest()  # another message in the same turn
        row = db.execute("INSERT INTO turns(client,chat,turn,asked,question,epoch,answered) VALUES (?,?,?,?,?,?,?)",
                         (client, chat, turn, now, question, epoch, "" if body is None else None))
        if question:
            db.execute("INSERT INTO controls VALUES (?,?)", ("registration/" + str(row.lastrowid), registration))
            if stamp:
                db.execute("INSERT INTO controls VALUES (?,?)", ("auto-start/"+str(row.lastrowid),
                           fingerprint(stamp, client, chat, now, question)))
        return
    waiting = db.execute("SELECT seq,asked,question,epoch FROM turns WHERE chat=? AND answered IS NULL AND seq>"
                         "coalesce((SELECT max(seq) FROM turns WHERE chat=? AND answered>''),0) ORDER BY seq",
                         (chat, chat)).fetchall()
    db.executemany("UPDATE turns SET answered='' WHERE seq=?", [(seq,) for seq, *_ in waiting])
    # A private message keeps its exchange local, also one from before a pause.
    private = any(question is None for _, _, question, _ in waiting)
    waiting = [row for row in waiting if row[3] == epoch]
    if not waiting:
        return
    covered = [] if private or not stamp else [
        row for row in waiting if configured(db, "auto-start/"+str(row[0])) == fingerprint(stamp, client, chat, *row[1:3])]
    # Only questions under the current consent join an exchange that can be sent.
    joined = covered or waiting
    seq, asked = joined[0][:2]
    answer = event.get("last_assistant_message")
    reply = clean(answer) if isinstance(answer, str) else None
    question = None if private else merged([row[1:3] for row in joined])
    # Check the text as it would be sent, and the messages joined without their time lines,
    # so that a label in one message and its value in the next count as one credential.
    if question is None or not (allowed(question) and allowed("\n".join(row[2] for row in joined)) and allowed(reply)):
        db.execute("UPDATE turns SET answered=? WHERE seq=?", (now, seq))
        return
    db.execute("UPDATE turns SET question=?,answered=?,reply=? WHERE seq=?", (question, now, reply, seq))
    if covered:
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


def receive(client, expected):
    """Called only by a project hook. No transcript reads, model calls, stdout context or uploads."""
    os.umask(0o077)
    require(client in CONFIG and re.fullmatch("[0-9a-f]{64}", expected))
    raw = sys.stdin.buffer.read(MAX_INPUT + 1)
    require(len(raw) <= MAX_INPUT)
    event = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    require(isinstance(event, dict) and isinstance(event.get("cwd"), str))
    root = project_root(client, expected, event["cwd"])
    here = Path(__file__).resolve().parent
    require(not (here == root or here in root.parents or root in here.parents))
    kind = event.get("hook_event_name")
    require(kind in (PROMPT, STOP))
    if not event.get("agent_id") and not event.get("agent_type") and not event.get("stop_hook_active"):
        state = project(root)
        chat = session_label(state, client, event.get("session_id"))
        with workspace(state, lock_timeout=3) as (pub, host):
            if pub.control(ENROLLMENT) == "enabled" and not host.publication_blocker():
                with store(root) as db, db:
                    if installed(root, client, configured(db, client)):
                        check_folder(pub)
                        require(configured(db, FOLDER_BINDING) == fingerprint(file_identity(root / DB)))
                        adopt(db, chat, kind == PROMPT)
                        if not leave_out(db, chat, separate_worktree(root, Path(event["cwd"])), kind == PROMPT):
                            record(db, client, chat, event, pub.control("pause-epoch"), enrollment(pub),
                                   automatic_stamp(pub))
    if kind == STOP:
        print("{}")
