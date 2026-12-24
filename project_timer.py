"""One per-login timer for a paired route and folders explicitly joined in Setup."""
import argparse
from contextlib import suppress
import ctypes
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import github_sender as sender
import relay_sender as relay
from relay_sender import require

PLATFORM = sys.platform
FETCH_SECONDS = 60
FETCH = ("-type", "f", "-flags", "+dataless", "-exec", "/bin/cat", "{}", "+")


def fetch_from_icloud():
    """The Desktop can be in iCloud, and on a full disk macOS moves files of a project there. It refuses them to a
    background job: "Resource deadlock avoided". Bring back what a check reads, before it locks anything, because a
    hook waits only three seconds. All else stays there, such as the packs of Git, which can be large. A folder
    whose files do not come in time is not sent. The others are."""
    if PLATFORM != "darwin":
        return
    with suppress(Exception):
        from conversation_hooks import CONFIG
        names = (sender.STATE.parent, *CONFIG.values(), "research/goal.json", ".research-goal.json", ".research/health")
        with sender.registry_copy() as db:
            roots = [root for root, in db.execute("SELECT root FROM projects")]
        bring_back([["/usr/bin/find", *(os.path.join(root, name) for name in names), *FETCH] for root in roots])


def bring_back(commands):
    """Start programs that may read what is only in iCloud, and wait at most FETCH_SECONDS for them."""
    macos = ctypes.CDLL(None)
    before = macos.getiopolicy_np(3, 0)     # 3: IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES, 0: this process
    macos.setiopolicy_np(3, 0, 2)           # on, also for the programs that start now
    try:
        running = [subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                   for command in commands]
    finally:
        macos.setiopolicy_np(3, 0, before)
    end = time.monotonic() + FETCH_SECONDS
    with suppress(subprocess.TimeoutExpired):
        for child in running:
            child.wait(max(0, end - time.monotonic()))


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


