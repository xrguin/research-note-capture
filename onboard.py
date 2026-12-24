"""Project Monitor: check, test and opt in from a private terminal, one folder at a time."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import desktop_support
import install_capture as installer
from labpilot.notes import slug

PY = [sys.executable, "-I", "-B"]
CLI = [*PY, str(HERE / "install_capture.py")]


def run(root, *args, env=None, quiet=False):
    result = subprocess.run(CLI + list(args), cwd=root, env=env, text=True,
                            stdout=subprocess.PIPE if quiet else None, check=True)
    return result.stdout


def prerequisites():
    if sys.version_info < (3, 9):
        raise ValueError("Use Python 3.9 or newer.")
    if os.name == "nt":
        if sys.version_info < (3, 13):
            raise ValueError("Use Python 3.13 or newer for Windows folder privacy.")
        import win32security
    ZoneInfo("America/Indiana/Indianapolis")
    git, env = desktop_support.git_command()
    version = subprocess.check_output([*git, "--version"], text=True, env=env, stderr=subprocess.PIPE).strip()
    print("Local tools ready.", sys.platform, "Python", sys.version.split()[0],
          "SQLite", sqlite3.sqlite_version, version, flush=True)


def check_delivery():
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring
        if not Path("/bin/launchctl").is_file():
            raise ValueError("Missing launchctl.")
    elif sys.platform == "win32":
        import win32com.client
        from keyring.backends.Windows import WinVaultKeyring
        if not Path(sys.executable).with_name("pythonw.exe").is_file():
            raise ValueError("Missing pythonw.exe beside this interpreter.")
    elif sys.platform.startswith("linux"):
        import gi
        gi.require_version("Secret", "1")
        from gi.repository import Secret
        if not Path("/usr/bin/systemctl").is_file():
            raise ValueError("Missing systemctl.")
    else:
        raise ValueError("Unsupported scheduler.")


def status(root, env=None):
    return json.loads(run(root, "--hooks", "status", env=env, quiet=True))


def trial():
    # No real home, project, account, service or pairing. Exercise both events
    # through the installed command, not a direct call into the recording code.
    with tempfile.TemporaryDirectory(prefix="pm-check-") as tmp:
        home = Path(tmp).resolve()
        root = home / "Fictional study"
        root.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "CODEX_", "CLAUDE_"))}
        env.update(HOME=str(home), USERPROFILE=str(home), GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0")
        git = desktop_support.git_command()[0][0]
        subprocess.run([git, "init", "-q", "--template=", "--initial-branch=main", "."],
                       env=env, cwd=root, check=True)
        before = ("# Fictional clone\n" + installer.BLOCK + "\nKeep this text.\n").encode()
        (root / "AGENTS.md").write_bytes(before)
        def execute(*args):
            run(root, *args, env=env, quiet=True)
        execute("--install", "--project", "Sample01")
        execute("--hooks", "enable", "--hook-client", "codex")
        config = json.loads((root / ".codex/hooks.json").read_bytes())["hooks"]
        for turn, question in (("one", "Count two toy boats."), ("two", "[private] Fictional check")):
            for kind, field, body in (("UserPromptSubmit", "prompt", question),
                                      ("Stop", "last_assistant_message", "Two boats.")):
                cmd = config[kind][0]["hooks"][0]["command"]
                event = {"session_id": "fictional-session", "turn_id": turn, "cwd": str(root),
                         "hook_event_name": kind, field: body}
                subprocess.run(cmd, input=json.dumps(event), cwd=root, shell=True, env=env,
                               text=True, capture_output=True, check=True, timeout=10)
        result = status(root, env)["codex"]
        if not result["configured"] or (result["prompts"], result["answers"]) != (1, 1):
            raise ValueError("Expected one complete exchange and one excluded turn.")
        if (root / "AGENTS.md").read_bytes() != before:
            raise ValueError("The tracked instructions changed.")
        for name in [".project-monitor/conversations.sqlite", ".codex/hooks.json"]:
            subprocess.run([git, "check-ignore", "-q", "--", name], cwd=root, env=env, check=True)
        execute("--hooks", "disable", "--hook-client", "codex")
        if status(root, env)["codex"]["configured"]:
            raise ValueError("The hook was not disabled.")
    print("PASS: 1 fictional pair recorded, 1 private turn skipped, Git isolation verified.")
    print("Temporary project removed. No pairing, upload or background job.")


def confirm(word, explanation):
    print(explanation, flush=True)
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ValueError("Run from your own interactive terminal.")
    if input("Type " + word + " to proceed, or press Return to cancel: ").strip() != word:
        raise SystemExit("Cancelled.")


def checked_hooks(root):
    current = status(root)
    if any(item.get("command_changed") for item in current.values()):
        raise ValueError("A saved hook uses another command. Reuse the original Python and installer "
                         "or review the change with the project owner before proceeding.")
    return current


def local(root, label, action):
    installed = (root / installer.FOLDER).exists()
    if action == "stop":
        if not installed:
            raise ValueError("No local installation to stop.")
        confirm("STOP", "Disable Codex recording and revoke pending chat grants in this folder. "
                "Saved records remain. Summary delivery is a separate switch.")
        run(root, "--hooks", "disable", "--hook-client", "codex")
        return
    if not installed:
        run(root, "--project", label)
    else:
        run(root, "--preview-update")
        current = checked_hooks(root)
        print("Current hook counts:", current)
    if action == "check":
        try:
            check_delivery()
            print("Delivery libraries found. No vault, network or scheduler action attempted.")
        except (ImportError, ValueError) as exc:
            print("Local capture can run independently. Optional delivery dependency missing:", exc)
        return
    if action == "record":
        if installed:
            if current["codex"].get("blocked"):
                raise ValueError("Recording is paused or blocked. No changes made.")
            if current["codex"]["configured"]:
                print("Already configured. Verify a new turn in the client before relying on it.")
                return
            if any(item["configured"] for item in current.values()):
                raise ValueError("Another client is configured. Review the existing installation first.")
        confirm("RECORD", "Install local Codex hooks in this folder only. The times of future prompts and final "
                "replies are saved, and their text only while chats are shared, until the website has it. "
                "No new upload permission or background job. Existing sharing settings, if any, remain in effect.")
        if not installed:
            run(root, "--install", "--project", label)
        run(root, "--hooks", "preview", "--hook-client", "codex")
        run(root, "--hooks", "enable", "--hook-client", "codex")
        if not status(root)["codex"]["configured"]:
            raise ValueError("The expected Codex hooks are missing.")
        print("Review both commands in Codex /hooks. Start a fresh chat in this exact folder, "
              "ask a harmless question and run check again. Both counts should rise.")


def connect(root, alias, origin, authorize_chats):
    import github_sender as sender
    import relay_sender as relay
    relay.validate(origin)
    check_delivery()
    hooks = checked_hooks(root)
    if [name for name, item in hooks.items() if item["configured"]] != ["codex"] or hooks["codex"]["blocked"]:
        raise ValueError("Expected active Codex-only hooks. Check the current client configuration.")
    if not hooks["codex"]["answers"]:
        raise ValueError("Verify one harmless new local turn first.")
    with sender.registry() as db:
        row = None if db is None else db.execute(
            "SELECT alias,discussion FROM projects WHERE root=?", (str(root),)).fetchone()
        if db is not None:
            sender.available(db, alias, root)
        if row and row != (alias, 1):
            raise ValueError("This registration needs manual review. Do not reset it.")
    print("Folder ID", alias, "Destination", origin)
    if authorize_chats:
        if not row:
            raise ValueError("Connect this folder first.")
        confirm("SHARE", "Allow all dashboard administrators to read future eligible Codex prompts and "
                "final replies from this folder when enabled online. No individual review. No old chats.")
        run(root, "--follow-chat-settings", origin, alias, "codex")
        run(root, "--auto-archive", "status")
        return
    if row:
        info = json.loads(run(root, "--sharing-status", quiet=True))
        if info["sharing_stopped"] or info["recording_paused"]:
            raise ValueError("Sharing stopped or recording paused. No automatic restart.")
        with sender.registry() as db:
            record = db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects "
                                "WHERE root=?", (str(root),)).fetchone()
            counts = sender.process(sender.sender_id(db), record, None)
        if counts.get("pending") or counts.get("blocked") or counts.get("unavailable"):
            raise ValueError("Review existing queued notes before changing delivery.")
    confirm("CONNECT", "Register this folder for milestone summaries, allow detailed discussion for new "
            "investigations and enable or verify a five-minute login job. New folders start with hourly "
            "basic summaries. Previously approved folders and sharing settings remain in effect. "
            "This does not grant new chat access. Approve any pairing yourself in the dashboard.")
    if not row:
        run(root, "--register-sender", alias, "--include-discussion")
    run(root, "--connect-project", origin, "--join-timer", "--setup-future-discussion", alias, "--ensure-sender")
    print("Check the next sender report on the website. To opt in to future chats, separately choose "
          "Chats + summaries, save the project, then run share here.")


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("action", choices=["trial", "check", "record", "stop", "connect", "share"])
    p.add_argument("--folder", type=Path)
    p.add_argument("--id")
    p.add_argument("--origin")
    args = p.parse_args()
    if args.action != "stop":
        prerequisites()
    if args.action == "trial":
        if args.folder or args.id or args.origin:
            p.error("The temporary trial takes no project or destination.")
        return trial()
    if not args.folder:
        p.error("Specify the exact research project with --folder.")
    root = args.folder.expanduser().resolve(strict=True)
    if not root.is_dir() or root in (root.parent, Path.home().resolve(), HERE) or root in HERE.parents or HERE in root.parents:
        p.error("Choose one research folder outside this checkout.")
    print("Research folder", root, flush=True)
    if args.action in ("connect", "share"):
        if not args.id or not args.origin:
            p.error("Explicit --id and --origin are required for website access.")
        return connect(root, slug(args.id), args.origin, args.action == "share")
    if args.origin:
        p.error("The local commands do not use a website.")
    label = None if args.action == "stop" else slug(args.id or "Study1")
    return local(root, label, args.action)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(f"Step failed (exit {exc.returncode}). Check the previous message. Do not reset the project.")
    except (ImportError, ZoneInfoNotFoundError) as exc:
        sys.exit(f"Missing dependency: {exc}. See the desktop setup guide and use the same Python.")
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.TimeoutExpired) as exc:
        sys.exit(f"Setup stopped: {exc}")
