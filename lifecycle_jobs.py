"""Retire or move an exactly identified native sender while its registry is locked."""
import os
from pathlib import Path
import plistlib
import re

import desktop_jobs as jobs
from desktop_support import check_owner
import github_sender as sender
import project_timer as timer
import relay_sender as relay

SERVICE = "project-monitor-send.service"
TIMER = "project-monitor-send.timer"


class SenderRemovalError(RuntimeError):
    pass


def require(condition):
    if not condition:
        raise SenderRemovalError("The existing background sender could not be verified safely.")


def paired_prefix(db):
    rows = db.execute("SELECT id,origin,fingerprint,confirmed FROM relay").fetchall()
    require(len(rows) == 1)
    row_id, origin, fingerprint, confirmed = rows[0]
    require(row_id == 1 and confirmed == 1 and isinstance(fingerprint, str)
            and re.fullmatch("[a-f0-9]{64}", fingerprint))
    return relay.validate(origin), sender.sender_id(db)


def remove_mac(argv):
    directory, path, domain, destination = jobs.mac_paths()
    require(not directory.exists() or directory.is_dir() and check_owner(directory))
    status = jobs.launchctl("print", destination, check=False)
    if not os.path.lexists(path):
        require(jobs.mac_service_missing(status, domain))
        return False
    data = plistlib.dumps(jobs.mac_definition(argv))
    require(jobs.matching_mac_plist(path, data))
    # Keep the old inode open to detect even an identical replacement.
    with path.open("rb") as source:
        info = os.fstat(source.fileno())

        def verify_file():
            require(os.path.samestat(info, path.lstat()) and jobs.matching_mac_plist(path, data))

        verify_file()
        active = not jobs.mac_service_missing(status, domain)
        if active:
            jobs.verify_mac_service(status, destination, path, argv)
            verify_file()
            jobs.launchctl("bootout", destination)
        require(jobs.mac_service_missing(jobs.launchctl("print", destination, check=False), domain))
        verify_file()
        path.unlink()
    return active


def windows_tasks():
    import win32api
    import win32security as security
    import win32com.client

    access = security.OpenProcessToken(win32api.GetCurrentProcess(), 8)
    sid = security.ConvertSidToStringSid(security.GetTokenInformation(access, security.TokenUser)[0])
    name = "Project Monitor - " + sid
    scheduler = win32com.client.Dispatch("Schedule.Service")
    scheduler.Connect()
    return scheduler.GetFolder("\\"), name


def matching_tasks(folder, name):
    result = [task for task in folder.GetTasks(1) if task.Name.casefold() == name.casefold()]
    require(len(result) <= 1)
    return result


def remove_windows(argv):
    folder, name = windows_tasks()
    matches = matching_tasks(folder, name)
    if not matches:
        require(not jobs.windows_job(argv, check_only=True))
        return False
    task, = matches
    xml = task.Xml

    def verify_task():
        require(jobs.windows_job(argv, check_only=True))
        current, = matching_tasks(folder, name)
        require(current.Xml == xml)
        return current

    current = verify_task()
    if current.GetInstances(0).Count:
        current.Stop(0)
    current = verify_task()
    require(current.GetInstances(0).Count == 0)
    folder.DeleteTask(name, 0)
    require(not matching_tasks(folder, name))
    return True


def linux_definition(scope):
    return timer.units("project-monitor-send", timer.HERE / "project_timer.py", scope)


def linux_anchor(db, folder):
    service = folder / SERVICE
    if not os.path.lexists(service):
        require(not os.path.lexists(folder / TIMER))
        return None
    require(service.resolve() == service and service.is_file()
            and service.stat().st_size <= 16384 and service.stat().st_nlink == 1
            and check_owner(service, private=True))
    prefix = paired_prefix(db)
    content = service.read_bytes()
    matches = [(*prefix, alias, workspace)
               for alias, workspace in db.execute("SELECT alias,origin FROM projects")
               if linux_definition((*prefix, alias, workspace))[SERVICE].encode() == content]
    require(len(matches) == 1)
    return matches[0]


def linux_entry(name, path, present):
    keys = ("FragmentPath", "DropInPaths", "LoadState", "ActiveState", "NeedDaemonReload", "Job")
    output = timer.systemctl("show", name, "--all", "-p", "FragmentPath", "-p", "DropInPaths",
                             "-p", "LoadState", "-p", "ActiveState", "-p", "NeedDaemonReload", "-p", "Job")
    fields = dict(line.split("=", 1) for line in output.splitlines())
    require(len(output.splitlines()) == len(keys) and set(fields) == set(keys)
            and fields["DropInPaths"] == fields["Job"] == "" and fields["NeedDaemonReload"] == "no")
    if fields["LoadState"] == "not-found":
        require(fields["FragmentPath"] == "" and fields["ActiveState"] == "inactive")
    else:
        require(present and fields["LoadState"] == "loaded" and fields["FragmentPath"] == str(path)
                and fields["ActiveState"] in ("active", "inactive", "failed"))
    return fields


