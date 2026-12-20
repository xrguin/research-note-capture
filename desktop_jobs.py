"""Per-login five-minute jobs for the approved HTTPS sender. No passwords or tokens in jobs."""
from datetime import datetime, timedelta
import os
from pathlib import Path
import plistlib
import subprocess
import sys

from desktop_support import check_owner
from relay_sender import DeliveryError, require

MAC_LABEL = "org.projectmonitor.sender"
MAC_INTERVAL_SECONDS = 300


def mac_definition(argv):
    return {"Label": MAC_LABEL, "ProgramArguments": argv, "StartInterval": MAC_INTERVAL_SECONDS,
            "ProcessType": "Background", "Umask": 0o077,
            "StandardOutPath": "/dev/null", "StandardErrorPath": "/dev/null"}


def launchctl(*args, check=True):
    return subprocess.run(["/bin/launchctl", *args], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, check=check, timeout=20)


def mac_service_missing(status, domain):
    uid = domain.split("/", 1)[1]
    return (status.returncode == 113 and not status.stdout
            and status.stderr.splitlines() == [
                "Bad request.",
                f'Could not find service "{MAC_LABEL}" in domain for user gui: {uid}',
            ])


def verify_mac_service(status, destination, path, argv):
    # The service-level print output is a tab-indented block. Compare values
    # literally so argument order, spaces and the complete sender anchor matter.
    require(status.returncode == 0 and not status.stderr)
    lines = status.stdout.splitlines()
    require(len(lines) >= 2 and lines[0] == destination + " = {" and lines[-1] == "}")
    fields = {}
    arguments = []
    section = None
    depth = 1
    for line in lines[1:-1]:
        if not line:
            continue
        indent = len(line) - len(line.lstrip("\t"))
        value = line[indent:]
        if value == "}":
            require(depth > 1 and indent == depth - 1)
            depth -= 1
            if depth == 1:
                section = None
            continue
        require(indent == depth)
        if depth == 1:
            key, separator, value = value.partition(" = ")
            require(separator and key and key == key.strip() and key not in fields)
            fields[key] = value
            if value == "{":
                section = key
                depth += 1
        elif section == "arguments":
            require(depth == 2)
            arguments.append(value)
        elif value.endswith(" {"):
            depth += 1
    require(depth == 1 and fields.get("path") == str(path)
            and fields.get("program") == argv[0] and fields.get("arguments") == "{"
            and fields.get("run interval") == f"{MAC_INTERVAL_SECONDS} seconds"
            and arguments == list(argv))


def matching_mac_plist(path, data):
    return (path.is_file() and path.resolve() == path and path.stat().st_nlink == 1
            and check_owner(path, private=True) and path.read_bytes() == data)


def mac_paths():
    directory = Path.home() / "Library/LaunchAgents"
    # A redirected HOME (for example an isolated test) is not a GUI login.
    import pwd
    require(Path(pwd.getpwuid(os.getuid()).pw_dir) == Path.home())
    require(directory == directory.resolve())
    path = directory / (MAC_LABEL + ".plist")
    domain = "gui/" + str(os.getuid())
    return directory, path, domain, domain + "/" + MAC_LABEL


def check_mac_job(argv):
    """Read-only preflight before pairing or connecting a basic route."""
    directory, path, domain, destination = mac_paths()
    if directory.exists():
        require(directory.is_dir() and check_owner(directory))
    status = launchctl("print", destination, check=False)
    if os.path.lexists(path):
        require(matching_mac_plist(path, plistlib.dumps(mac_definition(argv))))
        verify_mac_service(status, destination, path, argv)
    else:
        require(mac_service_missing(status, domain))


def mac_job(argv):
    directory, path, domain, destination = mac_paths()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(check_owner(directory))
    data = plistlib.dumps(mac_definition(argv))
    exists = os.path.lexists(path)
    if exists:
        require(matching_mac_plist(path, data))
        # Don't silently restart a job that was deliberately unloaded.
    else:
        require(mac_service_missing(launchctl("print", destination, check=False), domain))
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
            out.write(data)
            out.flush()
            created = os.fstat(out.fileno())
            require(os.path.samestat(created, path.lstat()) and matching_mac_plist(path, data))
            try:
                launchctl("bootstrap", domain, str(path))
            except (subprocess.CalledProcessError, PermissionError, FileNotFoundError) as failure:
                # A timeout or interrupted client may still have outstanding work.
                # Roll back a completed rejection only after an explicit absence
                # check, and keep our file open so its inode cannot be reused.
                if isinstance(failure, subprocess.CalledProcessError) and failure.returncode <= 0:
                    raise
                try:
                    if mac_service_missing(launchctl("print", destination, check=False), domain):
                        current = path.lstat()
                        if (os.path.samestat(created, current) and current.st_mode == created.st_mode
                                and matching_mac_plist(path, data)):
                            path.unlink()
                except (OSError, subprocess.SubprocessError):
                    pass  # Preserve the plist and original error if the check is inconclusive.
                raise
    verify_mac_service(launchctl("print", destination, check=False), destination, path, argv)
    require(matching_mac_plist(path, data))
    return exists


