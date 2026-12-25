"""Install offline research note capture from a source checkout or the portable ZIP."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
from zipfile import ZipFile
from zoneinfo import ZoneInfoNotFoundError


FILES = ("codex_note.py", "single_user.py", "DRAFTING_RULE.md", "labpilot/__init__.py",
         "labpilot/engine.py", "labpilot/notes.py", "labpilot/render.py", "labpilot/localgit.py")
SHARED = ("github_sender.py", "relay_sender.py", "labpilot/note_transport.py", "conversation_hooks.py",
          "chat_extras.py", "desktop_support.py", "agy_hooks.py")
FOLDER = ".project-monitor"
MANIFEST = "installed-sha256.json"
SOURCE = None if Path(__file__).name == "__main__.py" else Path(__file__).resolve().parent
if SOURCE and SOURCE.name == "member_setup" and not (SOURCE / "codex_note.py").exists():
    SOURCE = SOURCE.parent  # Project Monitor development layout.
V1 = """<!-- project-monitor-capture-v1 -->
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
EARLY_V1 = V1.replace("primary research agent", "primary Codex agent").replace(
    " Prioritize the question asked, ideas discussed and what remains open.\nFollow", " Follow")
V2 = """<!-- project-monitor-capture-v2 -->
## Local research notes

Before finishing each substantive turn, the primary research agent checks for a new
question, explanation, alternative, decision, failure, correction or change of direction.
Include scientific work and research pipeline design, implementation and debugging.
Capture useful discussion even without a result. Keep the question and what remains open.
Follow `.project-monitor/DRAFTING_RULE.md` in this project before saving. Use the
current turn only, a stable local --chat label for this conversation and its own latest
reference for follow-ups. Save at most once per changed investigation per turn.
Skip read-only, diagnostic-only, private, routine, repeated, delegated and excluded work.
Skip if paused or unavailable. Report a missed save briefly without exposing note text.
Never search chats, initialize or resume capture, transfer notes, start background jobs,
contact services or invoke another model for logging.
<!-- end-project-monitor-capture-v2 -->
"""
V3 = """<!-- project-monitor-capture-v3 -->
## Local research notes

Before finishing each substantive turn, the primary research agent checks for a new
question, explanation, alternative, decision, failure, correction or change of direction.
Include scientific work and research pipeline design, implementation and debugging.
Capture useful discussion even without a result. Keep the question and what remains open.
Follow `.project-monitor/DRAFTING_RULE.md` in this project before saving. Use only
the current turn and this conversation's latest reference for follow-ups. Save at most
once per changed investigation per turn.
New chats start automatically. Use --auto-chat claude in Claude Code or --auto-chat codex
in Codex for status and saves. Never copy a label or reference from a parent chat.
Keep a known manual --chat label only for its original investigation.
Skip read-only, diagnostic-only, private, routine, repeated, delegated and excluded work.
Skip if paused or unavailable. Report a missed save briefly without exposing note text.
Never search chats, initialize or resume capture, transfer notes, start background jobs,
contact services or invoke another model for logging.
<!-- end-project-monitor-capture-v3 -->
"""
BLOCK = """<!-- project-monitor-capture-v4 -->
## Local research notes

Approved hooks are the primary record of prompts and replies. Skip summaries for
ordinary questions, explanations, comparisons and progress. The primary research agent
writes a short note only for a significant finding, decision, correction, change of
direction, consequential failure or new evidence that changes the work. This applies
to science and pipeline work even when hooks are off. Never duplicate the chat.
Only at a milestone, follow `.project-monitor/DRAFTING_RULE.md` before saving.
Use --auto-chat claude or --auto-chat codex and this conversation's own reference.
Skip private, excluded, read-only, setup, delegated, paused or unavailable work.
Never enable capture, search chats, backfill, attach files, send data, schedule work
or invoke another model for logging.
<!-- end-project-monitor-capture-v4 -->
"""
CLAUDE_V3 = b"""# Local research notes

Once per substantive turn, follow the Local research notes block in the project root's
AGENTS.override.md if present, otherwise AGENTS.md, and .project-monitor/DRAFTING_RULE.md.
Use --auto-chat claude. If the same instructions are already loaded, apply them once.
Only the primary agent records. Skip private, excluded, read-only and setup turns.
Do not read other conversations, backfill, send notes or change settings.
"""
CLAUDE_RULE = b"""# Local research notes

Follow the Local research notes block in AGENTS.override.md if present, otherwise
AGENTS.md. Approved hooks are the primary record. Only at an important milestone,
follow .project-monitor/DRAFTING_RULE.md and use --auto-chat claude once.
Never backfill, attach files, send data or change settings for logging.
"""