def unit_folder():
    home = Path.home()
    folder = home / ".config/systemd/user"
    require(folder.resolve() == folder)
    require(Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") == home / ".config")
    return folder


def stage(files):
    """Install inactive definitions only. Never overwrite a local customization."""
    folder = unit_folder()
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


def check_timer_ready(scope):
    with sender.registry() as db:
        require(db is not None)
        project = relay.scoped_project(db, scope)
        url, account, alias, origin = scope
        if relay.joined(db, project, url, account):
            with sender.workspace(Path(project[1]) / sender.STATE) as (pub, host):
                sender.ready(pub, host, project[2], origin)
                require(not sender.sharing_stopped(pub, account, project))
            return
        # Legacy manual registrations never granted a Setup join. Preserve
        # the original offline preparation checks for those folders.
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


def tick(scope, *, basic_only=False, require_desktop=False):
    if not basic_only:
        try:  # save the daily sentences first, so that this pass can send them
            import daily_line
            daily_line.save_all()
        except Exception:
            pass
    results = relay.send_basic_once(scope) if basic_only else relay.send_once(scope=scope, require_desktop=require_desktop)
    require(scope[2] in results)
    # An optional status report can fail after a successful upload. Report the
    # degraded pass without retrying work here or changing committed receipts.
    for result in results.values():
        require(result.get("automatic") != "unavailable")
        require(not any(result.get(key) for key in
                        ("unavailable", "unconfirmed", "blocked", "pending", "chat_status_unconfirmed")))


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


def activate(files, recheck, *, reuse=False):
    """Verify both definitions with the manager before permitting an enable."""
    systemctl("is-active", "timers.target")
    stage(files)
    if not reuse:
        systemctl("daemon-reload")
    for name, content in files.items():
        path = unit_folder() / name
        output = systemctl("show", name, "--all", "-p", "FragmentPath", "-p", "DropInPaths", "-p", "LoadState",
                           "-p", "NeedDaemonReload")
        properties = dict(line.split("=", 1) for line in output.splitlines())
        require(properties == {"FragmentPath": str(path), "DropInPaths": "", "LoadState": "loaded",
                               "NeedDaemonReload": "no"})
        require(path.resolve() == path and path.read_bytes() == content.encode())
    recheck()
    timer = "project-monitor-send.timer"
    if not reuse:
        systemctl("enable", "--now", timer)
    require(systemctl("is-enabled", timer) == "enabled" and systemctl("is-active", timer) == "active")


def check_basic_sender(scope):
    require(PLATFORM == "darwin")
    import desktop_jobs
    desktop_jobs.check_mac_job([sys.executable, "-I", "-B", str(HERE / "project_timer.py"),
                                "--tick-basic", *scope])


def ensure_sender(db, scope, *, basic_only=False):
    """Run under the registration lock after a successful settings acknowledgment."""
    if basic_only:
        require(PLATFORM == "darwin")
        import desktop_jobs
        return desktop_jobs.ensure_basic(db, scope, HERE / "project_timer.py")
    url, account, _, _ = scope
    project = relay.scoped_project(db, scope)
    require(relay.joined(db, project, url, account))
    if PLATFORM in ("darwin", "win32"):
        import desktop_jobs
        return desktop_jobs.ensure(db, scope, HERE / "project_timer.py", PLATFORM)
    require(PLATFORM.startswith("linux"))
    folder = unit_folder()
    service, timer = "project-monitor-send.service", "project-monitor-send.timer"
    service_present, timer_present = (os.path.lexists(folder / name) for name in (service, timer))
    # Staging creates the service first. Only it pins the account and project.
    # A timer without that anchor cannot safely be adopted.
    require(service_present or not timer_present)
    anchor = scope
    if service_present:
        # Do not parse or execute an arbitrary unit. Match its complete bytes
        # against this interpreter, this checkout and a registered anchor.
        path = folder / service
        require(path.resolve() == path and path.is_file() and path.stat().st_size <= 16384)
        definition = path.read_bytes()
        matches = []
        for alias, workspace in db.execute("SELECT alias,origin FROM projects"):
            candidate = (url, account, alias, workspace)
            if units("project-monitor-send", HERE / "project_timer.py", candidate)[service].encode() == definition:
                matches.append(candidate)
        require(len(matches) == 1)
        anchor = matches[0]
    if not timer_present:
        # A masked or externally supplied unit must not be shadowed. Include
        # a known target because systemctl exits nonzero on an empty match.
        listing = systemctl("list-unit-files", "--no-legend", "timers.target", service, timer)
        rows = [line.split() for line in listing.splitlines() if line.strip()]
        allowed = sorted(["timers.target", service] if service_present else ["timers.target"])
        require(sorted(row[0] for row in rows) == allowed)
        if service_present:
            require(any(row[:2] == [service, "static"] for row in rows))
            # A previous staging pass may have failed before writing the timer.
            # Verify both manager entries without reloading or writing anything.
            # In particular, an inactive timer may still have a loaded fragment.
            require(anchor == scope)
            for name, fragment, load_state in ((service, str(folder / service), "loaded"),
                                               (timer, "", "not-found")):
                expected = {"FragmentPath": fragment, "DropInPaths": "", "LoadState": load_state,
                            "ActiveState": "inactive", "NeedDaemonReload": "no", "Job": ""}
                output = systemctl("show", name, "--all", "-p", "FragmentPath", "-p", "DropInPaths",
                                   "-p", "LoadState", "-p", "ActiveState", "-p", "NeedDaemonReload", "-p", "Job")
                require(sorted(output.splitlines()) == sorted(f"{key}={value}" for key, value in expected.items()))

    def verify():
        require(project in relay.timer_projects(db, anchor))
        with sender.workspace(Path(project[1]) / sender.STATE, lock_timeout=3) as (pub, host):
            sender.joinable(pub, host, account, project)

    verify()
    reuse = False
    if timer_present:
        state = systemctl("show", timer, "-p", "ActiveState", "--value")
        require(state in ("active", "inactive"))
        reuse = state == "active"
        # A stopped timer pinned to another project may have been disabled intentionally.
        require(reuse or anchor == scope)
    activate(units("project-monitor-send", HERE / "project_timer.py", anchor), verify, reuse=reuse)
    return ("Existing sender verified." if reuse else "Sender enabled.") + " Active · five-minute checks."


def enable():
    scope = single_route()
    check_timer_ready(scope)
    def recheck():
        require(single_route() == scope)
    activate(units("project-monitor-send", HERE / "project_timer.py", scope), recheck)
    return scope[2]


def exchange_statuses():
    """The status of the day for the other computers. Nothing here may disturb the sending."""
    try:
        import exchange
        exchange.after_check()
    except Exception:
        pass


def collect_figures():
    """The figures of the day of every folder on Summary or Chat. Nothing here may disturb the sending."""
    try:
        import research_day
        research_day.collect(fetch=bring_back if PLATFORM == "darwin" else None)
    except Exception:
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    operation = parser.add_mutually_exclusive_group(required=True)
    operation.add_argument("--enable", action="store_true", help="enable five-minute checks for the sole paired project")
    operation.add_argument("--prepare", action="store_true", help="check registration offline and write inactive units")
    operation.add_argument("--tick", action="store_true", help="one scoped HTTPS pass")
    operation.add_argument("--tick-basic", action="store_true", help="one macOS basic-summary pass")
    parser.add_argument("scope", nargs="*", metavar="PIN")
    args = parser.parse_args()
    if (args.enable or args.prepare) and not PLATFORM.startswith("linux"):
        parser.error("Legacy manual unit commands require Linux. Use the approved dashboard setup instead.")
    if args.tick_basic and PLATFORM != "darwin":
        parser.error("Basic-summary LaunchAgent checks require macOS.")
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
            check_timer_ready(scope)
            stage(units("project-monitor-send", HERE / "project_timer.py", scope))
            print("Verified registration. Timer files ready. No systemctl command run.")
        else:
            fetch_from_icloud()
            try:
                tick(scope, basic_only=args.tick_basic, require_desktop=PLATFORM in ("darwin", "win32"))
            finally:
                if args.tick:
                    exchange_statuses()
                    collect_figures()
    except sender.ERRORS:
        parser.exit(1, "Timer operation failed. Check the paired route, Setup enrollment and user units.\n")


if __name__ == "__main__":
    main()
