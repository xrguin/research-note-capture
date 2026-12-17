"""Local project history counts only. Run from the registered root with Python 3.9+ -I -B."""
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys

UUID = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
MAX_LINE = 8 * 1024 * 1024
PRIVATE = re.compile(
    r"(?i)\[private\]|\boff the record\b|\b(?:do not|don['’]t|never) "
    r"(?:save|record|capture|log|archive|upload|share|send)\b|\b(?:secret|token|passphrase|cookie|password)\s*[:=]"
    r"|\b(?:access[_ -]?token|api[_ -]?key|authorization)\s*[:=]|bearer\s+\S+|-----BEGIN|\bgh[pousr]_|\bsk-[a-z0-9_-]{8,}"
    r"|\bxox[baprs]-|\bgithub_pat_|\bFAKE[_-]SECRET\b|[\x00-\x08\x0b-\x1f\u202a-\u202e\u2066-\u2069]")
INVALID = (ValueError, TypeError, AttributeError, KeyError, OSError, OverflowError, RecursionError, sqlite3.Error)


def check(condition):
    if not condition:
        raise ValueError("Unavailable")


def offline(event, args):
    if event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn", "os.posix_spawn")) or event == "os.system":
        raise RuntimeError("Offline only")
    if event == "open" and args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
        raise RuntimeError("Read only")


def unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs))
    return result


def instant(value):
    check(isinstance(value, str))
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    check(stamp.tzinfo is not None)
    return stamp.astimezone(timezone.utc)


def private_group(uid, gid, passwd, groups, nss):
    """Conservative local user-private group check. Never query a directory service."""
    sources = {}
    for line in nss.splitlines():
        key, _, value = line.partition("#")[0].partition(":")
        if key.strip() in ("passwd", "group", "initgroups"):
            if key.strip() in sources or value.split() not in (["files"], ["files", "systemd"]):
                return False
            sources[key.strip()] = True
    if not {"passwd", "group"} <= sources.keys() or uid < 1000 or gid < 1000:
        return False
    users = [line.split(":") for line in passwd.splitlines() if line and not line.startswith("#")]
    entries = [line.split(":") for line in groups.splitlines() if line and not line.startswith("#")]
    if any(len(u) != 7 or not u[2].isdigit() or not u[3].isdigit() for u in users):
        return False
    if any(len(g) != 4 or not g[2].isdigit() for g in entries):
        return False
    owners = [u for u in users if int(u[2]) == uid or int(u[3]) == gid]
    if len(owners) != 1 or int(owners[0][2]) != uid or int(owners[0][3]) != gid:
        return False
    name = owners[0][0]
    same = [g for g in entries if g[0] == name or int(g[2]) == gid]
    return (bool(name) and len(same) == 1 and same[0][0] == name and int(same[0][2]) == gid and
            same[0][3] in ("", name) and sum(u[0] == name for u in users) == 1)


def private_group_write(path, s):
    if not sys.platform.startswith("linux") or s.st_gid != os.getgid():
        return False
    try:
        if "system.posix_acl_access" in os.listxattr(path, follow_symlinks=False):
            return False
        return private_group(s.st_uid, s.st_gid, *(Path("/etc", f).read_text(encoding="utf-8")
                             for f in ("passwd", "group", "nsswitch.conf")))
    except (OSError, AttributeError, UnicodeError, ValueError):
        return False


def info(path, folder=False, *, marker_root=None, source=False):
    s = path.lstat()
    check(path.is_absolute() and path.resolve() == path and s.st_uid == os.getuid() and not s.st_mode & 0o002)
    if s.st_mode & 0o020:
        if marker_root is not None:
            # The three integrity-checked markers can inherit umask 0002 under a 0700 root.
            check(marker_root.name == ".project-monitor" and marker_root in path.parents)
            info(marker_root, True)
            check(not marker_root.lstat().st_mode & 0o077)
        else:
            check(source and private_group_write(path, s))
    check(stat.S_ISDIR(s.st_mode) if folder else stat.S_ISREG(s.st_mode) and s.st_nlink == 1)
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns


def query(path, sql, params=(), index=False):
    # Immutable avoids journal recovery and new SQLite sidecars. Ignore a live index WAL
    # only for discovery, flagging incomplete results. Never ignore pending monitor writes.
    before = info(path, source=index)
    check(not os.path.lexists(str(path)+"-journal"))
    check(index or not os.path.lexists(str(path)+"-wal"))
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        rows = db.execute(sql, params).fetchall()
    check(info(path, source=index) == before and not os.path.lexists(str(path)+"-journal"))
    return rows


def scope(root, home, alias):
    check(root not in (home, root.parent))
    base = root / ".project-monitor"
    state = base / ".research-notes"
    registry = home / ".project-monitor-sender"
    for path in (base, state, registry):
        info(path, True)
        check(not path.stat().st_mode & 0o077)
    (account, label, workspace, detail), = query(registry / "registry.sqlite",
        "SELECT id,label,origin,discussion FROM sender CROSS JOIN projects "
        "WHERE alias COLLATE BINARY=? AND root=?", (alias, str(root)))
    check(detail == 1 and all(re.fullmatch("[a-f0-9]{24}", item) for item in (account, workspace)))
    pub = state / "publisher.sqlite"
    saved = dict(query(pub, "SELECT key,value FROM controls WHERE key IN "
        "('scope','github-inbox-v1','github-inbox-v1/registration','paused','codex-notes-v1')"))
    _, project, home_state, repo = json.loads(saved["scope"])
    check((home_state, project, repo) == (str(state), label, str(state / "entries.git")))
    check(saved["github-inbox-v1"] == workspace and saved["codex-notes-v1"] == "enabled")
    check(json.loads(saved["github-inbox-v1/registration"]) == [account, alias, detail])
    check(saved.get("paused", "no") == "no" and not query(pub, "SELECT 1 FROM queue WHERE accepted=0 LIMIT 1"))
    hooks = base / "conversations.sqlite"
    controls = dict(query(hooks, "SELECT key,value FROM controls WHERE key IN ('scope','claude','codex')"))
    check(json.loads(controls["scope"]) == ["local-hooks-v1", str(root)])
    (first,), = query(hooks, "SELECT min(asked) FROM turns")
    return workspace, {c for c in ("claude", "codex") if controls.get(c)}, instant(first) if first else None


def sources(root, home, client):
    if client == "claude":
        folder = home / ".claude/projects" / re.sub("[^a-zA-Z0-9]", "-", str(root))
        for parent in (home / ".claude", folder.parent, folder):
            info(parent, True, source=True)
        return [(p.stem, p) for p in folder.iterdir() if p.suffix == ".jsonl"], False
    folder = home / ".codex"
    info(folder, True, source=True)
    indexes = [p for p in folder.glob("state_*.sqlite") if re.fullmatch(r"state_\d+\.sqlite", p.name)]
    index, = indexes
    # Never walk the global Codex session directories. Request paths for this cwd only.
    found = query(index, "SELECT id,rollout_path FROM threads WHERE cwd COLLATE BINARY=?", (str(root),), index=True)
    wal = Path(str(index)+"-wal")
    return [(i, Path(p)) for i, p in found], wal.exists() and info(wal, source=True)[2] > 0


class LogIssue(ValueError):
    """Only fixed categories may be included in the aggregate report."""
    def __init__(self, category):
        self.category = category
        super().__init__("Log unavailable")


def skip_reason(exc):
    if isinstance(exc, LogIssue):
        return exc.category
    if isinstance(exc, FileNotFoundError):
        return "missing_file"
    if isinstance(exc, OSError):
        return "unreadable"
    return "invalid_or_unsafe"