def claude_rule(root):
    """Optional narrow local rule. Never rewrite personal or project CLAUDE.md files."""
    path = root / ".claude/rules/project-monitor.md"
    for folder in (path.parent.parent, path.parent):
        if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
            raise ValueError("Expected unlinked Claude rules directories.")
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1
                                               or path.read_bytes() not in (CLAUDE_RULE, CLAUDE_V3))):
        raise ValueError("Existing Claude capture rule is customized or linked. Review manually.")
    return None if path.exists() else path


def create_claude_rule(root):
    path = claude_rule(root)
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(CLAUDE_RULE)


def instructions(root):
    path = root / "AGENTS.md"
    override = root / "AGENTS.override.md"
    if override.is_symlink() or override.exists():
        path = override
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise ValueError("The instruction file must be a regular, unlinked file.")
    current = path.read_bytes() if path.exists() else None
    text = (current or b"").decode("utf-8")
    # A clone carries the rule but intentionally omits all private state. Reuse
    # only the unmodified current block. Do not silently upgrade a different one.
    if path == override:
        regular = root / "AGENTS.md"
        if regular.is_symlink() or (regular.exists() and
                (not regular.is_file() or b"project-monitor-capture-" in regular.read_bytes())):
            raise ValueError("Shadowed capture rule. Review AGENTS.md and AGENTS.override.md.")
    if "project-monitor-capture-" in text:
        active, before, after = rule_update(root)
        if active != path or before != current or before != after:
            raise ValueError("Existing capture rule differs from this version. Review before installing.")
    if "codex_note.py" in text:
        raise ValueError("Existing custom capture instructions found. Review before installing.")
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
    elif os.name == "nt":
        shell = ("& '" + sys.executable.replace("'", "''") + "' -I -B").encode()
        rule = rule.replace(b"python3 -I -B", shell)
    files["DRAFTING_RULE.md"] = rule.replace(b"from this folder", b"from the project root")
    return files


def hashes(files):
    values = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    return (json.dumps(values, sort_keys=True, indent=2) + "\n").encode()


def rule_update(root):
    """Change only a single known installer block in the active instruction file."""
    regular, override = root / "AGENTS.md", root / "AGENTS.override.md"
    active = override if override.exists() else regular
    for path in (regular, override):
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
            raise ValueError("Expected regular, unlinked project instructions.")
    marker = b"project-monitor-capture-"
    if active == override and regular.exists() and marker in regular.read_bytes():
        raise ValueError("A capture rule exists outside the active instruction file. Review manually.")
    if not active.exists():
        raise ValueError("Missing capture instructions. Review manually.")
    original = active.read_bytes()
    if original.count(marker) == 2:
        for block in (BLOCK, V3, V2, V1, EARLY_V1):
            for newline in (b"\n", b"\r\n"):
                old = block.rstrip("\n").encode().replace(b"\n", newline)
                before, match, after = original.partition(old)
                if (match and (not before or before.endswith(b"\n"))
                        and (not after or after.startswith((b"\n", b"\r\n")))):
                    new = BLOCK.rstrip("\n").encode().replace(b"\n", newline)
                    return active, original, before + new + after
    raise ValueError("Missing, edited or duplicate capture rule. Review manually. No files replaced.")


