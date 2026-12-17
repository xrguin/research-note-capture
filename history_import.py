"""One requested import from local logs. Never invoked by hooks, Setup or timers."""
import argparse
import hashlib
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
if HERE.name == "capture" and HERE.parent.name == "member_setup":
    sys.path.insert(0, str(HERE.parent.parent))
import history_preview as local
import conversation_hooks as hooks
import github_sender as sender
import relay_sender as relay
from codex_note import session_label
from labpilot.engine import encode
from relay_sender import require

MAX_BYTES = 128 * 1024 * 1024
MAX_PAIRS = 10000


def utc(value):
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def boundary(root, first):
    # These three files are created once by install_capture, never rewritten by
    # upgrade. Do not substitute the newest helper's date or the first chat.
    folder = root / ".project-monitor"
    repo = root / sender.STATE / "entries.git"
    markers = [folder / ".gitignore", repo / "config", repo / "labpilot-store"]
    times = [local.info(p, marker_root=folder)[3] for p in markers]
    require(markers[0].read_bytes() == b"*\n" and times[0] <= times[1] <= times[2])
    require(times[2] - times[0] < 300 * 10**9)
    require(markers[-1].read_bytes() == f"labpilot-v1\n{repo}\n".encode() +
            hashlib.sha256(markers[1].read_bytes()).digest())
    bound = datetime.fromtimestamp(min(times)//10**9, timezone.utc)
    require(bound <= datetime.now(timezone.utc))
    return min(bound, first) if first else bound


def folder_identity(root, options):
    home = Path.home()
    workspace, clients, first = local.scope(root, home, options.project)
    require(options.workspace == workspace and clients)
    registry = home / ".project-monitor-sender/registry.sqlite"
    (account, origin, pin), = local.query(registry,
        "SELECT sender.id,relay.origin,destination.pin FROM sender CROSS JOIN relay CROSS JOIN destination "
        "WHERE relay.id=1 AND relay.confirmed=1")
    require(origin == options.origin and pin == encode(relay.destination(origin, account)))
    pub = root / sender.STATE / "publisher.sqlite"
    controls = dict(local.query(pub, "SELECT key,value FROM controls WHERE key IN (?,?,?,?,?,?,?)",
        (sender.REGISTRATION, sender.CHAT_EPOCH, sender.AUTO_GRANT, sender.AUTO_WINDOW, sender.CHAT_GRANT,
         "pause-epoch", sender.EXTRA_GRANT)))
    commands = dict(local.query(root / hooks.DB, "SELECT key,value FROM controls WHERE key IN ('claude','codex')"))
    require(all(hooks.installed(root, c, commands[c], from_timer=True) for c in clients))
    require(not controls.get(sender.CHAT_GRANT) and not controls.get(sender.EXTRA_GRANT))
    enrollment = hooks.fingerprint(controls.get(sender.REGISTRATION), controls.get(sender.CHAT_EPOCH))
    identity = hooks.fingerprint(origin, account, options.project, workspace, str(root), enrollment,
                                 controls.get("pause-epoch"), {c: commands[c] for c in clients})
    require(controls[sender.AUTO_GRANT].startswith(identity + "/") and int(controls[sender.AUTO_WINDOW]) > 0)
    stamp = hooks.fingerprint(controls[sender.AUTO_GRANT], controls[sender.AUTO_WINDOW], enrollment,
                              controls.get("pause-epoch"))
    cutoff = boundary(root, first)
    before = getattr(options, "before", None)
    if before is not None:
        require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", before))
        cutoff = min(cutoff, local.instant(before))
    return account, stamp, sorted(clients), cutoff


def build_pair(root, options, client, session, row):
    ask, end, question, answer = row
    require(hooks.allowed(question) and hooks.allowed(answer))
    require(all(not re.search(r"[\x00-\x08\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069]", v)
                for v in (question, answer)))
    label = session_label(root / sender.STATE, client, session)
    thread = relay.thread_id(options.workspace, label)
    asked = utc(ask)
    # Stable across jobs and restarts. A different answer for this turn conflicts.
    item = relay._sha("|".join(("native-v1", options.workspace, client, thread, asked)))
    return relay.chat_payload(options.workspace, options.project, thread, item, client,
                              asked, utc(end), question, answer)


def snapshot(root, options):
    identity = folder_identity(root, options)
    account, stamp, clients, cutoff = identity
    pairs, results, used = {}, {}, 0
    for client in ("claude", "codex"):
        if client not in clients:
            results[client] = dict(status="hooks_disabled", eligible=0)
            continue
        try:
            files, partial = local.sources(root, Path.home(), client)
        except local.INVALID:
            results[client] = dict(status="source_unavailable", eligible=0)
            continue
        # Report the invoking thread only when the client exposes a valid ID.
        # It never determines a path, widens the index query or goes to the relay.
        current_id = os.environ.get("CODEX_THREAD_ID", "") if client == "codex" else ""
        thread = {"status": "not_in_folder_index" if local.UUID.fullmatch(current_id) else "unavailable"}
        counts, seen, skips = Counter(), set(), Counter()
        for session, path in sorted(files, key=lambda f: str(f[0])):
            selected = []
            try:
                local.check(session not in seen)
                seen.add(session)
                scanned = local.scan(client, session, path, root, Path.home(), cutoff, collect=selected)
                counts.update(scanned)
            except local.INVALID as exc:
                skips[local.skip_reason(exc)] += 1
                counts["skipped_files"] += 1
                if current_id and current_id == session:
                    thread = {"status": "skipped", "reason": local.skip_reason(exc)}
                continue
            eligible_before, duplicates_before = counts["eligible"], counts["duplicates"]
            for row in selected:
                try:
                    data, digest = build_pair(root, options, client, session, row)
                except (relay.DeliveryError, ValueError, UnicodeError):
                    counts["excluded_pairs"] += 1
                    counts["filter_delivery_policy_or_size"] += 1
                    continue
                item = data["item"]
                if item in pairs:
                    require(pairs[item][1] == digest)
                    counts["duplicates"] += 1
                    continue
                used += len(encode(data).encode())
                require(used <= MAX_BYTES and len(pairs) < MAX_PAIRS)
                pairs[item] = (data, digest)
                counts["eligible"] += 1
            if current_id == session:
                added = counts["eligible"] - eligible_before
                repeated = counts["duplicates"] - duplicates_before
                thread = dict(status="read", eligible=added, duplicates=repeated,
                              at_or_after_cutoff=scanned["at_or_after_cutoff"],
                              incomplete=scanned["incomplete"],
                              filtered=scanned["excluded_pairs"] + len(selected) - added - repeated)
        ignored = {k[8:]: v for k, v in counts.items() if k.startswith("ignored_")}
        filters = {k[7:]: v for k, v in counts.items() if k.startswith("filter_")}
        status = "partial" if partial or skips or ignored else "ok" if files else "no_matching_files"
        results[client] = dict(status=status, eligible=counts["eligible"], skipped_files=counts["skipped_files"],
                               listed=len(files), read=counts["sessions"], recovered_files=counts["recovered_files"],
                               skip_reasons=dict(skips), ignored_records=ignored, unlinked_pairs=counts["unlinked_pairs"],
                               incomplete=counts["incomplete"], at_or_after_cutoff=counts["at_or_after_cutoff"],
                               filtered=counts["excluded_pairs"], filter_reasons=filters, duplicates=counts["duplicates"])
        if client == "codex":
            results[client]["index_wal_unread"] = bool(partial)
            results[client]["current_thread"] = thread
    require(folder_identity(root, options) == identity)
    ordered = sorted(pairs.values(), key=lambda pair:(pair[0]["asked"], pair[0]["item"]))
    seal = hooks.fingerprint("native-v1", account, stamp, clients, options.origin, options.project,
                             options.workspace, options.version, options.job, utc(cutoff),
                             [(p["item"], d) for p, d in ordered])
    return dict(project=options.project, before_utc=utc(cutoff), clients=results,
                total=len(ordered), snapshot=seal), ordered, identity


@contextmanager
def current(root, options, identity):
    # Hold both locks for one request only. A stop or a settings change blocks the next.
    with sender.registry() as db:
        require(db is not None and sender.sender_id(db) == identity[0])
        project, = db.execute("SELECT alias,root,label,origin,baseline,discussion FROM projects WHERE root=?",
                              (str(root),)).fetchall()
        require((project[0], project[3]) == (options.project, options.workspace))
        require(db.execute("SELECT pin FROM destination").fetchall() ==
                [(encode(relay.destination(options.origin, identity[0])),)])
        (fingerprint,), = db.execute("SELECT fingerprint FROM relay WHERE id=1 AND origin=? AND confirmed=1",
                                     (options.origin,)).fetchall()
        with sender.workspace(root / sender.STATE, lock_timeout=3) as (pub, host):
            def check():
                auth, clients = relay.auto_identity(pub, host, identity[0], project, options.origin)
                require(clients == identity[2] and pub.control(sender.AUTO_GRANT).startswith(auth + "/"))
                require(hooks.automatic_stamp(pub) == identity[1] and
                        not pub.control(sender.CHAT_GRANT) and not pub.control(sender.EXTRA_GRANT))
            check()
            yield fingerprint, check


def upload(root, options, report, pairs, identity):
    require(options.approve == report["snapshot"] and len(pairs) == report["total"] > 0)
    base = dict(project=options.project, workspace=options.workspace, job=options.job,
                version=options.version, snapshot=options.approve)
    with current(root, options, identity) as (fingerprint, check):
        token = relay.keyring(options.origin, identity[0], fingerprint)
        state = relay.request(options.origin, "native-begin", token,
                              dict(base, total=len(pairs), cutoff=report["before_utc"]), check)
    require(set(state) == {"job", "processed", "existing"} and state["job"] == options.job and
            all(type(state[k]) is int for k in ("processed", "existing")) and
            0 <= state["existing"] <= state["processed"] <= len(pairs))
    existing = state["existing"]
    for position in range(state["processed"], len(pairs)):
        data, expected = pairs[position]
        if position > state["processed"]:
            time.sleep(3)  # stay below the existing shared per-device rate limit
        with current(root, options, identity) as (active, check):
            require(active == fingerprint)
            result = relay.request(options.origin, "native-chat", token,
                                   dict(data, **base, position=position), check)
            check()
            require(result == dict(item=data["item"], digest=expected, processed=position+1,
                                   existing=result.get("existing")) and type(result["existing"]) is int and
                    existing <= result["existing"] <= min(existing+1, position+1))
            existing = result["existing"]
    return dict(project=options.project, verified=len(pairs), existing=existing, added=len(pairs)-existing)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for field in ("project", "workspace", "origin", "job"):
        parser.add_argument("--"+field, required=True)
    parser.add_argument("--version", type=int, required=True)
    parser.add_argument("--before", help="earlier exclusive UTC ceiling for a verified original installation")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true", help="offline counts and snapshot fingerprint only")
    mode.add_argument("--approve", metavar="SNAPSHOT", help="send exactly the reviewed snapshot for this one job")
    options = parser.parse_args()
    require(sys.flags.isolated and sys.dont_write_bytecode and 0 < options.version < 2**53)
    require(re.fullmatch("[a-f0-9]{24}", options.workspace) and re.fullmatch("[a-f0-9]{32}", options.job))
    require(re.fullmatch("[A-Za-z0-9][A-Za-z0-9_-]{0,39}", options.project))
    require(options.preview or re.fullmatch("[a-f0-9]{64}", options.approve))
    relay.validate(options.origin)
    if options.preview:
        sys.addaudithook(local.offline)
    root = Path.cwd()
    report, pairs, identity = snapshot(root, options)
    if options.preview:
        print(json.dumps(report))
    else:
        print(json.dumps(upload(root, options, report, pairs, identity)))


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt):
        sys.exit("Import stopped. Check project identity, consent, installation date and request status. "
                 "Preview again if the snapshot changed. Verified uploads stay saved.")