def codex_file(home, session, path):
    # Only probe names determined by this exact cwd-indexed row. No directory
    # enumeration, recursive search, or fallback from an untrusted existing file.
    base = home / ".codex"
    if not path.is_relative_to(base):
        raise LogIssue("unsupported_path")
    parts = path.relative_to(base).parts
    dated = (len(parts) == 5 and parts[0] == "sessions" and
             all(re.fullmatch(r"[0-9]{2}", x) for x in parts[2:4]) and re.fullmatch(r"[0-9]{4}", parts[1]))
    if not (dated or len(parts) == 2 and parts[0] == "archived_sessions"):
        raise LogIssue("unsupported_path")
    name = path.name
    if not re.fullmatch(r"(?:rollout-(?:[a-zA-Z0-9_.:-]+-)?)?" + re.escape(session) + r"\.jsonl", name):
        raise LogIssue("filename_mismatch")

    def exists(candidate):
        try:
            for parent in reversed(candidate.relative_to(base).parents):
                info(base / parent, True, source=True)
            candidate.lstat()
        except FileNotFoundError:
            return False
        return True  # info() below still verifies the file before opening.

    if exists(path):
        return path
    locations = {base / "archived_sessions"}
    if dated:
        locations.add(path.parent)
    day = re.match(r"rollout-([0-9]{4})-([0-9]{2})-([0-9]{2})T", name)
    if day:
        locations.add(base.joinpath("sessions", *day.groups()))
    names = {name, session+".jsonl", "rollout-"+session+".jsonl"}
    alternatives = [folder / n for folder in locations for n in names
                    if folder / n != path and exists(folder / n)]
    if not alternatives:
        raise LogIssue("missing_file")
    if len(alternatives) != 1:
        raise LogIssue("ambiguous_location")
    return alternatives[0]


def text_issue(body):
    if not isinstance(body, str) or not body.strip():
        return "missing_or_nontext"
    if len(body.encode()) > 128*1024:
        return "oversize"
    if PRIVATE.search(body):
        return "privacy_filter"
    return None


def claude_text(body):
    if isinstance(body, str):
        return body
    if isinstance(body, list) and all(isinstance(b, dict) and b.get("type") == "text" for b in body):
        return "\n".join(b["text"] for b in body)
    return None


def codex_source(meta):
    """Classify only fixed metadata categories. Never echo arbitrary originators."""
    source, thread = meta.get("source"), meta.get("thread_source")
    if (thread == "subagent" or isinstance(source, dict) and "subagent" in source
            or isinstance(source, str) and (source == "subagent" or source.startswith("subagent_"))
            or any(meta.get(k) is not None for k in ("agent_role", "agent_type", "agent_nickname"))
            or meta.get("agent_path") not in (None, "/root")):
        raise LogIssue("subagent")
    if (meta.get("attached_thread") or any(meta.get(k) is not None for k in
            ("forked_from_id", "forked_from_ordinal_exclusive", "history_base"))):
        raise LogIssue("forked_session")
    if meta.get("parent_thread_id") is not None:
        raise LogIssue("parent_thread")
    if meta.get("session_id", meta["id"]) != meta["id"]:
        raise LogIssue("identity_mismatch")
    if thread not in (None, "user") or isinstance(source, dict) and "internal" in source:
        raise LogIssue("non_user_thread")
    if source in ("cli", "vscode", "exec", "appServer"):
        return
    # An app-server tag on its own can also refer to a third-party client.
    # Require the desktop originator AND an explicit user thread for alternatives.
    if isinstance(source, dict) and set(source) == {"custom"}:
        source = source["custom"]
    if (thread == "user" and meta.get("originator") == "Codex Desktop" and
            source in ("mcp", "appserver", "app_server", "app-server", "desktop", "appServer")):
        return
    raise LogIssue("unknown_source")