def remove_linux(scope):
    folder = timer.unit_folder()
    files = linux_definition(scope)
    require(not folder.exists() or folder.is_dir() and check_owner(folder))
    paths = {name: folder / name for name in files}
    present = {name: os.path.lexists(path) for name, path in paths.items()}
    require(present[SERVICE] or not present[TIMER])

    def verify_files():
        for name, path in paths.items():
            require(not os.path.lexists(str(path) + ".d") and os.path.lexists(path) == present[name])
            if present[name]:
                require(path.is_file() and path.resolve() == path and path.stat().st_nlink == 1
                        and check_owner(path, private=True) and path.read_bytes() == files[name].encode())

    verify_files()
    wants = folder / "timers.target.wants"
    link = wants / TIMER
    if os.path.lexists(wants):
        require(wants.is_dir() and wants.resolve() == wants and check_owner(wants))
    linked = os.path.lexists(link)
    if linked:
        require(present[TIMER] and link.is_symlink() and link.resolve() == paths[TIMER])
    before = {name: linux_entry(name, path, present[name]) for name, path in paths.items()}
    active = before[TIMER]["ActiveState"] == "active"
    # A running but non-enabled custom timer must be checked by its owner.
    require(not active or linked)
    require(not active or all(fields["LoadState"] == "loaded" for fields in before.values()))
    require(not linked or all(fields["LoadState"] == "loaded" for fields in before.values()))
    if not any(present.values()):
        return False
    identities = {name: path.lstat() for name, path in paths.items() if present[name]}
    link_identity = link.lstat() if linked else None
    loaded = [name for name in (TIMER, SERVICE) if before[name]["LoadState"] == "loaded"]
    if loaded:
        timer.systemctl("stop", *loaded)
    for name, path in paths.items():
        require(linux_entry(name, path, present[name])["ActiveState"] == "inactive")
    verify_files()
    require(all(os.path.samestat(paths[name].lstat(), identity) for name, identity in identities.items()))
    require(os.path.lexists(link) == linked)
    if linked:
        require(link.is_symlink() and link.resolve() == paths[TIMER] and os.path.samestat(link.lstat(), link_identity))
        link.unlink()
    # Remove the enable link ourselves, avoiding systemctl disable's wider
    # deletion of links that another user action may have created.
    for name in (TIMER, SERVICE):
        if present[name]:
            paths[name].unlink()
    timer.systemctl("daemon-reload")
    for name, path in paths.items():
        require(linux_entry(name, path, False)["LoadState"] == "not-found")
    return active


def remove_native(scope):
    if timer.PLATFORM.startswith("linux"):
        return remove_linux(scope)
    argv = jobs.sender_command(scope, timer.HERE / "project_timer.py", timer.PLATFORM)
    if timer.PLATFORM == "darwin":
        return remove_mac(argv)
    require(timer.PLATFORM == "win32")
    return remove_windows(argv)


def install_native(db, scope):
    if timer.PLATFORM.startswith("linux"):
        # The replacement already has a verified grant. Reanchoring must
        # preserve pause and sharing controls, including an intentionally
        # stopped folder. It never joins a new folder.
        timer.activate(linux_definition(scope), lambda: relay.timer_projects(db, scope))
    else:
        jobs.ensure(db, scope, timer.HERE / "project_timer.py", timer.PLATFORM)


def detach(db, roots):
    """Detach exact root strings before the caller deletes project/grant rows.

    Call under github_sender.registry()'s BEGIN IMMEDIATE. An anchored native
    sender may move only to a remaining, verified joined route. No project,
    schedule, credential or consent is removed here.
    """
    if db is None or not roots:
        return
    if relay.table_exists(db, "desktop_basic_job"):
        raise SenderRemovalError("The existing exclusive basic sender is managed separately.")
    try:
        require(db.in_transaction and all(isinstance(root, str) for root in roots))
        pinned = relay.table_exists(db, "desktop_job")
        if pinned:
            require(timer.PLATFORM in ("darwin", "win32"))
            pins = db.execute("SELECT id,alias,workspace FROM desktop_job").fetchall()
            require(len(pins) == 1 and pins[0][0] == 1)
            _, alias, workspace = pins[0]
            rows = db.execute("SELECT root FROM projects WHERE alias=? AND origin=?", (alias, workspace)).fetchall()
            require(len(rows) == 1)
            if rows[0][0] not in roots:
                return
            anchor = (*paired_prefix(db), alias, workspace)
        elif timer.PLATFORM.startswith("linux"):
            anchor = linux_anchor(db, timer.unit_folder())
            if anchor is None:
                return
        else:
            return

        first = relay.scoped_project(db, anchor)
        if first[1] not in roots:
            return
        candidates = relay.timer_projects(db, anchor)
        replacement = None
        for project in candidates:
            if project[1] not in roots and relay.joined(db, project, *anchor[:2]):
                replacement = (*anchor[:2], project[0], project[3])
                require(relay.scoped_project(db, replacement) == project)
                break

        active = remove_native(anchor)
        if pinned:
            db.execute("DROP TABLE desktop_job")
        if active and replacement:
            try:
                install_native(db, replacement)
            except Exception:
                # Best-effort rollback of our own exact definitions. If
                # native state is ambiguous, leave it intact for inspection.
                try:
                    remove_native(replacement)
                    if pinned:
                        db.execute("DROP TABLE IF EXISTS desktop_job")
                    install_native(db, anchor)
                except Exception:
                    raise SenderRemovalError(
                        "The sender change could not be recovered safely. Check the background job before retrying."
                    ) from None
                raise SenderRemovalError("The sender could not move to the remaining folder. Retry removal.") from None
    except SenderRemovalError:
        raise
    except Exception:
        raise SenderRemovalError("Could not verify or remove the existing background sender safely.") from None


def require_no_job():
    """An interrupted registration may have installed a job before writing the pin."""
    if timer.PLATFORM == "darwin":
        _,path,domain,label = jobs.mac_paths()
        require(not os.path.lexists(path))
        require(jobs.mac_service_missing(jobs.launchctl("print",label,check=False),domain))
    elif timer.PLATFORM == "win32":
        require(not matching_tasks(*windows_tasks()))
    else:
        require(timer.PLATFORM.startswith("linux"))
        folder = timer.unit_folder()
        for name in (SERVICE,TIMER):
            require(not os.path.lexists(folder/name))
            require(linux_entry(name,folder/name,False)["LoadState"] == "not-found")
        require(not os.path.lexists(folder/"timers.target.wants"/TIMER))
