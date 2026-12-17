"""One per-login timer for a verified route and folders explicitly joined in Setup."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import github_sender as sender
import relay_sender as relay
from relay_sender import require


def units(name, script, args):
    """No shell, environment credentials, persistent catch-up or overlapping jobs."""
    executable = [sys.executable, "-I", "-B", str(script), "--tick", *args]
    require(name in ("project-monitor-send", "project-monitor-refresh"))
    require(all(re.fullmatch(r"[-a-zA-Z0-9./:_@+ ]+", word) for word in executable))
    command = " ".join('"' + word + '"' for word in executable)
    return {
        name + ".service": f"""[Unit]
Description=Project Monitor single pass

[Service]
Type=oneshot
ExecStart={command}
UMask=0077
NoNewPrivileges=yes
LimitCORE=0
TimeoutStartSec=4min
StandardInput=null
StandardOutput=null
StandardError=null
""",
        name + ".timer": f"""[Unit]
Description=Project Monitor every five minutes while logged in

[Timer]
OnActiveSec=30s
OnUnitInactiveSec=5min
AccuracySec=1s
Persistent=false
Unit={name}.service

[Install]
WantedBy=timers.target
"""}


def stage(files):
    """Install inactive definitions only. Never overwrite a local customization."""
    home = Path.home()
    folder = home / ".config/systemd/user"
    require(folder.resolve() == folder)
    require(Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") == home / ".config")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(folder.stat().st_uid == os.getuid() and not folder.stat().st_mode & 0o022)
    missing = []
    for name, content in files.items():
        path = folder / name
        require(not path.is_symlink() and not os.path.lexists(str(path) + ".d"))
        if path.exists():
            info = path.stat()
            require(path.is_file() and info.st_nlink == 1 and info.st_uid == os.getuid()
                    and not info.st_mode & 0o077 and path.read_bytes() == content.encode())
        else:
            require(not os.path.lexists(folder / "timers.target.wants" / name))
            missing.append((path, content))
    for path, content in missing:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as unit:
            unit.write(content)


def check_first_upload(scope):
    with sender.registry() as db:
        require(db is not None)
        project = relay.scoped_project(db, scope)
        _, account, alias, origin = scope
        status = sender.process(account, project, None)
        require(not status.get("sharing_stopped") and not status["blocked"] and not status["pending"])
        with sender.workspace(Path(project[1]) / sender.STATE) as (pub, host):
            sender.ready(pub, host, project[2], origin)
            for slot, _ in sender.slots(pub):
                key = f"{sender.ORIGIN}/{account}/{alias}/{slot}"
                value = pub.control(key)
                if value and json.loads(value)[3] == "verified":
                    return
        raise relay.DeliveryError("No verified delivery")


def tick(scope):
    results = relay.send_once(scope=scope)
    require(scope[2] in results and not any(result.get(key) for result in results.values()
            for key in ("unavailable", "unconfirmed", "blocked", "pending")))


def single_route():
    """Discover only a previously paired login with exactly one registered folder."""
    with sender.registry() as db:
        require(db is not None)
        projects = db.execute("SELECT alias,origin FROM projects").fetchall()
        require(len(projects) == 1)
        connection = db.execute("SELECT origin FROM relay WHERE confirmed=1").fetchall()
        require(len(connection) == 1)
        return (connection[0][0], sender.sender_id(db), *projects[0])


def systemctl(*args):
    return subprocess.run(["/usr/bin/systemctl", "--user", "--no-pager", *args],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          check=True, timeout=30).stdout.strip()


def enable():
    scope = single_route()
    check_first_upload(scope)
    files = units("project-monitor-send", HERE / "project_timer.py", scope)
    # Check the manager before writing. Do not start an override or a different unit.
    systemctl("is-active", "timers.target")
    stage(files)
    systemctl("daemon-reload")
    for name, content in files.items():
        path = Path.home() / ".config/systemd/user" / name
        output = systemctl("show", name, "-p", "FragmentPath", "-p", "DropInPaths", "-p", "LoadState")
        properties = dict(line.split("=", 1) for line in output.splitlines())
        require(properties == {"FragmentPath": str(path), "DropInPaths": "", "LoadState": "loaded"})
        require(path.resolve() == path and path.read_bytes() == content.encode())
    require(single_route() == scope)
    timer = "project-monitor-send.timer"
    systemctl("enable", "--now", timer)
    require(systemctl("is-enabled", timer) == "enabled" and systemctl("is-active", timer) == "active")
    return scope[2]


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument("--enable", action="store_true", help="enable five-minute checks for the sole verified project")
    operation.add_argument("--prepare", action="store_true", help="check receipts offline and write inactive units")
    operation.add_argument("--tick", action="store_true", help="one scoped HTTPS pass")
    parser.add_argument("scope", nargs="*", metavar="PIN")
    args = parser.parse_args()
    scope = tuple(args.scope)
    if len(scope) != (0 if args.enable else 4):
        parser.error("Use --enable alone or supply origin, sender, project and workspace with --prepare or --tick.")
    try:
        if args.enable:
            try:
                import gi
                gi.require_version("Secret", "1")
                from gi.repository import Secret
            except (ImportError, ValueError):
                parser.exit(1, "Use the Python interpreter that completed pairing.\n")
            print(enable(), "· Five-minute checks enabled. First check in about 30 seconds.")
        elif args.prepare:
            check_first_upload(scope)
            stage(units("project-monitor-send", HERE / "project_timer.py", scope))
            print("Verified a prior delivery. Timer files ready. No systemctl command run.")
        else:
            tick(scope)
    except sender.ERRORS:
        parser.exit(1, "Timer operation failed. Check the paired route, first verified upload, queue and user units.\n")


if __name__ == "__main__":
    main()
