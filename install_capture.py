"""Install offline research note capture from a source checkout or the portable ZIP."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
from zipfile import ZipFile
from zoneinfo import ZoneInfoNotFoundError


FILES = ("codex_note.py", "single_user.py", "DRAFTING_RULE.md", "labpilot/__init__.py",
         "labpilot/engine.py", "labpilot/notes.py", "labpilot/render.py", "labpilot/localgit.py")
SHARED = ("github_sender.py", "labpilot/note_transport.py")
FOLDER = ".project-monitor"
MANIFEST = "installed-sha256.json"
SOURCE = None if Path(__file__).name == "__main__.py" else Path(__file__).resolve().parent
if SOURCE and SOURCE.name == "member_setup" and not (SOURCE / "codex_note.py").exists():
    SOURCE = SOURCE.parent  # Project Monitor development layout.
BLOCK = """<!-- project-monitor-capture-v1 -->
## Local research notes

In this project only, the primary research agent should record one concise structured note
when a research investigation reaches a meaningful question, result, failure, correction
or decision. Prioritize the question asked, ideas discussed and what remains open.
Follow `.project-monitor/DRAFTING_RULE.md` before the first save.
Run the helper from the project root. Reuse the latest reference for changes.
Only record the current research turn. Skip setup, routine work, delegated tasks, repeats,
private material and anything the user excludes. Skip if paused or unavailable.
Never search other chats, initialize or resume the workspace, transfer data, start a
background task, send messages or make network calls for logging.
<!-- end-project-monitor-capture-v1 -->
"""


def instructions(root):
    path = root / "AGENTS.md"
    override = root / "AGENTS.override.md"
    if override.is_symlink() or override.exists():
        path = override
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise ValueError("The instruction file must be a regular, unlinked file.")
    current = path.read_bytes() if path.exists() else None
    text = (current or b"").decode("utf-8")
    if "project-monitor-capture-v1" in text or "codex_note.py" in text:
        raise ValueError("Existing capture instructions found. Check the previous installation.")
    return path, current


def payload():
    if SOURCE is None:
        with ZipFile(sys.argv[0]) as bundle:
            files = {name: bundle.read(name) for name in FILES}
    else:
        files = {name: (SOURCE / name).read_bytes() for name in FILES}
    rule = files["DRAFTING_RULE.md"].replace(b"codex_note.py", b".project-monitor/codex_note.py")
    # Keep the working interpreter in the local rule, even outside an activated venv.
    if os.name == "posix":
        rule = rule.replace(b"python3 -I -B", (shlex.quote(sys.executable) + " -I -B").encode())
    files["DRAFTING_RULE.md"] = rule.replace(b"from this folder", b"from the project root")
    return files


def hashes(files):
    values = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    return (json.dumps(values, sort_keys=True, indent=2) + "\n").encode()


def upgrade(target):
    from labpilot.notes import save
    from single_user import workspace

    if target.is_symlink() or not target.is_dir():
        raise ValueError("Expected an installed capture helper.")
    files = payload()
    files[MANIFEST] = hashes(files)
    with workspace(target / ".research-notes") as (pub, _):
        if pub.control("codex-notes-v1") != "enabled":
            raise ValueError("Unknown installation.")
        previous = {}
        for name in files:
            path = target / name
            if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
                raise ValueError("Expected an intact, unlinked installation.")
            previous[name] = path.read_bytes()
        if previous[MANIFEST] != hashes({name: previous[name] for name in FILES}):
            raise ValueError("Local helper edits detected. Nothing replaced.")
        changed = [name for name in files if files[name] != previous[name]]
        if not changed:
            print("Capture helper already up to date.")
            return
        replaced = []
        try:
            for name in changed:
                save(target / name, files[name].decode("utf-8"))
                replaced.append(name)
        except BaseException:
            for name in reversed(replaced):
                save(target / name, previous[name].decode("utf-8"))
            raise
    print("Helper updated. Start a new agent conversation in this project.")


def run(args):
    root = Path.cwd().resolve()
    global_action = args.sender_status or args.send
    if SOURCE is not None:
        if not global_action and (SOURCE == root or SOURCE in root.parents or root in SOURCE.parents):
            raise ValueError("Keep the helper checkout and research project separate.")
        for name in (*FILES, *SHARED):
            path = SOURCE / name
            if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
                raise ValueError(f"Missing or linked source file {name}.")
        sys.path.insert(0, str(SOURCE))
    from labpilot.localgit import offline_only
    if not args.send:
        sys.addaudithook(offline_only)
    if global_action or args.unregister_sender or args.register_sender is not None:
        import github_sender
    if global_action:
        results = github_sender.send_once() if args.send else github_sender.run()
        print(json.dumps(results, sort_keys=True))
        if any(r.get("unavailable") or r.get("unconfirmed") or r.get("blocked") for r in results.values()):
            raise SystemExit(1)
        return
    if root == root.parent or root == Path.home().resolve():
        raise ValueError("Run from a dedicated research project folder.")
    if args.unregister_sender:
        github_sender.unregister(root)
        print("Removed this project's registration. No notes deleted.")
        return
    if args.register_sender is not None:
        with github_sender.registry(create=True) as db:
            github_sender.available(db, args.register_sender, root)
            if args.install:
                install(root, args.project or args.register_sender, True)
            github_sender.register(db, args.register_sender, root, args.include_discussion)
        print("Registered locally. No uploads or schedules started.")
        return
    if args.update:
        return upgrade(root / FOLDER)
    install(root, args.project or "Study1", args.install)


def install(root, label, apply):
    from codex_note import ENROLLMENT, _ready
    from labpilot.notes import slug
    from single_user import _now, workspace

    for name in (FOLDER, ".research-notes", "codex_note.py"):
        if (root / name).is_symlink() or (root / name).exists():
            raise ValueError("Existing capture files found. No new installation.")
    path, original = instructions(root)
    slug(label)
    _now()  # Verify the Indianapolis clock before creating anything.
    git = shutil.which("git", path=os.defpath) or shutil.which("git")
    if not git:
        raise ValueError("Git 2.28 or newer is required.")
    version = subprocess.check_output([git, "--version"], timeout=10)
    match = re.search(rb"git version (\d+)\.(\d+)", version)
    if not match or tuple(map(int, match.groups())) < (2, 28):
        raise ValueError("Git 2.28 or newer is required.")
    print(f"Project folder: {root}\nCreate {FOLDER}/ and append a capture rule to {path.name}.")
    if not apply:
        print("Preview only. Run again with --install to apply.")
        return
    target = root / FOLDER
    target.mkdir(mode=0o700)
    try:
        (target / ".gitignore").write_bytes(b"*\n")
        files = payload()
        for name, data in files.items():
            dest = target / name
            dest.parent.mkdir(exist_ok=True)
            dest.write_bytes(data)
        (target / MANIFEST).write_bytes(hashes(files))
        state = target / ".research-notes"
        with workspace(state, initialize=("Researcher", label)) as (pub, host):
            pub.set_control(ENROLLMENT, "enabled")
        with workspace(state) as (pub, host):
            _ready(pub, host)
        if instructions(root) != (path, original):
            raise ValueError("Project instructions changed during setup.")
        with path.open("xb" if original is None else "ab") as stream:
            stream.write((b"\n\n" if original else b"") + BLOCK.encode("utf-8"))
    except BaseException:
        # Only the private directory created above can be rolled back.
        shutil.rmtree(target)
        raise
    print("Ready for offline notes. Start a new agent conversation in this project.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--install", action="store_true", help="apply the setup in this project")
    mode.add_argument("--update", action="store_true", help="update unmodified helper files in place")
    mode.add_argument("--sender-status", action="store_true", help="offline counts across all registered projects")
    mode.add_argument("--send", action="store_true", help="one GitHub delivery pass with a protected provider pipe")
    mode.add_argument("--unregister-sender", action="store_true", help="stop including this folder in sender runs")
    parser.add_argument("--register-sender", metavar="ID", help="opt this folder into the shared sender, optionally with --install")
    parser.add_argument("--include-discussion", action="store_true",
                        help="also share the question and short idea summary for new investigations")
    parser.add_argument("--project", help="short local label (defaults to sender ID or Study1)")
    args = parser.parse_args()
    if args.register_sender is not None and (args.update or args.unregister_sender or args.sender_status or args.send):
        parser.error("Use --register-sender alone or with --install")
    if args.include_discussion and args.register_sender is None:
        parser.error("--include-discussion requires --register-sender")
    if args.project is not None and not args.install and (args.register_sender is not None or args.send or args.sender_status or args.update or args.unregister_sender):
        parser.error("--project is for installation or preview only")
    try:
        run(args)
    except ZoneInfoNotFoundError:
        parser.exit(1, "Missing time zone data for America/Indiana/Indianapolis.\n")
    except (ValueError, OSError, sqlite3.Error, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
        if args.send or args.sender_status or args.register_sender is not None or args.unregister_sender:
            parser.exit(1, "Sender stopped. Check registration, unique ID and workspace readiness.\n")
        if isinstance(exc, ValueError):
            parser.exit(1, f"Stopped. {exc}\n")
        parser.exit(1, "Setup stopped. Check folder access, Git and SQLite.\n")
