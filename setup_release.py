"""Run a pinned Project Monitor setup from a clean, dedicated checkout."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import secrets
import sys
import time

SOURCE = Path(__file__).resolve().parent
sys.path.insert(0, str(SOURCE))
import cleanup_assets as assets
import lifecycle_install as install
import setup_desktop as setup

READY_TIMEOUT = 75


def verify_source(source, revision):
    if not re.fullmatch(assets.HEX, revision) or source != Path.home()/(".project-monitor-client-" + revision[:12]):
        raise setup.SetupError("PM-SOURCE: Use the exact Setup revision and its dedicated home folder.")
    try:
        head, _ = assets.checkout(source, {revision})
        install.check(head == revision)
    except assets.ERRORS:
        raise setup.SetupError("PM-SOURCE: Cannot verify the exact checkout. Preserve local changes and check the original source.") from None


@contextmanager
def release_lock():
    parent = install.location().parent
    parent.mkdir(mode=0o700, exist_ok=True)
    install.private_directory(parent, "local app folder")
    lock = parent/".upgrading"
    try:
        lock.mkdir(mode=0o700)
    except FileExistsError:
        raise setup.SetupError("PM-BUSY: Another setup is active or needs review. Keep its files.") from None
    identity = lock.lstat()
    try:
        yield lock
    finally:
        if os.path.samestat(lock.lstat(), identity):
            try:
                lock.rmdir()
            except OSError:
                raise setup.SetupError("PM-BUSY: The setup folder contains unexpected files. Keep them for review.") from None


def validate_runtime(source, python, instance):
    state, receipt, _ = install.inspect_install(source, python)
    if (state != "Already current" or not receipt or receipt["instance"] != instance
            or install.verify(install.location()) is None):
        raise setup.SetupError("PM-VERIFY: The runtime or launcher changed. Previous copies retained.")


def await_chrome(runtime, python, system, lock, instance):
    # The installed server writes a one-use local receipt only after the new
    # page authenticates, loads its folder list and enables Add Project.
    probe = secrets.token_hex(24)
    path = lock/probe
    setup.spawn_dashboard(runtime, python, system, probe=probe)
    deadline = time.monotonic() + READY_TIMEOUT
    while True:
        if path.exists() and setup.ordinary_path(path) and path.read_bytes() == instance.encode("ascii"):
            path.unlink()
            return
        if time.monotonic() >= deadline:
            break
        time.sleep(.15)
    raise setup.SetupError("PM-CHROME: No ready signal from the new dashboard. Old copies retained. Retry the same Setup prompt.")


def apply_release(source, revision, python, system, *, new_env=False):
    local, delivery = setup.prerequisites(source, python, system)
    if local or delivery:
        for issue in local + delivery:
            print(issue)
        raise setup.SetupError("PM-CHECK: Resolve prerequisites before installing.")
    verify_source(source, revision)
    status, old, _ = install.inspect_install(source, python)
    print("Preflight only:", status, flush=True)
    with release_lock() as lock:
        state, existing, _ = install.inspect_install(source, python)
        install.check((state, existing) == (status, old), "PM-VERIFY: Installation changed during preflight.")
        runtime = install.install(source, python)
        setup.install_launcher(runtime, python, system, Path.home())
        instance = install.manifest(runtime)["instance"]
        validate_runtime(source, python, instance)
        assets.record(source, python)
        if new_env:
            assets.record_env()
        print("Checking the new Chrome window. Wait for setup to finish.", flush=True)
        await_chrome(runtime, python, system, lock, instance)
        verify_source(source, revision)
        validate_runtime(source, python, instance)
        reasons = {}
        removed, retained = assets.prune_upgrades(source, reasons=reasons)
        validate_runtime(source, python, instance)
        print("Already current. Verified runtime, launcher and Chrome ·", revision[:12])
        print("Removed verified obsolete copies:", len(removed))
        for name in removed:
            print("Removed:", name)
        if retained:
            for name in retained:
                print("Retained:", name, "-", reasons.get(name, "could not verify safe removal"))
            print("PM-RETAINED: Installation verified. Cleanup incomplete. Preserve the remaining files.")
            return 2
    print("PM-READY: Local controls · 20.1 verified. Upgrade cleanup complete.")
    return 0


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", help="Full revision supplied by the Setup page")
    parser.add_argument("--new-private-env", action="store_true", help="Register a newly created dedicated Mac environment.")
    args = parser.parse_args(argv)
    try:
        if not sys.flags.isolated or not sys.flags.dont_write_bytecode:
            raise setup.SetupError("Use the approved interpreter with -I -B.")
        system = setup.native_platform()
        python = setup.console_python(sys.executable, system)
        if args.new_private_env and system != "mac":
            raise setup.SetupError("Only newly created dedicated Mac environments can be registered.")
        return apply_release(SOURCE, args.revision, python, system, new_env=args.new_private_env)
    except setup.SetupError as error:
        print("Project Monitor setup:", error, file=sys.stderr)
    except assets.ERRORS:
        print("PM-INCOMPLETE: Setup or cleanup could not finish. Preserve the installation and retry after active work finishes.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