def windows_job(argv, *, check_only=False):
    # Native Task Scheduler COM API. One non-elevated interactive-token job per login.
    import win32api
    import win32security as security
    import win32com.client
    access = security.OpenProcessToken(win32api.GetCurrentProcess(), 8)
    sid = security.ConvertSidToStringSid(security.GetTokenInformation(access, security.TokenUser)[0])
    name = "Project Monitor - " + sid
    scheduler = win32com.client.Dispatch("Schedule.Service")
    scheduler.Connect()
    folder = scheduler.GetFolder("\\")
    matches = [task for task in folder.GetTasks(1) if task.Name.casefold() == name.casefold()]
    args = subprocess.list2cmdline(argv[1:])
    require(len(matches) <= 1)
    if not matches and check_only:
        return False
    if not matches:
        job = scheduler.NewTask(0)
        job.Principal.UserId = sid
        job.Principal.LogonType = 3  # TASK_LOGON_INTERACTIVE_TOKEN
        job.Principal.RunLevel = 0
        job.Settings.Enabled = True
        job.Settings.MultipleInstances = 2  # ignore overlapping triggers
        job.Settings.ExecutionTimeLimit = "PT4M"
        job.Settings.DisallowStartIfOnBatteries = False
        job.Settings.StopIfGoingOnBatteries = False
        trigger = job.Triggers.Create(1)
        trigger.StartBoundary = (datetime.now() + timedelta(seconds=60)).isoformat(timespec="seconds")
        trigger.Repetition.Interval = "PT5M"
        action = job.Actions.Create(0)
        action.Path = argv[0]
        action.Arguments = args
        folder.RegisterTaskDefinition(name, job, 2, sid, None, 3)  # create only
    registered = folder.GetTask(name)
    task = registered.Definition
    principal = task.Principal
    account = principal.UserId
    if not account.startswith("S-"):
        account = security.ConvertSidToStringSid(security.LookupAccountName(None, account)[0])
    require(registered.Enabled and account == sid and principal.LogonType == 3 and principal.RunLevel == 0
            and task.Actions.Count == task.Triggers.Count == 1 and task.Settings.MultipleInstances == 2
            and task.Settings.ExecutionTimeLimit == "PT4M"
            and task.Settings.DisallowStartIfOnBatteries is False
            and task.Settings.StopIfGoingOnBatteries is False)
    action, trigger = task.Actions.Item(1), task.Triggers.Item(1)
    require(action.Type == 0 and action.Path == argv[0] and action.Arguments == args
            and trigger.Enabled and trigger.Type == 1 and trigger.Repetition.Interval == "PT5M"
            and not trigger.EndBoundary and not trigger.Repetition.Duration)
    # Creation schedules the first pass in 60 seconds. A reused task may
    # start in the past, but never beyond that initial scheduling window.
    try:
        start = datetime.fromisoformat(trigger.StartBoundary)
    except (TypeError, ValueError):
        raise DeliveryError("Invalid Windows sender start time.") from None
    require(start <= datetime.now(start.tzinfo) + timedelta(seconds=60))
    return bool(matches)


def check_sender(db, scope, script, platform):
    """Check the original job, before pairing or loading any stored credential."""
    import relay_sender as relay
    require(not relay.table_exists(db, "desktop_basic_job"))
    anchor = scope
    if relay.table_exists(db, "desktop_job"):
        rows = db.execute("SELECT id,alias,workspace FROM desktop_job").fetchall()
        require(len(rows) == 1 and rows[0][0] == 1)
        anchor = (*scope[:2], *rows[0][1:])
        relay.timer_projects(db, anchor)
    argv = sender_command(anchor, script, platform)
    if platform == "darwin":
        check_mac_job(argv)
    else:
        require(platform == "win32")
        windows_job(argv, check_only=True)


def sender_command(anchor, script, platform):
    argv = [sys.executable, "-I", "-B", str(script), "--tick", *anchor]
    if platform == "win32":
        windowless = Path(sys.executable).with_name("pythonw.exe")
        require(windowless.is_file())
        argv[0] = str(windowless)
    return argv


def ensure(db, scope, script, platform):
    """Reuse only an identical, registered job anchored to this login and relay."""
    import relay_sender as relay
    require(not relay.table_exists(db, "desktop_basic_job"))
    pinned = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='desktop_job'").fetchone()
    saved = db.execute("SELECT alias,workspace FROM desktop_job WHERE id=1").fetchone() if pinned else None
    require(not pinned or saved)
    anchor = (*scope[:2], *saved) if saved else scope
    project = relay.scoped_project(db, anchor)
    require(relay.joined(db, project, *anchor[:2]))
    require(relay.scoped_project(db, scope) in relay.timer_projects(db, anchor))
    argv = sender_command(anchor, script, platform)
    try:
        reused = {"darwin": mac_job, "win32": windows_job}[platform](argv)
    except Exception:
        raise RuntimeError("Could not verify the native desktop sender.") from None
    if not pinned:
        db.execute("CREATE TABLE desktop_job(id INTEGER PRIMARY KEY, alias TEXT, workspace TEXT)")
        db.execute("INSERT INTO desktop_job VALUES (1,?,?)", anchor[2:])
    return ("Existing sender verified." if reused else "Sender enabled.") + " Five-minute checks."


def ensure_basic(db, scope, script):
    """Install or verify only the single basic-mode LaunchAgent."""
    import relay_sender as relay
    project = relay.basic_timer_project(db, scope, installed=False)
    identity = relay.basic_identity(db, project, scope)
    argv = [sys.executable, "-I", "-B", str(script), "--tick-basic", *scope]
    try:
        reused = mac_job(argv)
    except Exception:
        raise RuntimeError("Could not verify the basic-summary LaunchAgent.") from None
    if not relay.table_exists(db, "desktop_job"):
        db.execute("CREATE TABLE desktop_job(id INTEGER PRIMARY KEY, alias TEXT, workspace TEXT)")
        db.execute("INSERT INTO desktop_job VALUES (1,?,?)", scope[2:])
        db.execute("CREATE TABLE desktop_basic_job(id INTEGER PRIMARY KEY, identity TEXT NOT NULL)")
        db.execute("INSERT INTO desktop_basic_job VALUES (1,?)", (identity,))
    return ("Existing sender verified." if reused else "Sender enabled.") + " Five-minute checks."
