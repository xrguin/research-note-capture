"""Use original Git data for a Windows checkout in an isolated temporary home."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import cleanup_assets as assets

REVISION = "9f3963f4adbe9fabb5d2ae4d00cfe66bbd4e6c5c"


def stage(bundle):
    # Use the existing local checkout only. No network or extra branches in it.
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["git", "init", "--bare", "--quiet", "--template=", tmp], check=True)
        ref = "refs/heads/" + assets.BRANCH
        subprocess.run(["git", "-C", tmp, "fetch", "-q", "--no-tags", str(HERE), REVISION+":"+ref], check=True)
        subprocess.run(["git", "-C", tmp, "bundle", "create", str(bundle), ref], check=True)


def run(bundle):
    if os.name == "nt":
        from win32com.shell import shell, shellcon
        tempfile.tempdir = shell.SHGetFolderPath(0, shellcon.CSIDL_LOCAL_APPDATA, 0, 0)
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()/"Temporary login"
        home.mkdir(mode=0o700)
        os.environ.update(HOME=str(home), USERPROFILE=str(home), GIT_CONFIG_NOSYSTEM="1",
                          GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="file")
        assert Path.home() == home and home != Path.cwd()
        assets.gui().mkdir(mode=0o700)
        old = home/(".project-monitor-client-"+REVISION[:12])
        subprocess.run(["git", "-c", "core.autocrlf=true", "-c", "url."+str(bundle)+".insteadOf="+assets.REMOTE,
                        "clone", "-q", "--template=", "--no-tags", "--branch", assets.BRANCH,
                        "--single-branch", assets.REMOTE, str(old)], cwd=home, check=True)
        assert assets.git(old, "rev-parse", "HEAD").strip().decode() == REVISION
        converted = []
        for filename in assets.git(old, "ls-files", "-z").split(b"\0")[:-1]:
            data = (old/filename.decode()).read_bytes()
            expected = assets.git(old, "show", "HEAD:"+filename.decode())
            if data != expected:
                assert data == expected.replace(b"\n", b"\r\n")
                converted.append(filename)
        assert sorted(converted) == [b".gitattributes", b".gitignore"], converted
        print("Verified exactly two CRLF metadata files from the legacy checkout", flush=True)
        try:
            assets.checkout(old, {REVISION})
        except ValueError:
            pass
        else:
            raise AssertionError("Active source verification must stay byte exact")
        # Report class of handle failure only, never local paths.
        if os.name == "nt":
            for path in [old, *old.rglob("*")]:
                if not assets.windows_idle([path]):
                    print("Busy or denied:", "directory" if path.is_dir() else "file",
                          "Git object" if path.is_relative_to(old/".git/objects") else "ordinary",
                          "readonly", bool(path.stat().st_file_attributes & 1), flush=True)
                    break
        for target in [old/".gitignore", old/".gitattributes", old/"dashboard.py"]:
            original = target.read_bytes()
            for altered in (original+b" ", original.replace(b"\r\n", b"\n", 1) if target.name.startswith(".") else original.replace(b"\n", b"\r\n")):
                assert altered != original
                target.write_bytes(altered)
                assert assets.prune_upgrades(HERE) == ([], [old.name])
                assert target.read_bytes() == altered
                target.write_bytes(original)
        rules = old/".gitattributes"
        original = rules.read_bytes()
        rules.write_bytes(original.replace(b"\r\n",b"\n"))
        assert assets.prune_upgrades(HERE) == ([], [old.name])
        rules.write_bytes(original)
        with rules.open("rb") as held:
            assert assets.prune_upgrades(HERE) == ([], [old.name])
            assert held.read() == original
        assert assets.prune_upgrades(HERE) == ([old.name], [])
        assert not old.exists()
        print("PASS removed only the verified, idle historical checkout")


if __name__ == "__main__":
    target = HERE/"legacy.bundle"
    if sys.argv[1:] == ["--stage"]:
        stage(target)
    elif sys.argv[1:] == ["--verify"]:
        run(target)
    else:
        raise SystemExit("Use --stage or --verify on an isolated runner.")
