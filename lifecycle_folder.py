"""Local capture removal and explicit restoration, under the sender registry lock."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess

import conversation_hooks as hooks
import codex_note
import desktop_support as desktop
import github_sender as sender
import install_capture as installer
from labpilot.localgit import no_console
from labpilot import notes
from single_user import file_identity, workspace

REMOVED = "desktop/removed-v1"
PREEXISTING_RULE = "desktop/preexisting-rule"
PREVIOUS_LOCALGIT = {
    7652: "a4036a430544091e2dff1aabf686057c3557b5c35cbb37c68eadecb31b9468fa",  # PM-15
    8442: "92bd11b34e611ca1dae35b2eddb2570170d8edf298e5570e5e5795544fd252e7",  # PM-18 to 20.1
}


def require(condition):
    if not condition:
        raise ValueError("Local removal requires an intact installation and unlinked managed files.")


def present(path):
    return path.exists() or path.is_symlink()


def checked(path, directory=False, private=False):
    info = path.lstat()
    require(path.resolve() == path and not path.is_symlink() and
            not getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0) and
            (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1) and
            desktop.check_owner(path, private=private))
    return info


def git(root, *args):
    command, env = desktop.git_command()
    result = subprocess.run([*command, *args], executable=command[0], cwd=root, env=env,
                            capture_output=True, timeout=10, **no_console())
    require(result.returncode == 0)
    return result.stdout


def check_root(root):
    require(root.is_absolute() and root.resolve(strict=True) == root and root.is_dir() and
            root != root.parent and root != Path.home().resolve())
    source = Path(__file__).resolve().parent
    require(root != source and root not in source.parents and source not in root.parents)
    file_identity(root)
    marker = root / ".git"
    require(present(marker) and not marker.is_symlink())
    require(desktop.same_root(git(root, "rev-parse", "--show-toplevel"), root))


def tree(path):
    """Inventory without following links; reject ambiguous paths before using them."""
    items = {}
    for child in path.iterdir():
        directory = child.is_dir() and not child.is_symlink()
        items[child] = checked(child, directory=directory)
        if directory:
            items.update(tree(child))
    return items


@contextmanager
def local_workspace(root):
    check_root(root)
    folder = root / installer.FOLDER
    checked(folder, directory=True, private=True)
    require(hooks.regular(folder / ".gitignore").read_bytes() == b"*\n")
    hooks.regular(folder / installer.MANIFEST)
    # The workspace opener invokes Git. Reject links in its private repositories
    # and state before opening the databases or repositories.
    state = root / sender.STATE
    checked(state, directory=True)
    tree(state)
    with workspace(state, lock_timeout=3) as (pub, host):
        require(pub.control(codex_note.ENROLLMENT) == "enabled")
        yield pub, host


def rule_changes(root, preserve_preexisting=True, created_claude=False):
    changes = []
    marker = b"project-monitor-capture-"
    for name in (() if preserve_preexisting else ("AGENTS.md", "AGENTS.override.md")):
        path = root / name
        if not present(path):
            continue
        checked(path)
        original = path.read_bytes()
        if marker not in original:
            continue
        require(original.count(marker) == 2)
        for block in (installer.BLOCK, installer.V3, installer.V2, installer.V1, installer.EARLY_V1):
            for newline in (b"\n", b"\r\n"):
                old = block.rstrip("\n").encode().replace(b"\n", newline)
                before, match, after = original.partition(old)
                if match and (not before or before.endswith(b"\n")) and (not after or after.startswith(newline)):
                    # Installation appends two separating newlines before its block.
                    before = before.removesuffix(newline * 2)
                    after = after.removeprefix(newline)
                    if before and after and not before.endswith(b"\n") and not after.startswith((b"\n",b"\r\n")):
                        before += newline
                    changes.append((path, original, before + after))
                    break
            else:
                continue
            break
        else:
            raise ValueError("A capture instruction block has been edited. Review it before removing the folder.")
    require(len(changes) <= 1)
    if not created_claude:
        return changes
    rule = root / ".claude/rules/project-monitor.md"
    for directory in (rule.parent.parent, rule.parent):
        if present(directory):
            checked(directory, directory=True)
    if present(rule):
        checked(rule)
        original = rule.read_bytes()
        if original not in (installer.CLAUDE_RULE, installer.CLAUDE_V3):
            raise ValueError("The Claude capture rule has been edited. Review it before removing the folder.")
        changes.append((rule, original, None))
    return changes


def hook_changes(root, db):
    changes = []
    for client, name in hooks.CONFIG.items():
        path = root / name
        if present(path.parent):
            checked(path.parent, directory=True)
        if not present(path):
            continue
        checked(path)
        old = path.read_bytes()
        config = json.loads(old, object_pairs_hook=codex_note._unique)
        require(isinstance(config, dict) and isinstance(config.get("hooks", {}), dict))
        previous = hooks.configured(db, client) if db is not None else None
        if "--receive-hook" not in json.dumps(config):
            continue
        _, _, new, _ = hooks.settings(root, client, False, previous)
        # A modified group or another event using the receiver is not ours to delete.
        require("--receive-hook" not in new.decode())
        changes.append((path, old, new))
    return changes


@contextmanager
def local_hooks(root):
    path = root / hooks.DB
    if present(path):
        with hooks.store(root) as db:
            yield db
    else:
        yield None


def purge_inventory(root, pub, host):
    """Recognize only the exact installer payload and known local data layout."""
    folder = root / installer.FOLDER
    state = root / sender.STATE
    require(not git(root, "ls-files", "-z", "--", installer.FOLDER))
    inventory = tree(folder)
    # Opening the exclusive workspace lock may create its transient journal.
    # SQLite owns this file and must remove it when the lock closes.
    inventory.pop(state / "lock.sqlite-journal", None)
    files = installer.payload()
    # Older releases installed the same seven other files but a different local Git
    # helper. Recognize just those exact previously released bytes, and verify
    # the original receipt against the entire resulting payload below.
    name = "labpilot/localgit.py"
    path = folder / name
    require(path in inventory and stat.S_ISREG(inventory[path].st_mode))
    with path.open("rb") as stream:
        installed = stream.read(max(len(files[name]), *PREVIOUS_LOCALGIT) + 1)
    if installed != files[name]:
        require(hashlib.sha256(installed).hexdigest() == PREVIOUS_LOCALGIT.get(len(installed)))
        files[name] = installed
    files[installer.MANIFEST] = installer.hashes(files)
    files[".gitignore"] = b"*\n"
    for name, data in files.items():
        path = folder / name
        require(path in inventory and path.is_file())
        with path.open("rb") as stream:
            require(stream.read(len(data) + 1) == data)
    expected = {folder / name for name in files} | {folder / "labpilot", state}
    expected.update(state / name for name in ("profile.json", ".gitignore", "lock.sqlite", "publisher.sqlite",
                                               "host.sqlite", ".lab-notes", ".lab-notes/outbox"))
    require(expected <= set(inventory) and (state / ".gitignore").read_bytes() in (b"*\n", b"*\r\n"))
    if present(root / hooks.DB):
        expected.add(root / hooks.DB)
    for repo in (pub.repo, host.digests):
        # These Git stores were opened with authenticated local identities and no
        # external config. Verify their objects, then accept only generated paths.
        repo._git("fsck", "--full", "--strict")
        expected.add(repo.path)
        for path in inventory:
            if repo.path not in path.parents:
                continue
            name = path.relative_to(repo.path).as_posix()
            directory = path.is_dir()
            if (directory and (name in {"objects", "objects/info", "objects/pack", "refs", "refs/heads", "refs/tags"}
                               or re.fullmatch(r"objects/[a-f0-9]{2}", name))):
                expected.add(path)
            elif (not directory and (name in {"HEAD", "config", "index", "labpilot-store", "refs/heads/main"}
                        or re.fullmatch(r"objects/[a-f0-9]{2}/[a-f0-9]{38}", name)
                        or re.fullmatch(r"objects/pack/pack-[a-f0-9]{40}\.(?:pack|idx|rev)", name))):
                expected.add(path)
            elif name in {"branches", "hooks", "info"} and directory and not any(path.iterdir()):
                expected.add(path)
    outbox = state / ".lab-notes/outbox"
    for path in inventory:
        if outbox not in path.parents:
            continue
        parts = path.relative_to(outbox).parts
        if len(parts) == 1 and path.is_dir():
            notes.day_key(parts[0])
            expected.add(path)
        elif len(parts) == 2 and path.is_file() and path.suffix == ".md":
            notes.read_draft(state, parts[0], path.stem)
            expected.add(path)
    require(set(inventory) == expected)
    return inventory


def changes_for(root, pub, host, db, purge):
    changes = rule_changes(root, pub.control(PREEXISTING_RULE) != "no",
                           pub.control("desktop/created-claude") == "yes") + hook_changes(root, db)
    inventory = purge_inventory(root, pub, host) if purge else None
    return changes, inventory


def preflight(root: Path, purge=False):
    """Verify managed artifacts and optional purge scope without changing capture."""
    with local_workspace(root) as (pub, host), local_hooks(root) as db:
        changes_for(root, pub, host, db, purge)


def replace_or_delete(path, old, new):
    if new is None:
        checked(path)
        require(path.read_bytes() == old)
        path.unlink()
    else:
        installer.replace_checked(path, old, new)


def apply_changes(changes):
    done = []
    try:
        for path, old, new in changes:
            replace_or_delete(path, old, new)
            done.append((path, old, new))
    except BaseException:
        for path, old, new in reversed(done):
            if new is None:
                with path.open("xb") as stream:
                    stream.write(old)
            else:
                installer.replace_checked(path, new, old)
        raise


def delete_inventory(root, inventory):
    # Recheck the entire inventory before deleting. Delete only the exact paths
    # preflight recognized, never recursively remove unexpected additions.
    folder = root / installer.FOLDER
    current = tree(folder)
    require(set(current) == set(inventory))
    for path, info in inventory.items():
        require(os.path.samestat(current[path], info))
    for path in sorted(inventory, key=lambda p: len(p.parts), reverse=True):
        before = inventory[path]
        directory = stat.S_ISDIR(before.st_mode)
        now = checked(path, directory=directory)
        require(os.path.samestat(now, before))
        if directory:
            path.rmdir()
        else:
            require((now.st_mtime_ns, now.st_size) == (before.st_mtime_ns, before.st_size))
            path.unlink()
    folder.rmdir()


def cleanup(root: Path, purge=False, *, recheck=None):
    """Remove verified settings and rules. Caller has already paused and revoked sharing."""
    with local_workspace(root) as (pub, host), local_hooks(root) as db:
        require(pub.control("paused") == "yes")
        changes, inventory = changes_for(root, pub, host, db, purge)
        apply_changes(changes)
        if db is not None:
            with db:
                db.executemany("DELETE FROM controls WHERE key=?", [(c,) for c in hooks.CONFIG])
        pub.set_control(REMOVED, "yes")
        if purge:
            # Refresh SQLite file metadata after the local control writes.
            inventory = purge_inventory(root, pub, host)
            if recheck:
                recheck(root)
    if purge:
        delete_inventory(root, inventory)


def restore(root: Path, clients):
    """Explicit Add of a previously removed folder; preserve its original local history."""
    require(clients in ("codex", "claude", "claude,codex", "none"))
    with local_workspace(root) as (pub, host):
        if pub.control(REMOVED) != "yes":
            return False
        require(pub.control("paused") == "yes")
        path, original = installer.instructions(root)
        extra = installer.claude_rule(root) if "claude" in clients else None
        if b"project-monitor-capture-" not in (original or b""):
            data = (original or b"") + (b"\n\n" if original else b"") + installer.BLOCK.encode()
            hooks.put(path, original, data, installer.replace_checked)
        if extra:
            installer.create_claude_rule(root)
        pub.set_control(PREEXISTING_RULE, "yes" if b"project-monitor-capture-" in (original or b"") else "no")
        pub.set_control("desktop/created-claude", "yes" if extra else "no")
        with pub.db:
            pub.db.executemany("DELETE FROM controls WHERE key=?", [(sender.REGISTRATION,), (REMOVED,)])
            pub.db.execute("INSERT OR REPLACE INTO controls VALUES ('paused','no')")
        return True