def replace_checked(path, expected, data):
    """Stage a replacement beside the target and retain its existing access mode."""
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.resolve() != path:
        raise ValueError("Expected a regular unlinked file.")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    # Windows neither replaces nor deletes a read-only file: the mark is taken off for this moment.
    locked = os.name == "nt" and not info.st_mode & stat.S_IWRITE
    try:
        if not locked:
            temp.chmod(stat.S_IMODE(info.st_mode) & 0o777)
        current = path.lstat()
        if (not os.path.samestat(current, info) or current.st_nlink != 1
                or path.resolve() != path or path.read_bytes() != expected):
            raise ValueError("Project files changed during update.")
        if locked:
            path.chmod(stat.S_IWRITE)
        try:
            os.replace(temp, path)
        finally:
            if locked:
                path.chmod(stat.S_IREAD)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def upgrade_workspace(target):
    from single_user import check_folder, workspace
    import github_sender

    state = target / ".research-notes"
    with workspace(state, allow_unbound=True) as (pub, _):
        if check_folder(pub, allow_unbound=True):
            yield pub, False
            return
    # Preserve registry-before-workspace lock ordering for legacy verification.
    with github_sender.registry() as db, workspace(state, allow_unbound=True) as (pub, _):
        legacy = not check_folder(pub, allow_unbound=True)
        if legacy:
            github_sender.verify_legacy_folder(db, target.parent, pub)
        yield pub, legacy


def upgrade(target, *, preview=False, claude=False):
    from single_user import FOLDER_BINDING, folder_binding

    if target.is_symlink() or not target.is_dir():
        raise ValueError("Expected an installed capture helper.")
    files = payload()
    files[MANIFEST] = hashes(files)
    with upgrade_workspace(target) as (pub, legacy):
        original_binding = folder_binding(pub.root)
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
        path, old, new = rule_update(target.parent)
        changes = [(target / name, previous[name], data) for name, data in files.items()
                   if data != previous[name]]
        if old != new:
            changes.append((path, old, new))
        extra = claude_rule(target.parent) if claude else None
        if claude and extra is None:
            existing = target.parent / ".claude/rules/project-monitor.md"
            if existing.read_bytes() == CLAUDE_V3:
                changes.append((existing, CLAUDE_V3, CLAUDE_RULE))
        if not changes and not extra and not legacy:
            print("Capture helper already up to date.")
            return
        for dest, _, _ in changes:
            print("Update:", dest.relative_to(target.parent))
        if extra:
            print("Create:", extra.relative_to(target.parent))
        if legacy:
            print("Bind legacy helper to the current folder. Existing local grants and pauses retained.")
        if preview:
            print("Preview only. No changes applied.")
            return
        replaced = []
        extra_created = False
        try:
            for dest, before, after in changes:
                replace_checked(dest, before, after)
                replaced.append((dest, before, after))
            if extra:
                create_claude_rule(target.parent)
                extra_created = True
            if legacy:
                import conversation_hooks
                history = target.parent / conversation_hooks.DB
                if history.exists() or history.is_symlink():
                    with conversation_hooks.store(target.parent, bind_existing=True):
                        pass
                if folder_binding(pub.root) != original_binding:
                    raise ValueError("Folder identity changed during update")
                pub.set_control(FOLDER_BINDING, original_binding)
            if extra_created:
                pub.set_control("desktop/created-claude","yes")
        except BaseException:
            if (extra_created and not extra.is_symlink() and extra.is_file() and
                    extra.read_bytes() == CLAUDE_RULE):
                extra.unlink()
            for dest, before, after in reversed(replaced):
                replace_checked(dest, after, before)
            raise
    print("Helper updated. Reload project instructions in each active conversation.")


def is_relay_command(args):
    return (args.send_relay or args.relay_settings or args.enroll_relay is not None or
            args.pair_relay is not None or args.connect_project is not None or
            args.allow_future_discussion is not None or args.follow_chat_settings is not None)


