#!/usr/bin/env python3
"""Manage one local author and project. All commands work offline."""
import argparse
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime
import hashlib
import json
import os
import stat
from pathlib import Path
import sqlite3
import subprocess
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from labpilot import notes, render
from labpilot.engine import Publisher, WorkspaceHost
from labpilot.localgit import LocalRepo, offline_only


def _prepare_after_change(host):
    """The entry change already succeeded, even if local preparation must wait."""
    reason = host.publication_blocker()
    if reason:
        print(f"Digest preparation deferred. {reason}.")
        return
    try:
        changed = host.prepare(_now())
    except (ValueError, RuntimeError, OSError, sqlite3.Error, subprocess.SubprocessError) as error:
        raise ValueError(f"Local change saved. Digest preparation stopped. {error}") from error
    if changed:
        print("Prepared locally · " + ", ".join(changed))


def _now():
    return datetime.now(ZoneInfo("America/Indiana/Indianapolis")).isoformat(timespec="seconds")


def record_draft(pub, host, day, entry, now):
    """Import the assigned local file under the caller's workspace lock."""
    status = pub.capture(day, entry, now)
    if status not in ("queued", "unchanged"):
        raise ValueError(f"Draft {status}. No entry recorded.")
    pub.sync(now)
    results = host.collect(pub.repo, now)
    pub.reconcile(host)
    if pub.pending() or any(result != "accepted" for result in results):
        raise ValueError("Local import incomplete. Inspect pending revisions.")
    return bool(results)