def events(stream, client, session, root, counts, *, include_text=False):
    def message(kind, record, body, issue=None):
        issue = issue or text_issue(body)
        return kind, instant(record["timestamp"]), (body if include_text else True) if not issue else False, issue

    lineage = set()
    meta, turn, seen = False, None, set()
    final, prompted = None, False
    while True:
        line = stream.readline(MAX_LINE + 1)
        if not line:
            break
        check(len(line) <= MAX_LINE)
        record = json.loads(line, object_pairs_hook=unique)
        check(isinstance(record, dict))
        kind = record.get("type")
        if client == "claude":
            if any(record.get(k) for k in ("parentSessionId", "forkedFrom", "sourceSessionId")):
                raise LogIssue("forked_session")
            dialog = kind in ("user", "assistant")
            uid = record.get("uuid")
            if dialog and uid:
                check(isinstance(uid, str) and uid not in seen)
                seen.add(uid)
            # Agent, other-folder and other-session rows must never contribute
            # text or serve as a bridge between a prompt and a later answer.
            issue = None
            if record.get("isSidechain") or record.get("agentId"):
                issue = "subagent"
            elif record.get("sessionId", None if dialog else session) != session:
                issue = "other_session"
            elif record.get("cwd", None if dialog else root) != root:
                issue = "other_folder"
            if issue:
                counts["ignored_"+issue] += 1
                counts["mixed"] += int(dialog)
                lineage.clear()
                yield "break", None, False, None
                continue
            if not dialog:
                continue
            meta = True
            msg = record["message"]
            check(msg["role"] == kind)
            body = msg["content"]
            tool_result = (kind == "user" and isinstance(body, list) and body and
                           all(b.get("type") == "tool_result" for b in body))
            if kind == "user" and not tool_result:
                lineage = {uid} if uid else set()
                text = claude_text(body)
                synthetic = (record.get("isMeta") or record.get("isCompactSummary") or record.get("toolUseResult")
                             or record.get("isSynthetic") or record.get("isToolResult")
                             or (text or "").lstrip().startswith(("<local-command-", "<command-name>", "<system-reminder>")))
                yield message("ask", record, text, "synthetic" if synthetic else None)
                continue
            parent = record.get("parentUuid")
            linked = bool(uid and parent and parent in lineage)
            if parent and lineage and parent not in lineage:
                counts["ignored_parent_mismatch"] += 1
                lineage.clear()
                yield "break", None, False, None
                continue
            if linked:
                lineage.add(uid)
            if tool_result:
                continue
            if msg.get("stop_reason") == "end_turn":
                if isinstance(body, list):
                    body = [b for b in body if b.get("type") not in ("thinking", "redacted_thinking")]
                synthetic = record.get("isApiErrorMessage") or record.get("isMeta") or record.get("isSynthetic")
                yield message("answer" if linked else "unlinked", record, claude_text(body),
                              "synthetic" if synthetic else None)
                lineage.clear()
            elif msg.get("stop_reason") not in (None, "tool_use"):
                lineage.clear()
                yield "break", None, False, None
        else:
            if record.get("cwd", root) != root:
                raise LogIssue("folder_mismatch")
            payload = record.get("payload")
            if kind == "session_meta":
                if meta or payload["id"] != session or payload["cwd"] != root:
                    raise LogIssue("identity_mismatch")
                codex_source(payload)
                meta = True
                continue
            check(meta)
            if isinstance(payload, dict) and payload.get("cwd", root) != root:
                raise LogIssue("folder_mismatch")
            if turn and kind in ("response_item", "event_msg") and payload.get("phase") == "final_answer":
                is_message = kind == "response_item" and payload.get("type") == "message" and payload.get("role") == "assistant"
                is_event = kind == "event_msg" and payload.get("type") == "agent_message"
                if is_message or is_event:
                    check(prompted and payload.get("turn_id", turn) == turn)
                    if is_message:
                        blocks = payload.get("content")
                        check(isinstance(blocks, list))
                        candidate = ("\n".join(b["text"] for b in blocks)
                                     if all(b.get("type") == "output_text" for b in blocks) else False)
                    else:
                        candidate = payload.get("message")
                    candidate = candidate if isinstance(candidate, str) else False
                    if final is not None and candidate != final:
                        raise LogIssue("conflicting_final")
                    final = candidate
            if kind != "event_msg":
                continue
            event = payload["type"]
            if event == "task_started":
                turn = payload["turn_id"]
                check(isinstance(turn, str) and turn and turn not in seen)
                seen.add(turn)
                final, prompted = None, False
                yield "break", None, False, None
            elif event == "turn_aborted":
                turn = None
                yield "break", None, False, None
            elif event == "user_message":
                check(turn and payload.get("turn_id", turn) == turn)
                check(not prompted)
                final, prompted = None, True
                yield message("ask", record, payload.get("message"))
            elif event == "task_complete":
                check(turn and payload["turn_id"] == turn)
                turn = None
                answer = payload.get("last_agent_message")
                if answer is None:
                    answer = final
                problem = "conflicting_final" if final is not None and answer != final else None
                yield message("answer", record, answer, problem or (None if answer else "missing_final"))
    if not meta:
        raise LogIssue("no_matching_session")