def run(args):
    root = Path.cwd().resolve()
    relay = is_relay_command(args)
    global_action = args.sender_status or args.send or relay
    if SOURCE is not None:
        # A hook finds its project from its own pin. The working directory can be anywhere.
        if not global_action and not args.receive_hook and (
                SOURCE == root or SOURCE in root.parents or root in SOURCE.parents):
            raise ValueError("Keep the helper checkout and research project separate.")
        for name in (*FILES, *SHARED):
            path = SOURCE / name
            if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
                raise ValueError(f"Missing or linked source file {name}.")
        sys.path.insert(0, str(SOURCE))
    from labpilot.localgit import offline_only
    if not (args.send or relay):
        sys.addaudithook(offline_only)
    if args.attach_to_chat is not None:
        import chat_extras
        return chat_extras.review(root, args.attach_to_chat)
    if args.auto_archive is not None:
        import relay_sender
        return relay_sender.automatic_consent(root, args.auto_archive)
    if args.archive_exchange is not None:
        import relay_sender
        return relay_sender.review_exchange(root, args.archive_exchange)
    if args.hooks or args.receive_hook:
        import conversation_hooks
        if args.receive_hook:
            return conversation_hooks.receive(*args.receive_hook)
        if args.hooks in ("preview", "enable"):
            name = "labpilot/engine.py"
            if conversation_hooks.regular(root / FOLDER / name).read_bytes() != payload()[name]:
                raise SystemExit("Review --preview-update and update the installed pause guard first.")
        return conversation_hooks.manage(root, args.hooks, args.hook_client, replace_checked)
    if global_action or args.unregister_sender or args.register_sender is not None or args.sharing:
        import github_sender
    if global_action:
        if relay:
            import relay_sender
            if args.allow_future_discussion is not None:
                return relay_sender.allow_future_discussion(root, args.allow_future_discussion)
            if args.follow_chat_settings is not None:
                return relay_sender.follow_chat_settings(root, *args.follow_chat_settings)
            if args.connect_project is not None:
                relay_sender.connect_project(root, args.connect_project, join_timer=args.join_timer,
                                             match_github=args.match_github,
                                             setup_discussion=args.setup_future_discussion,
                                             setup_basic=args.setup_basic_only,
                                             ensure_sender=args.ensure_sender)
                return
            if args.pair_relay is not None or args.enroll_relay is not None:
                if args.pair_relay is not None:
                    relay_sender.pair(args.pair_relay)
                else:
                    relay_sender.enroll(args.enroll_relay)
                print("Relay enrollment verified. No notes sent.")
                return
            results = relay_sender.send_once(settings_only=args.relay_settings)
        else:
            results = github_sender.send_once() if args.send else github_sender.run()
        print(json.dumps(results, sort_keys=True))
        if any(r.get("unavailable") or r.get("unconfirmed") or r.get("blocked") for r in results.values()):
            raise SystemExit(1)
        return
    if root == root.parent or root == Path.home().resolve():
        raise ValueError("Run from a dedicated research project folder.")
    if args.sharing:
        result = github_sender.sharing(root, args.sharing, args.include_pending)
        print(json.dumps(result, sort_keys=True))
        if result.get("approval_required"):
            print("Sharing stays stopped. Review pending notes privately. Only with approval use "
                  "--resume-sharing --include-pending.", file=sys.stderr)
            raise SystemExit(1)
        return
    if args.unregister_sender:
        github_sender.unregister(root)
        print("Removed this project's registration. No notes deleted.")
        return
    if args.register_sender is not None:
        with github_sender.registry(create=True) as db:
            github_sender.available(db, args.register_sender, root)
            if args.install:
                install(root, args.project or args.register_sender, True, claude=args.claude)
            github_sender.register(db, args.register_sender, root, args.include_discussion)
        print("Registered locally. No uploads or schedules started.")
        return
    if args.update or args.preview_update:
        return upgrade(root / FOLDER, preview=args.preview_update, claude=args.claude)
    install(root, args.project or "Study1", args.install, claude=args.claude)


