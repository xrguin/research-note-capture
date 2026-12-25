"""Identify dedicated installation assets. Never traverse monitored projects."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import secrets
import shlex
import sqlite3
import subprocess
import sys

import desktop_support as desktop
import lifecycle_install as install
import setup_desktop as setup

REMOTE = "https://github.com/xrguin/research-note-capture.git"
BRANCH = "test/local-dashboard"
LEGACY_EOL_REVISION = "9f3963f4adbe9fabb5d2ae4d00cfe66bbd4e6c5c"
# Only the two Git control files in this revision had no EOL rule.
# Pin their exact all-CRLF variants. Never normalize a user's working tree.
LEGACY_CRLF = {
    ".gitattributes": "96c93b76829759bc765d7d733d5cfa13129c2fee7eb606ef3836e66c5fa5a1f0",
    ".gitignore": "623c9a2bc3a3163d4c13fcb28c511d53a69d6b1502f9409ded814ef3a9f3afc6",
}
KNOWN = {
    "d310a454f51afefa116f39b1e3ffb35433984e32",
    "ace2d536f42710b899b09577d68e8d6785805395",
    "41293d780923f521aab161e62ab914c5e03fd63a",
    "4c55ae37a235de5abc260b4c4cb87ae37f594ac6",
    "de3dc1b3d2d41b0c1051dafb5c736af8ce10b298",
    "108c339c2b636205a6b722bc4369ff45adfef8aa",
    "1540ac03e73032243b1dede5325ff3196a3c2f7b",
    "14255a10511f5de6b90cebb6ce380281acde7b55",
    "2b1ade43c81ebb4d12dd7c32a1d0a8185cec9123",
    "51957ad4554da556e59664088d9adfd349d96aa6",
    "e121eaec1c549a58ac18c833211055ae407e85d7",
    install.DIRECT_COMMIT, "0ea8a0a4e43ba7f5e61e62e9cd8d63011729ce7e",
    "52f297cfb57d0f68b873a909b45effe38861ccf4", "32bad93bd40074bfd487b4da67cde2898e932d8a",
    LEGACY_EOL_REVISION, "8d7221cc8bbd2350d3ee2cc6341642a75bfbfa09",
}
SOURCE_NAME = re.compile(r"\.project-monitor-client(?:-[a-f0-9]{12})?")
HEX = r"[a-f0-9]{40}"
ERRORS = (OSError, ValueError, subprocess.SubprocessError, RuntimeError, KeyError, TypeError)
check = install.check


def gui():
    return Path.home() / ".project-monitor-gui"


def legacy():
    return Path.home() / "Applications" / "research-note-capture"


def safe(path, directory=False):
    check(path.resolve() == path and setup.ordinary_path(path, directory=directory)
          and desktop.check_owner(path))


def fingerprint(path):
    info = path.lstat()
    if path.is_symlink():
        value = "link:" + os.readlink(path)
    elif path.is_dir():
        value = "directory"
    else:
        with path.open("rb") as file:
            value = hashlib.file_digest(file, "sha256").hexdigest()
    return (info.st_dev, info.st_ino, info.st_mode, value)


def tree(root, permit, *, links=False):
    """Walk only validated directories, stopping at the first unfamiliar entry."""
    safe(root, True)
    entries = {root: fingerprint(root)}

    def visit(directory):
        for child in directory.iterdir():
            rel = child.relative_to(root).as_posix()
            if links and child.is_symlink():
                check(permit(rel, False))
                if rel == "lib64":
                    check(os.readlink(child) == "lib")
                else:
                    # Python 3.14 also makes a link with the letter pi in its name.
                    check(re.fullmatch(r"bin/(?:python(?:3(?:\.\d+)?)?|\U0001d70bthon)", rel) and
                          child.resolve(strict=True) == Path(sys._base_executable).resolve(strict=True))
            else:
                folder = setup.ordinary_path(child, directory=True)
                check(permit(rel, folder))
                safe(child, folder)
                if folder:
                    visit(child)
            entries[child] = fingerprint(child)
    visit(root)
    return entries


def git(repo, *args):
    env = {k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_OPTIONAL_LOCKS="0",
               GIT_ALLOW_PROTOCOL="", GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0",
               GIT_NO_LAZY_FETCH="1", LC_ALL="C")
    from labpilot.localgit import git_executable, no_console
    executable = git_executable()
    check(executable and Path(executable).is_absolute())
    return subprocess.run([executable, "-c", "core.hooksPath="+os.devnull,
                           "-c", "core.fsmonitor=false", *args], executable=executable, cwd=repo, env=env,
                          capture_output=True, check=True, timeout=30, **no_console()).stdout


def config(repo):
    safe(repo/".git", True)
    path = repo/".git/config"
    safe(path)
    allowed = {
        "core.repositoryformatversion": {"0"}, "core.filemode": {"true","false"},
        "core.bare": {"false"}, "core.logallrefupdates": {"true"},
        "core.ignorecase": {"true","false"}, "core.precomposeunicode": {"true","false"},
        "core.symlinks": {"true","false"}, "remote.origin.url": {REMOTE}, "remote.origin.tagopt":{"--no-tags"},
        "remote.origin.fetch": {"+refs/heads/*:refs/remotes/origin/*",
                                "+refs/heads/"+BRANCH+":refs/remotes/origin/"+BRANCH},
        "branch."+BRANCH+".remote": {"origin"}, "branch."+BRANCH+".merge": {"refs/heads/"+BRANCH},
    }
    seen = set()
    for item in git(repo, "config","--file",str(path),"--no-includes","-z","--list").decode().split("\0")[:-1]:
        key,value = item.split("\n",1)
        check(key not in seen and value in allowed.get(key, ()))
        seen.add(key)
    check("remote.origin.url" in seen)
    # Preserve custom comments, including user notes in Git metadata.
    check(not re.search(r"[#;]", path.read_text(encoding="utf-8")))


# Default Git sample files have no installation-specific content.
SAMPLES = {
    "hooks/applypatch-msg.sample": "0223497a0b8b033aa58a3a521b8629869386cf7ab0e2f101963d328aa62193f7",
    "hooks/commit-msg.sample": "efc1401b0e99d1ff51494d154d98b46c1e99059bcd8bf9f73cecde19fd3eb23b",
    "hooks/fsmonitor-watchman.sample": "9159720099ad5595b8e66645cbfd47763c1e920f46e0b50ae75e642bbec57ef0",
    "hooks/post-update.sample": "81765af2daef323061dcbc5e61fc16481cb74b3bac9ad8a174b186523586f6c5",
    "hooks/pre-applypatch.sample": "e15c5b469ea3e0a695bea6f2c82bcf8e62821074939ddd85b77e0007ff165475",
    "hooks/pre-commit.sample": "57185b7b9f05239d7ab52db045f5b89eb31348d7b2177eab214f5eb872e1971b",
    "hooks/pre-merge-commit.sample": "d3825a70337940ebbd0a5c072984e13245920cdf8898bd225c8d27a6dfc9cb53",
    "hooks/pre-push.sample": "ecce9c7e04d3f5dd9d8ada81753dd1d549a9634b26770042b58dda00217d086a",
    "hooks/pre-rebase.sample": "4febce867790052338076f4e66cc47efb14879d18097d1d61c8261859eaaa7b3",
    "hooks/pre-receive.sample": "a4c3d2b9c7bb3fd8d1441c31bd4ee71a595d66b44fcf49ddb310252320169989",
    "hooks/prepare-commit-msg.sample": "e9ddcaa4189fddd25ed97fc8c789eca7b6ca16390b2392ae3276f0c8e1aa4619",
    "hooks/push-to-checkout.sample": "a53d0741798b287c6dd7afa64aee473f305e65d3f49463bb9d7408ec3b12bf5f",
    "hooks/sendemail-validate.sample": "44ebfc923dc5466bc009602f0ecf067b9c65459abfe8868ddc49b78e6ced7a92",
    "hooks/update.sample": "8d5f2fa83e103cf08b57eaa67521df9194f45cbdbcb37da52ad586097a14d106",
    "info/exclude": "6671fe83b7a07c8932ee89164d1f2793b2318058eb8b98dc5c06ee0a5a3b0ec1",
    "description": "85ab6c163d43a17ea9cf7788308bca1466f1b0a8d1cc92e26e9bf63da4062aee",
}
REFS = {"refs/heads/"+BRANCH,"refs/remotes/origin/"+BRANCH,"refs/remotes/origin/HEAD"}
FIXED = {"HEAD","index","config","packed-refs","shallow",*SAMPLES,*REFS,"logs/HEAD",
         *("logs/"+s for s in REFS)}
FOLDERS = {"branches","hooks","info","objects","objects/pack","objects/info","refs/tags",
           *(p.as_posix() for name in FIXED for p in Path(name).parents)}


def metadata(name, folder):
    if folder:
        return name in FOLDERS or bool(re.fullmatch(r"objects/[0-9a-f]{2}", name))
    return name in FIXED or bool(re.fullmatch(
        r"objects/(?:[0-9a-f]{2}/[0-9a-f]{38}|pack/pack-[0-9a-f]{40}\.(?:idx|pack|rev))",name))


def checkout(repo, revisions, *, enrolling=False, retiring=False):
    safe(repo, True)
    config(repo)
    db = repo/".git"
    entries = tree(db, metadata)
    for name, digest in SAMPLES.items():
        if db/name in entries:
            check(entries[db/name][-1] == digest)
    for path in entries:
        if path.parent != db/"objects/pack":
            continue
        base=path.with_suffix("")
        check(base.with_suffix(".idx") in entries and base.with_suffix(".pack") in entries)
        if path.suffix==".idx":
            git(repo,"verify-pack",str(path))
        if path.suffix==".rev":
            data=path.read_bytes()
            pack_hash=bytes.fromhex(base.name.removeprefix("pack-"))
            check(data.startswith(b"RIDX\x00\x00\x00\x01\x00\x00\x00\x01") and
                  data[-40:-20]==pack_hash and data[-20:]==hashlib.sha1(data[:-20]).digest())
    head = git(repo,"rev-parse","--verify","HEAD^{commit}").decode().strip()
    check(re.fullmatch(HEX, head) and (head in revisions or enrolling))
    if repo == legacy():
        check(head == install.DIRECT_COMMIT)
    elif repo.name != ".project-monitor-client":
        check(repo.name == ".project-monitor-client-"+head[:12])
    check(repo == legacy() or (repo.parent == Path.home() and SOURCE_NAME.fullmatch(repo.name)))
    for ref in git(repo,"for-each-ref","--format=%(refname) %(objectname)").decode().splitlines():
        name,revision = ref.split()
        check(name in REFS and revision in (revisions | {head}))
    for path in entries:
        if path.is_file() and path.is_relative_to(db/"logs"):
            for line in path.read_text(encoding="utf-8").splitlines():
                check(re.fullmatch(HEX+" "+HEX+r" [^\t]+\t(?:clone: from "+re.escape(REMOTE)+
                                   r"|checkout: moving from [\w./-]+ to [\w./-]+)",line))
    check(not git(repo,"fsck","--full","--no-reflogs","--unreachable","--no-progress").strip())
    staged = git(repo,"diff-index","--cached","--name-only","--no-ext-diff","-z",head)
    check(not staged)
    files = {}
    for item in git(repo,"ls-tree","-rz",head).split(b"\0")[:-1]:
        header, filename = item.split(b"\t",1)
        mode,kind,blob = header.decode().split()
        check(mode in ("100755","100644") and kind == "blob")
        files[filename.decode()] = (mode,blob)
    dirs = {p.as_posix() for name in files for p in Path(name).parents}
    def permit(name, folder):
        if name == ".git":
            return folder
        if name.startswith(".git/"):
            return repo/name in entries
        return name in (dirs if folder else files)
    snapshot = tree(repo,permit)
    converted = set()
    for name,(mode,blob) in files.items():
        path = repo/name
        check(path in snapshot and path.is_file())
        if os.name != "nt":
            check(bool(path.stat().st_mode & 0o100) == (mode == "100755"))
        data = path.read_bytes()
        if hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest() != blob:
            check(retiring and not enrolling and head == LEGACY_EOL_REVISION and
                  repo.name == ".project-monitor-client-" + head[:12] and
                  LEGACY_CRLF.get(name) == hashlib.sha256(data).hexdigest())
            converted.add(name)
    check(not converted or converted == set(LEGACY_CRLF))
    return head,snapshot


def ledger(path):
    safe(path.parent,True)
    check(desktop.check_owner(path.parent,private=True))
    if not os.path.lexists(path):
        return {}
    safe(path)
    check(desktop.check_owner(path,private=True))
    data=json.loads(path.read_bytes())
    check(type(data) is dict)
    return data


def sources(path):
    data=ledger(path)
    check(all(isinstance(k,str) and SOURCE_NAME.fullmatch(k) and isinstance(v,str)
              and re.fullmatch(HEX,v) and k in (".project-monitor-client",".project-monitor-client-"+v[:12])
              for k,v in data.items()))
    return data


def record(source, python):
    """Remember only the exact release in a private, verified source checkout."""
    source=Path(source)
    if source.parent != Path.home() or not SOURCE_NAME.fullmatch(source.name):
        return
    path=gui()/"sources.json"
    data=sources(path)
    try:
        head,_=checkout(source,KNOWN | set(data.values()),enrolling=True)
    except ERRORS:
        return  # Setup may succeed in an ordinary worktree. Never enroll it for deletion.
    if data.get(source.name)==head:
        return
    data[source.name]=head
    temp=path.with_name(".sources-"+secrets.token_hex(12))
    setup.write_exclusive(temp,json.dumps(data,sort_keys=True).encode())
    os.replace(temp,path)


def env_stamp(entries,root):
    items=sorted((p.relative_to(root).as_posix(),v) for p,v in entries.items())
    return hashlib.sha256(json.dumps(items).encode()).hexdigest()


def env_snapshot(root):
    safe(root,True)
    check(desktop.check_owner(root,private=True))
    check((root/"pyvenv.cfg").is_file())
    return tree(root,lambda name,folder: name.split("/")[0] in
                {"bin","lib","lib64","include","share","pyvenv.cfg",".gitignore"},links=True)


def record_env():
    """Explicit end-of-creation step for a new environment created exclusively for this app."""
    root=Path.home()/".project-monitor-env"
    check(os.name=="posix" and Path(sys.prefix)==root and sys.prefix!=sys.base_prefix)
    check(Path(sys.executable).parent==root/"bin")
    check(desktop.check_owner(gui(), private=True))
    safe(gui(),True)
    entries=env_snapshot(root)
    setup.write_exclusive(gui()/"environment.json",json.dumps({"stamp":env_stamp(entries,root)}).encode())


def backup(root):
    check(desktop.check_owner(root, private=True))
    children={p.name for p in root.iterdir()}
    if children=={"previous.app"}:
        app=root/"previous.app"
        names={"Contents","Contents/MacOS","Contents/Info.plist","Contents/MacOS/launcher"}
        snap=tree(app,lambda n,d:n in names)
        check(len(snap)==5 and setup.native_platform()=="mac")
        expected=plistlib.dumps(dict(CFBundleIdentifier="org.projectmonitor.desktop",
                    CFBundleName=setup.TITLE,CFBundleDisplayName=setup.TITLE,CFBundlePackageType="APPL",
                    CFBundleExecutable="launcher",CFBundleVersion="1",LSUIElement=True))
        check((app/"Contents/Info.plist").read_bytes()==expected)
        script=("#!/bin/sh\ncd "+shlex.quote(str(legacy()))+" || exit 1\nexec "+
                shlex.join(setup.dashboard_command(legacy(),install.DIRECT_PYTHON))+"\n").encode()
        check((app/"Contents/MacOS/launcher").read_bytes()==script)
    else:
        check(children=={"previous"})
        app=root/"previous"
        safe(app,True)
        safe(app/install.RECEIPT)
        rec=json.loads((app/install.RECEIPT).read_bytes())
        check(install.map_digest(rec["files"]) in install.PREVIOUS)
        install._read_manifest(app,tuple(rec["files"]))
        names={*rec["files"],install.RECEIPT,"labpilot"}
        snap=tree(app,lambda n,d:n in names)
    return {root:fingerprint(root),**snap}


def inventory():
    home=Path.home()
    items=[]
    retained=[]
    pinned={}
    parent=gui()
    verified_gui=False
    if os.path.lexists(parent):
        try:
            safe(parent,True)
            check(desktop.check_owner(parent,private=True))
            verified_gui=True
        except ERRORS:
            retained.append(parent.name)
    if verified_gui:
        path=parent/"sources.json"
        try:
            pinned=sources(path)
            if os.path.lexists(path):
                items.append(("receipt",path,{path:fingerprint(path)}))
        except ERRORS:
            retained.append(path.name)
        for root in sorted(parent.glob("rollback-*")):
            try:
                safe(root,True)
                check(re.fullmatch(r"rollback-[a-f0-9]{24}",root.name))
                items.append(("backups",root,backup(root)))
            except ERRORS:
                retained.append(root.name)
    for root in [*sorted(p for p in home.glob(".project-monitor-client*") if SOURCE_NAME.fullmatch(p.name)),legacy()]:
        if not os.path.lexists(root):
            continue
        try:
            _,entries=checkout(root,KNOWN | {pinned.get(root.name)})
            items.append(("checkouts",root,entries))
        except ERRORS:
            retained.append(root.relative_to(home).as_posix())
    env=home/".project-monitor-env"
    receipt=parent/"environment.json"
    if os.path.lexists(env) or (verified_gui and os.path.lexists(receipt)):
        try:
            check(verified_gui and setup.native_platform()!="windows")
            data=ledger(receipt)
            check(set(data)=={"stamp"} and re.fullmatch("[a-f0-9]{64}",data["stamp"]))
            entries=env_snapshot(env)
            check(env_stamp(entries,env)==data["stamp"])
            items.extend([("environment",env,entries),("receipt",receipt,{receipt:fingerprint(receipt)})])
        except ERRORS:
            if os.path.lexists(env):
                retained.append(env.name)
            if verified_gui and os.path.lexists(receipt):
                retained.append(receipt.name)
    return items,sorted(retained)


def describe(plan):
    items,retained=plan
    detail={key:sum(kind==key for kind,_,_ in items) for key in ("checkouts","backups")}
    detail.update(environment=any(kind=="environment" for kind,_,_ in items),retained=retained)
    encoded=[(kind,str(root),sorted((str(p),v) for p,v in entries.items())) for kind,root,entries in items]
    detail["stamp"]=hashlib.sha256(json.dumps([encoded,retained]).encode()).hexdigest()
    return detail


def remove_verified(kind, root, entries):
    for path in sorted(entries, key=lambda p:len(p.parts), reverse=True):
        if kind in ("backups", "checkouts"):
            safe(path, entries[path][-1]=="directory")
        check(path.parent.resolve()==path.parent and fingerprint(path)==entries[path])
        if entries[path][-1]=="directory":
            path.rmdir()
        else:
            try:
                path.unlink()
            except PermissionError:
                # Git packs can be read-only on Windows. Only change a verified Git object.
                if (os.name!="nt" or kind!="checkouts" or not path.is_relative_to(root/".git/objects")
                        or path.is_symlink() or fingerprint(path)!=entries[path]):
                    raise
                path.chmod(0o600)
                path.unlink()


def remove(plan, *, before_environment=None):
    current=inventory()
    check(describe(current)==describe(plan))
    # Keep enrollment receipts available until all data they verify has been removed.
    # Runtime verification needs the original interpreter until the launcher is gone.
    def phase(asset):
        return {"environment":1,"receipt":2}.get(asset[0],0)
    for kind,root,entries in sorted(current[0], key=phase):
        if kind in ("environment","receipt") and before_environment:
            before_environment()
            before_environment=None
        remove_verified(kind,root,entries)
    if before_environment:
        before_environment()


def native_tool(*paths):
    return next((p for p in paths if Path(p).is_file()), None)


def windows_idle(entries):
    # Exclusive native handles establish that these exact files and folders
    # are available. No process listing or unrelated paths are needed.
    try:
        import win32con
        import win32file
        import pywintypes
    except ImportError:
        return False
    try:
        for path in entries:
            # FILE_FLAG_BACKUP_SEMANTICS opens directories. OPEN_REPARSE_POINT
            # avoids following a redirected entry if a path changes during the probe.
            flags = 0x02000000 | 0x00200000
            handle = win32file.CreateFile(str(path), win32con.GENERIC_READ | 0x00010000,
                                          0, None, win32con.OPEN_EXISTING, flags, None)
            handle.Close()
    except pywintypes.error:
        return False
    return True


def upgrade_idle(root, entries):
    """Retain the candidate if process or open-handle evidence is unavailable."""
    if os.name == "nt":
        return windows_idle(entries)
    lsof = native_tool("/usr/sbin/lsof", "/usr/bin/lsof", "/bin/lsof")
    if not lsof:
        return False
    # lsof exits 1 with no output for a successful query with no matches.
    # Warnings, missing evidence or any match prevent pruning.
    result = subprocess.run([lsof, "-nP", "-t", "+D", str(root)],
                            capture_output=True, timeout=30)
    return result.returncode == 1 and not result.stdout.strip() and not result.stderr.strip()


@contextmanager
def protected_roots():
    """Read only the path columns in the two existing, locked private indexes."""
    import github_sender as sender
    import gui_actions
    with sender.registry() as registry, gui_actions.index() as selected:
        rows=[]
        if registry is not None:
            rows.extend(registry.execute("SELECT root FROM projects"))
        if selected is not None:
            rows.extend(selected.execute("SELECT root FROM selected"))
        roots=[]
        for (raw,) in rows:
            check(isinstance(raw,str) and "\0" not in raw)
            root=Path(raw)
            check(root.is_absolute() and ".." not in root.parts)
            roots.append(root)
        yield roots


def prune_upgrades(source, *, reasons=None):
    """Remove only unchanged old versions after verified setup, under its exclusive lock."""
    source=Path(source)
    check(source.is_absolute() and source.resolve()==source)
    removed=[]
    retained=[]
    parent=gui()
    try:
        safe(parent, True)
        check(desktop.check_owner(parent, private=True))
        backups=sorted(parent.glob("rollback-*"))
        checkouts=sorted(Path.home().glob(".project-monitor-client*"))
    except ERRORS:
        return removed, [parent.name]

    def includes_source(root):
        return source.is_relative_to(root) or root.is_relative_to(source)

    def idle_or_fail(root, snapshot):
        if not upgrade_idle(root,snapshot):
            raise BlockingIOError("Cannot prove exclusive access")

    def attempt(kind, root, verify, protected):
        if includes_source(root):
            return
        try:
            reason = "protected project location"
            check(not any(root.is_relative_to(p) or p.is_relative_to(root) for p in protected))
            reason = "version or files could not be verified"
            snapshot=verify(root)
            idle_or_fail(root, snapshot)
            reason = "files changed during checks"
            check(verify(root)==snapshot)
            idle_or_fail(root, snapshot)
            reason = "removal interrupted"
            remove_verified(kind,root,snapshot)
            check(not os.path.lexists(root))
            removed.append(root.name)
        except ERRORS as error:
            if reasons is not None:
                if isinstance(error, (BlockingIOError, PermissionError, subprocess.TimeoutExpired)):
                    reason = "in use or access could not be verified"
                reasons[ascii(root.name)[1:-1]] = reason
            # A failed removal may have removed some verified files. Do not
            # widen the deletion or retry an incomplete tree on later setup.
            retained.append(root.name)

    def verify_backup(root):
        check(re.fullmatch(r"rollback-[a-f0-9]{24}",root.name))
        safe(root,True)
        check({p.name for p in root.iterdir()}=={"previous"})
        return backup(root)

    try:
        pinned=sources(parent/"sources.json")
    except ERRORS:
        pinned={}
    old_names={".project-monitor-client-"+revision[:12] for revision in KNOWN}
    def verify_checkout(root):
        check(SOURCE_NAME.fullmatch(root.name))
        if root.name == ".project-monitor-client":
            # An ordinary checkout at the old generic name is ambiguous.
            # Only an exact prior dedicated-source record authorizes pruning.
            check(pinned.get(root.name) in KNOWN)
        else:
            check(root.name in old_names)
        head,snapshot=checkout(root,KNOWN,retiring=True)
        check(pinned.get(root.name,head)==head)
        return snapshot

    try:
        with protected_roots() as protected:
            for root in backups:
                attempt("backups",root,verify_backup,protected)
            for root in checkouts:
                attempt("checkouts",root,verify_checkout,protected)
    except (*ERRORS, sqlite3.Error):
        retained.extend(p.name for p in (*backups,*checkouts)
                        if not includes_source(p) and p.name not in removed)
    # The legacy generic repository path does not have a dedicated-source
    # enrollment record. Preserve it, even if the old launcher was retired.
    if not includes_source(legacy()) and os.path.lexists(legacy()):
        retained.append(legacy().name)
    return sorted(removed), sorted({ascii(name)[1:-1] for name in retained})