def scan(client, session, path, root, home, first, *, collect=None):
    check(UUID.fullmatch(session))
    result = Counter(sessions=1)
    if client == "codex":
        original = path
        path = codex_file(home, session, original)
        result["recovered_files"] = int(original != path)
    before = info(path, source=True)
    pending, selected = None, []
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        entry = os.fstat(stream.fileno())
        check((entry.st_dev, entry.st_ino) == before[:2])
        collected_bytes = 0
        unlinked = Counter()
        for event, stamp, valid, reason in events(stream, client, session, str(root), result,
                                                  include_text=collect is not None):
            if event in ("answer","unlinked") and pending:
                asked, ok, ask_issue = pending
                check(asked <= stamp)
                tally = unlinked if event == "unlinked" else result
                if valid and ok:
                    tally["complete_pairs"] += 1
                    if first and stamp < first:
                        tally["before_first_hook"] += 1
                        if collect is not None:
                            collected_bytes += len(ok.encode()) + len(valid.encode())
                            check(collected_bytes <= 128*1024*1024 and len(selected) < 10000)
                            selected.append((event,(asked, stamp, ok, valid)))
                    elif first:
                        tally["at_or_after_cutoff"] += 1
                else:
                    tally["excluded_pairs"] += 1
                    tally["filter_"+(ask_issue or reason or "unsupported")] += 1
                pending = None
            elif event in ("ask", "break"):
                if pending:
                    result["incomplete"] += 1
                pending = (stamp, valid, reason) if event == "ask" else None
    check(before == info(path, source=True))
    if pending:
        result["incomplete"] += 1
    # Mixed dialogue requires a matching parent chain even for turns that
    # appeared before the first foreign record. Unlinked pairs stay private.
    if result["mixed"]:
        if not result["complete_pairs"] and not result["excluded_pairs"]:
            raise LogIssue("mixed_without_linked_pair")
        result["unlinked_pairs"] += unlinked["complete_pairs"] + unlinked["excluded_pairs"]
    else:
        result.update(unlinked)
    if collect is not None:
        collect.extend(row for event,row in selected if event != "unlinked" or not result["mixed"])
    return result


def preview(root, home, alias):
    initial = scope(root, home, alias)
    _, clients, first = initial
    result = {}
    for client in ("claude", "codex"):
        if client not in clients:
            result[client] = {"status": "hooks_disabled"}
            continue
        try:
            files, partial = sources(root, home, client)
        except INVALID:
            result[client] = {"status": "source_unavailable"}
            continue
        counts, seen, skips = Counter(), set(), Counter()
        for session, path in files:
            try:
                check(session not in seen)
                seen.add(session)
                counts.update(scan(client, session, path, root, home, first))
            except INVALID as exc:
                skips[skip_reason(exc)] += 1
                counts["skipped_files"] += 1
        status = "partial" if partial or counts["skipped_files"] or any(k.startswith("ignored_") for k in counts) else "ok" if files else "no_matching_files"
        result[client] = dict(status=status, sessions=counts["sessions"], complete_pairs=counts["complete_pairs"],
                             before_first_hook=counts["before_first_hook"] if first else None,
                             excluded_pairs=counts["excluded_pairs"], incomplete=counts["incomplete"],
                             skipped_files=counts["skipped_files"])
        if skips:
            result[client]["skip_reasons"] = dict(skips)
        if client == "codex" and partial:
            result[client]["index_wal_unread"] = True
    check(scope(root, home, alias) == initial)
    return result


if __name__ == "__main__":
    if (len(sys.argv) != 4 or sys.argv[1:3] != ["--counts-only", "--project"]
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}", sys.argv[3])
            or not sys.flags.isolated or not sys.dont_write_bytecode):
        sys.exit("Use python3 -I -B history_preview.py --counts-only --project ID from the registered project root.")
    sys.addaudithook(offline)
    try:
        print(json.dumps(preview(Path.cwd(), Path.home(), sys.argv[3]), sort_keys=True))
    except (Exception, KeyboardInterrupt):
        sys.exit("Preview stopped. Check the registered folder, sharing status and local databases. No data sent.")