def install(root, label, apply, *, claude=False):
    from codex_note import ENROLLMENT, _ready
    from labpilot.notes import slug
    from single_user import _now, workspace

    for name in (FOLDER, ".research-notes", "codex_note.py"):
        if (root / name).is_symlink() or (root / name).exists():
            raise ValueError("Existing capture files found. No new installation.")
    path, original = instructions(root)
    extra = claude_rule(root) if claude else None
    slug(label)
    _now()  # Verify the Indianapolis clock before creating anything.
    from labpilot.localgit import git_executable, no_console
    git = git_executable()
    if not git:
        raise ValueError("Git 2.28 or newer is required.")
    # Use the same explicit working directory as the other offline Git
    # calls. On newer POSIX Python, an implicit cwd can also invoke
    # os.posix_spawn, which remains forbidden by the offline audit hook.
    version = subprocess.check_output([git, "--version"], executable=git, cwd=root, timeout=10, **no_console())
    match = re.search(rb"git version (\d+)\.(\d+)", version)
    if not match or tuple(map(int, match.groups())) < (2, 28):
        raise ValueError("Git 2.28 or newer is required.")
    reuse = b"project-monitor-capture-" in (original or b"")
    action = "reuse the exact current rule in" if reuse else "append a capture rule to"
    print(f"Project folder: {root}\nCreate {FOLDER}/ and {action} {path.name}.")
    if os.name == "nt" and sys.version_info < (3, 13):
        raise ValueError("Use Python 3.13+ on Windows for a private capture folder.")
    if os.name == "nt":
        try:
            import win32security
        except ImportError:
            raise ValueError("Install pywin32 in this Python for Windows permission checks.") from None
    if extra:
        print("Create:", extra.relative_to(root))
    if not apply:
        print("Preview only. Run again with --install to apply.")
        return
    target = root / FOLDER
    target.mkdir(mode=0o700)
    try:
        if os.name == "nt":
            from desktop_support import check_owner
            if not check_owner(target, private=True):
                raise ValueError("Windows private folder permissions could not be verified.")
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
            pub.set_control("desktop/preexisting-rule", "yes" if reuse else "no")
            pub.set_control("desktop/created-claude", "yes" if extra else "no")
        with workspace(state) as (pub, host):
            _ready(pub, host)
        if instructions(root) != (path, original):
            raise ValueError("Project instructions changed during setup.")
        if not reuse:
            with path.open("xb" if original is None else "ab") as stream:
                stream.write((b"\n\n" if original else b"") + BLOCK.encode("utf-8"))
        if extra:
            try:
                create_claude_rule(root)
            except BaseException:
                expected = (original or b"") + (b"\n\n" if original else b"") + BLOCK.encode()
                if reuse:
                    raise
                if original is None:
                    if not path.is_symlink() and path.read_bytes() == expected:
                        path.unlink()
                else:
                    replace_checked(path, expected, original)
                raise
    except BaseException:
        # Only the private directory created above can be rolled back.
        shutil.rmtree(target)
        raise
    print("Ready for offline notes. Start a new agent conversation in this project.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--install", action="store_true", help="apply the setup in this project")
    mode.add_argument("--preview-update", action="store_true", help="check the update and list affected files")
    mode.add_argument("--update", action="store_true", help="update intact helper files and the managed rule")
    mode.add_argument("--hooks", choices=("preview", "enable", "status", "latest", "disable"),
                      help="manage optional, project-local recording of submitted prompts and replies")
    mode.add_argument("--receive-hook", nargs=2, help=argparse.SUPPRESS)
    mode.add_argument("--attach-to-chat", choices=("status", "cancel"),
                      help="check or cancel a figure that version 23 queued. Figures stay on this computer")
    mode.add_argument("--archive-exchange", metavar="APP|latest|NUMBER|status|cancel",
                      help="privately review one hook exchange for a future delivery, or check/cancel it")
    mode.add_argument("--auto-archive", choices=("enable","disable","status"),
                      help="manage local consent for future automatic exchanges in this paired folder")
    parser.add_argument("--hook-client", metavar="APPS", help="limit --hooks to these of claude,codex,antigravity")
    mode.add_argument("--sender-status", action="store_true", help="offline counts across all registered projects")
    mode.add_argument("--stop-sharing", dest="sharing", action="store_const", const="stop",
                      help="stop this folder's uploads locally, keeping capture and registration")
    mode.add_argument("--sharing-status", dest="sharing", action="store_const", const="status",
                      help="show this folder's local sharing and recording switches offline")
    mode.add_argument("--resume-sharing", dest="sharing", action="store_const", const="resume",
                      help="allow future sends for this folder, subject to all other controls")
    parser.add_argument("--include-pending", action="store_true",
                        help="explicitly allow currently pending changes when resuming sharing")
    mode.add_argument("--send", action="store_true", help="one GitHub delivery pass with a protected provider pipe")
    mode.add_argument("--enroll-relay", metavar="HTTPS_ORIGIN", help="pair this sender with a trusted relay, no notes")
    mode.add_argument("--allow-future-discussion", metavar="HTTPS_ORIGIN",
                      help="confirm in a private terminal to allow detailed summaries for new investigations in this folder")
    mode.add_argument("--follow-chat-settings", nargs=3, metavar=("HTTPS_ORIGIN", "PROJECT_ID", "CLIENTS"),
                      help="consent for this folder to automatically share future chats when allowed by the site")
    mode.add_argument("--connect-project", metavar="HTTPS_ORIGIN",
                      help="link only this registration, pairing once with dashboard approval if needed")
    parser.add_argument("--setup-future-discussion", metavar="PROJECT_ID",
                        help="with --connect-project, apply the researcher's explicit Setup consent for "
                             "new discussion summaries in this exact folder and project")
    parser.add_argument("--setup-basic-only", metavar="PROJECT_ID",
                        help="on macOS, authorize one basic-summary sender for this registered folder")
    parser.add_argument("--match-github", action="store_true",
                        help="with --connect-project, share a GitHub origin fingerprint for grouping suggestions")
    parser.add_argument("--join-timer", action="store_true",
                        help="with --connect-project, join this login's sender and start new routes with hourly summaries")
    parser.add_argument("--ensure-sender", action="store_true",
                        help="during dashboard Setup, install and enable the user sender or verify the existing one")
    mode.add_argument("--pair-relay", metavar="HTTPS_ORIGIN", help="request first pairing by fingerprint in a private terminal")
    mode.add_argument("--relay-settings", action="store_true", help="check in and show settings without sending notes")
    mode.add_argument("--send-relay", action="store_true", help="one upload pass using the paired relay")
    mode.add_argument("--unregister-sender", action="store_true", help="stop including this folder in sender runs")
    parser.add_argument("--register-sender", metavar="ID", help="opt this folder into the shared sender, optionally with --install")
    parser.add_argument("--include-discussion", action="store_true",
                        help="also share the question and short idea summary for new investigations")
    parser.add_argument("--project", help="short local label (defaults to sender ID or Study1)")
    parser.add_argument("--claude", action="store_true", help="also install a project-local Claude Code rule")
    args = parser.parse_args()
    if args.setup_future_discussion is not None and args.connect_project is None:
        parser.error("--setup-future-discussion requires --connect-project")
    if args.match_github and args.connect_project is None:
        parser.error("--match-github requires --connect-project")
    if args.join_timer and args.connect_project is None:
        parser.error("--join-timer requires --connect-project")
    if args.setup_basic_only is not None and (sys.platform != "darwin" or args.connect_project is None or
            not args.join_timer or not args.ensure_sender or args.setup_future_discussion is not None or
            args.match_github):
        parser.error("--setup-basic-only requires macOS, --connect-project, --join-timer, --ensure-sender "
                     "and no discussion or GitHub matching options")
    if args.ensure_sender and (not args.join_timer or SOURCE is None or
            (args.setup_future_discussion is None and args.setup_basic_only is None)):
        parser.error("--ensure-sender requires the source checkout, --connect-project, --join-timer "
                     "and either --setup-future-discussion ID or --setup-basic-only ID")
    if args.ensure_sender:
        timer_script = SOURCE / "project_timer.py"
        if timer_script.resolve() != timer_script or not timer_script.is_file() or timer_script.stat().st_nlink != 1:
            parser.error("Expected project_timer.py in the shared checkout")
    if args.hook_client and not args.hooks:
        parser.error("--hook-client requires --hooks")
    if (args.hooks or args.receive_hook or args.auto_archive or args.archive_exchange is not None or
            args.attach_to_chat is not None) and (args.claude or args.project is not None or
            args.register_sender is not None or args.include_discussion or args.include_pending):
        parser.error("Hook commands are standalone")
    if args.sharing and (args.register_sender is not None or args.project is not None or
                         args.claude or args.include_discussion):
        parser.error("Use sharing controls alone in the registered project root")
    if args.include_pending and args.sharing != "resume":
        parser.error("--include-pending requires --resume-sharing")
    relay_command = is_relay_command(args)
    if args.claude and (args.send or args.sender_status or relay_command or args.unregister_sender or
            (args.register_sender is not None and not args.install)):
        parser.error("Use --claude with install, update or their previews")
    if args.preview_update and (args.project is not None or args.register_sender is not None):
        parser.error("Update preview is standalone")
    if relay_command and (args.register_sender is not None or args.project is not None):
        parser.error("Relay commands are standalone")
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
    except (ValueError, OSError, sqlite3.Error, RuntimeError, KeyError, subprocess.SubprocessError, EOFError) as exc:
        if args.attach_to_chat is not None:
            parser.exit(1, "Attachment status unavailable. Check that this folder is registered.\n")
        if args.allow_future_discussion is not None:
            parser.exit(1, "Discussion permission unconfirmed. Check the registered folder, pairing and keyring. "
                        "Retry this command in your own terminal. Do not unregister.\n")
        if args.setup_future_discussion is not None or args.setup_basic_only is not None:
            parser.exit(1, "Setup incomplete. Check the folder, project ID, sharing, pairing and keyring. "
                        "Retry the same Setup after resolving the problem. Do not unregister.\n")
        if args.follow_chat_settings is not None:
            parser.exit(1, "Setup consent unavailable. Verify the paired folder, approved clients and web connection.\n")
        if args.auto_archive:
            parser.exit(1, "Automatic sharing unavailable. Check pairing, hook configuration, consent and pause state.\n")
        if args.archive_exchange is not None:
            parser.exit(1, "Archive review stopped. Check local consent, pairing, pending work and selection.\n")
        if args.receive_hook:
            if args.receive_hook[0] == "antigravity":
                print("{}")  # the app expects an answer, whatever is wrong with the event or the store
                parser.exit()
            parser.exit(1, "Local capture skipped. Check project hook status.\n")
        if args.hooks:
            parser.exit(1, "Hook setup or access stopped. Check the installation, recording state, "
                        "local Git exclusions and native hook settings.\n")
        if args.sharing:
            parser.exit(1, "Sharing state unconfirmed. Check this folder's registration and workspace. "
                        "If a send or save is in progress, retry after it finishes.\n")
        if relay_command:
            parser.exit(1, "Relay unavailable. Check registration, pinned origin, enrollment and keyring.\n")
        if args.send or args.sender_status or args.register_sender is not None or args.unregister_sender:
            parser.exit(1, "Sender stopped. Check registration, unique ID and workspace readiness.\n")
        if isinstance(exc, ValueError):
            parser.exit(1, f"Stopped. {exc}\n")
        parser.exit(1, "Setup stopped. Check folder access, Git and SQLite.\n")
