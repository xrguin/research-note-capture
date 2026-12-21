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
from labpilot.notes import CREDENTIAL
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
PRIVATE = re.compile(
    r"(?i)\[private\]|\boff the record\b|\b(?:do not|don['’]t|never) "
    r"(?:save|record|capture|log|archive|upload|share|send)\b|\b(?:secret|token|passphrase|cookie|password)\s*[:=]"
    r"|\b(?:access[_ -]?token|api[_ -]?key|authorization)\s*[:=]|bearer\s+\S+|-----BEGIN|\bgh[pousr]_|\bsk-[a-z0-9_-]{8,}"
    r"|\bxox[baprs]-|\bgithub_pat_|\bFAKE[_-]SECRET\b")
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
            and "\x00" not in body and not CREDENTIAL.search(body) and not PRIVATE.search(body)
            and not NOTICE.match(body))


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


def record(db, client, chat, event, epoch, registration, stamp=None):
    """Codex has turn IDs. Claude pairing uses only the last open prompt within its session."""
    native = event.get("turn_id")
    if client == "codex":
        require(isinstance(native, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", native))
    turn = hashlib.sha256(native.encode()).hexdigest() if client == "codex" else None
    now = datetime.now(timezone.utc).isoformat()
    last = db.execute("SELECT seq,question,answered,epoch FROM turns WHERE chat=? AND "
                      "(? IS NULL OR turn=?) ORDER BY seq DESC LIMIT 1", (chat, turn, turn)).fetchone()
    if event["hook_event_name"] == PROMPT:
        body = event.get("prompt")
        question = body if allowed(body) and not cross_session_prompt(client, body) else None
        if last and (turn or (last[2] is None and last[1] == question and last[3] == epoch)):
            return
        row = db.execute("INSERT INTO turns(client,chat,turn,asked,question,epoch) VALUES (?,?,?,?,?,?)",
                         (client, chat, turn, now, question, epoch))
        if question:
            db.execute("INSERT INTO controls VALUES (?,?)", ("registration/" + str(row.lastrowid), registration))
            if stamp:
                db.execute("INSERT INTO controls VALUES (?,?)", ("auto-start/"+str(row.lastrowid),
                           fingerprint(stamp, client, chat, now, question)))
    elif last and last[2] is None and last[3] == epoch:
        answer = event.get("last_assistant_message")
        reply = answer if last[1] and allowed(answer) else None
        db.execute("UPDATE turns SET answered=?,reply=? WHERE seq=?", (now, reply, last[0]))
        if stamp and reply:
            seq = last[0]
            asked, = db.execute("SELECT asked FROM turns WHERE seq=?", (seq,)).fetchone()
            if configured(db, "auto-start/"+str(seq)) == fingerprint(stamp, client, chat, asked, last[1]):
                seal = fingerprint(stamp, seq, client, chat, asked, last[1], now, reply)
                db.execute("INSERT INTO controls VALUES (?,?)", ("auto-pending/"+stamp+"/"+str(seq), seal))


def receive(root, client, expected):
    """Called only by a project hook. No transcript reads, model calls, stdout context or uploads."""
    os.umask(0o077)
    require(client in CONFIG and expected == pin(root))
    raw = sys.stdin.buffer.read(MAX_INPUT + 1)
    require(len(raw) <= MAX_INPUT)
    event = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    require(isinstance(event, dict) and isinstance(event.get("cwd"), str)
            and os.path.normcase(event["cwd"]) == os.path.normcase(str(root)))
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
                        record(db, client, chat, event, pub.control("pause-epoch"), enrollment(pub),
                               automatic_stamp(pub))
    if kind == STOP:
        print("{}")