def _regular(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError(f"Missing or linked workspace file {path.name}")


FOLDER_BINDING = "local-folder-v1"


def project_state(state):
    return state.name == ".research-notes" and state.parent.name == ".project-monitor"


def file_identity(path):
    """Use filesystem object identity as well as canonical path, including on Windows."""
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError("Linked or noncanonical project path")
    info = path.lstat()
    if (not info.st_ino or stat.S_ISLNK(info.st_mode) or
            getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
        raise ValueError("Cannot verify project path identity")
    return [os.path.normcase(str(path)), info.st_dev, info.st_ino]


def folder_binding(state):
    root = state.parent.parent
    paths = [root, state.parent, state, state / "publisher.sqlite", state / "host.sqlite",
             state / "lock.sqlite", state / "profile.json"]
    return hashlib.sha256(json.dumps([file_identity(path) for path in paths]).encode()).hexdigest()


def check_folder(pub, *, allow_unbound=False):
    if not project_state(pub.root):
        return True
    current = folder_binding(pub.root)
    pinned = pub.control(FOLDER_BINDING)
    if pinned is None and allow_unbound:
        return False
    if pinned != current:
        raise ValueError("Folder identity changed or requires explicit helper update")
    return True


class WorkspaceBusy(sqlite3.OperationalError):
    """Only raised before opening repositories, never after a partial save."""


@contextmanager
def workspace(state, *, initialize=None, lock_timeout=0, allow_unbound=False):
    """Open only an explicit, single-writer, locally owned workspace."""
    state = Path(state).absolute()
    if ".." in state.parts or state.resolve() != state:
        raise ValueError("Use a workspace path without links or traversal")
    profile = state / "profile.json"
    if initialize:
        author, project = map(notes.slug, initialize)
        state.mkdir(mode=0o700, exist_ok=False)
        (state / ".gitignore").write_text("*\n", encoding="utf-8")
        (state / ".lab-notes" / "outbox").mkdir(parents=True)
    else:
        _regular(profile)
        config = json.loads(profile.read_bytes())
        if not isinstance(config, dict) or set(config) != {"author", "project"}:
            raise ValueError("Invalid local profile")
        author, project = notes.slug(config["author"]), notes.slug(config["project"])
        for name in ("lock.sqlite", "publisher.sqlite", "host.sqlite"):
            _regular(state / name)

    with ExitStack() as stack:
        # A separate SQLite lock covers both databases and the two Git indexes.
        # Closing the connection releases it even after an interrupted process.
        lock = stack.enter_context(closing(sqlite3.connect(state / "lock.sqlite", timeout=lock_timeout)))
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            if lock_timeout and (getattr(exc, "sqlite_errorcode", None) == 5
                                 or str(exc) == "database is locked"):
                raise WorkspaceBusy("Workspace busy") from exc
            raise
        submissions = LocalRepo(state / "entries.git", reopen=not initialize)
        digests = LocalRepo(state / "digests.git", reopen=not initialize)
        publisher = stack.enter_context(closing(Publisher(
            state, state / "publisher.sqlite", author, project, submissions)))
        host = stack.enter_context(closing(WorkspaceHost(publisher, digests, lock)))
        if initialize:
            notes.save(profile, json.dumps({"author": author, "project": project}) + "\n")
        if project_state(state):
            if initialize:
                publisher.set_control(FOLDER_BINDING, folder_binding(state))
            check_folder(publisher, allow_unbound=allow_unbound)
        yield publisher, host


def run(args):
    init = (args.author, args.project) if args.command == "init" else None
    state = Path(args.state).absolute()
    if project_state(state) and Path.cwd() != state.parent.parent:
        raise ValueError("Run from the exact research project root")
    with workspace(args.state, initialize=init, allow_unbound=args.command in ("status", "pause")) as (pub, host):
        cmd = args.command
        if cmd == "init" and args.example:
            from labpilot.scenario import draft_path, fixture
            notes.save(draft_path(pub.root, "IR-17"), fixture("daylight"))
        if cmd in ("pause", "resume"):
            pub.pause(cmd == "pause")
            if cmd == "resume":
                _prepare_after_change(host)
        paused = pub.control("paused") == "yes"
        if cmd in ("init", "status", "pause", "resume"):
            print(f"{pub.author} · {pub.project} · offline · {'paused' if paused else 'active'}")
            print(f"{pub.pending()} pending · {pub.root / '.lab-notes' / 'outbox'}")
            return
        if cmd == "prepare":
            for ready in host.prepare(_now(), list_all=args.list_all):
                print(ready)
            return

        day = notes.day_key(args.day)
        if cmd == "log":
            rows = [r for r in host.current() if r["day"] == day]
            if not rows:
                raise ValueError("No current entries for this date")
            print(render.daily_log(rows, max(r["revision"] for r in rows),
                                   max(r["updated"] for r in rows)), end="")
            return

        now = _now()
        if cmd == "preview":
            print(host.preview(day, now, slack=args.slack), end="")
            return
        if cmd == "withdraw":
            key = pub.author, pub.project, day, notes.slug(args.entry)
            if pub.pending_entry(day, args.entry):
                raise ValueError("Retry record for this entry before withdrawing its latest revision")
            host.edit(pub.author, key, args.revision, now, withdraw=True)
            pub.exclude(day, args.entry)
            _prepare_after_change(host)
            print("Withdrawn from current records. Earlier local Git versions remain.")
            return
        if paused and cmd != "read":
            raise ValueError("Workspace paused")
        if cmd == "record":
            slot = day + "/" + notes.slug(args.entry)
            if args.release:
                if pub.control(slot) != "held":
                    raise ValueError("Only held drafts can be released")
                notes.read_draft(pub.root, day, args.entry)
                pub.set_control(slot, "")
            recorded = record_draft(pub, host, day, args.entry, now)
            _prepare_after_change(host)
            print(f"{day} · {args.entry} · {'recorded' if recorded else 'unchanged'}")
            return

        if pub.pending():
            raise ValueError("Resolve pending local entries before using a digest")
        if cmd == "digest":
            host.publish(day, now)
        current = host.read_digest(day)
        if current is None:
            raise ValueError("No local digest for this date")
        if cmd == "read" and args.revision is not None and current[0] != args.revision:
            raise ValueError("Digest revision does not match")
        print(current[2], end="")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=Path(".lab-local"), help="Local workspace directory")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Create a fresh workspace")
    init.add_argument("--author", required=True)
    init.add_argument("--project", required=True)
    init.add_argument("--example", action="store_true", help="Seed one fictional draft")
    for cmd in ("status", "pause", "resume"):
        commands.add_parser(cmd)
    prepare = commands.add_parser("prepare", help="Prepare due previews and print only changed dates")
    prepare.add_argument("--list", dest="list_all", action="store_true",
                         help="Include all dates still awaiting a local digest")
    for cmd, help_text in (
        ("record", "Import one outbox entry, including edits"),
        ("withdraw", "Withdraw an entry by its current private revision"),
        ("log", "Show the current detailed local log"),
        ("preview", "Show a verified local digest preview without saving a revision"),
        ("digest", "Build or refresh the dated digest locally"),
        ("read", "Verify and show a previously built digest"),
    ):
        sub = commands.add_parser(cmd, help=help_text)
        sub.add_argument("day", metavar="YYYY-MM-DD")
        if cmd in ("record", "withdraw"):
            sub.add_argument("entry")
        if cmd == "record":
            sub.add_argument("--release", action="store_true", help="Revalidate a reviewed held draft")
        if cmd == "preview":
            sub.add_argument("--slack", action="store_true", help="Show only the local channel text")
        if cmd in ("read", "withdraw"):
            sub.add_argument("--revision", type=int, required=cmd == "withdraw")
    args = parser.parse_args()
    try:
        run(args)
    except (ValueError, RuntimeError, OSError, sqlite3.Error, ZoneInfoNotFoundError,
            subprocess.SubprocessError) as error:
        parser.exit(1, f"Stopped. {error}\n")


if __name__ == "__main__":
    sys.addaudithook(offline_only)
    main()
