#!/usr/bin/env python3
"""Record one structured research milestone from the active agent turn, offline."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from labpilot import notes
from labpilot.localgit import offline_only
from single_user import WorkspaceBusy, _now, check_folder, record_draft, workspace

STATE = ROOT / ".research-notes"
ENROLLMENT = "codex-notes-v1"
EVENTS = ("question", "discussion", "result", "failure", "decision", "direction", "correction", "evidence")
LABEL = re.compile("(claude|codex|antigravity)-[0-9a-f]{16}")
CHAT = re.compile("[a-z][a-z0-9-]{0,23}|" + LABEL.pattern)
LOCK_WAIT = 5
REF = re.compile(r"(\d{4}-\d{2}-\d{2})/(CX-[a-f0-9]{20})/r([1-9][0-9]{0,8})")
OPEN = {"method": "No test yet.", "evidence": "No observations yet.",
        "limits": "The question is open.", "finding": "Open question. No result yet."}


class CaptureConflict(ValueError):
    """Only fixed messages without note contents are safe to display."""


def conversation_label(agent=None):
    """Use only process-provided IDs. Missing or ambiguous IDs cannot establish ownership."""
    ids = {"claude": os.environ.get("CLAUDE_CODE_SESSION_ID"),
           "codex": os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SESSION_ID"),
           "antigravity": os.environ.get("ANTIGRAVITY_CONVERSATION_ID")}
    if agent in (None, "detect"):
        available = [name for name, value in ids.items() if value]
        if not available and agent is None:
            return None  # Backwards-compatible CLI use outside an agent.
        if len(available) != 1:
            raise CaptureConflict("Missing or ambiguous session. Use --auto-chat claude, codex or antigravity.")
        agent = available[0]
    if agent == "antigravity" and os.environ.get("ANTIGRAVITY_ROOT_CONVERSATION_ID") not in (None, "", ids[agent]):
        raise CaptureConflict("Only the main chat saves notes.")
    return session_label(STATE, agent, ids.get(agent))


def session_label(state, agent, native):
    """Give a native hook and the corresponding structured notes the same local label."""
    if (agent not in ("claude", "codex", "antigravity") or not isinstance(native, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", native)):
        raise CaptureConflict("Agent session ID unavailable. Check this client's shell support.")
    # Never propagate the native ID to the note, helper output or any sender field.
    scope = json.dumps(["local-chat-v1", str(state), agent, native]).encode()
    return agent + "-" + hashlib.sha256(scope).hexdigest()[:16]


def _chat(value):
    if not isinstance(value, str) or not CHAT.fullmatch(value) or notes.CREDENTIAL.search(value):
        raise ValueError("Invalid local chat label")
    return value


def _assignment(pub, slot, current):
    # Local only. Do not put a label in draft fields, the entry ID or sender data.
    raw = pub.control("capture-chat/" + slot)
    if raw is None:
        return None, None
    pair = json.loads(raw)
    if (not isinstance(pair, list) or len(pair) != 2 or type(pair[1]) is not int
            or not 1 <= pair[1] <= current):
        raise ValueError("Invalid local assignment")
    return _chat(pair[0]), pair[1]


def summary(pub):
    """Count accepted helper captures without reading drafts or printing note text."""
    result = dict(investigations=0, revisions=0, unlabeled_revisions=0, chats={})
    for key, rev in pub.db.execute("SELECT key,value FROM controls WHERE key GLOB 'codex/*' ORDER BY key"):
        slot = key.removeprefix("codex/")
        if not REF.fullmatch(f"{slot}/r{rev}"):
            raise ValueError("Invalid local reference")
        rev = int(rev)
        label, since = _assignment(pub, slot, rev)
        result["investigations"] += 1
        result["revisions"] += rev
        result["unlabeled_revisions"] += since - 1 if label else rev
        if label:
            counts = result["chats"].setdefault(label, dict(investigations=0, revisions=0))
            counts["investigations"] += 1
            counts["revisions"] += rev - since + 1
    return result


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("Duplicate field")
    return dict(pairs)


def _fields(stream):
    raw = stream.read(notes.MAX_BYTES + 1)
    if len(raw) > notes.MAX_BYTES:
        raise ValueError("Input too large")
    fields = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    if (not isinstance(fields, dict) or not fields or "decision" in fields
            or set(fields) - {"title", "decision_needed", *notes.FIELDS}
            or not all(isinstance(v, str) for v in fields.values())):
        raise ValueError("Expected structured note fields")
    if "decision_needed" in fields:
        fields["decision"] = fields.pop("decision_needed")
    return fields


def _markdown(event, fields, previous):
    if event in ("result", "failure") and not {*OPEN, "next"} <= fields.keys():
        raise ValueError("Results need observations and limitations")
    if event == "evidence" and (not previous or set(fields) != {"evidence"}):
        raise ValueError("Expected an evidence-only update")
    if event == "correction" and not previous:
        raise ValueError("Identify the entry to correct")
    if previous is None:
        base = {"source": "None supplied", "url": "None supplied", "review": "Unverified",
                "code": "Not committed", "decision": ""}
        if event == "question":
            base.update(OPEN)
    else:
        base = notes.parse_draft(previous)
    if event == "discussion":
        if (not previous or not fields.get("idea")
                or set(fields) - {"idea", "next", "finding", "decision"}):
            raise ValueError("A discussion adds a short follow-up to an existing note")
        # The caller supplies just the new point. Never truncate earlier discussion.
        point = fields["idea"]
        if point != point.strip():
            raise ValueError("Invalid discussion")
        old = base["idea"]
        if old != point and not old.endswith(" " + point):
            point = old + " " + point
        else:
            point = old
        if len(point) > 1200:
            raise CaptureConflict("Discussion too long. No text was truncated. Review locally.")
        fields = {**fields, "idea": point}
    data = notes.valid_content({**base, **fields})
    lines = ["# " + data["title"], ""]
    for name in notes.FIELDS:
        label = "URL" if name == "url" else name.title()
        lines.append(f"- **{label}** {data[name] or 'None'}")
    draft = "\n".join(lines) + "\n"
    notes.parse_draft(draft)
    return draft


def _ready(pub, host, *, allow_unbound=False):
    check_folder(pub, allow_unbound=allow_unbound)
    if pub.control(ENROLLMENT) != "enabled" or host.publication_blocker():
        raise ValueError("Workspace unavailable")


def _previous(pub, host, day, entry, revision):
    """Refuse manual slots, unsaved edits, stale references and held or withdrawn notes."""
    slot = day + "/" + entry
    if pub.control(slot):
        raise ValueError("Unavailable slot")
    owner = pub.control("codex/" + slot)
    row = host._record((pub.author, pub.project, day, entry))
    last = pub.db.execute("SELECT rev,fingerprint FROM queue WHERE slot=? AND accepted=1 "
                          "ORDER BY rev DESC LIMIT 1", (slot,)).fetchone()
    try:
        draft = notes.read_draft(pub.root, day, entry)
    except FileNotFoundError:
        if not revision and owner is None and row is None and last is None:
            return None, 0
        raise ValueError("Missing prior draft") from None
    if (not row or not row[0] or row[2] or not last or owner != str(row[1])
            or last != (row[1], hashlib.sha256(draft.encode()).hexdigest())):
        raise ValueError("Manual or stale entry")
    if revision and row[1] != revision:
        raise CaptureConflict("Stale reference. Review the latest revision before updating.")
    return draft, row[1]


def capture(pub, host, event, ref, stream, now, *, chat=None, check=False):
    """The caller holds the exclusive workspace lock for validation, save and import."""
    _ready(pub, host)
    if event not in EVENTS:
        raise ValueError("Unsupported milestone")
    if chat is not None:
        _chat(chat)
    fields = _fields(stream)
    if ref is not None:
        match = REF.fullmatch(ref)
        if not match:
            raise ValueError("Invalid entry reference")
        day, entry, revision = match.groups()
        day, revision = notes.day_key(day), int(revision)
    else:
        day, revision = notes.day_key(now[:10]), 0
        # Retrying the same new investigation must not create another entry.
        identity = json.dumps([fields.get("title"), fields.get("question")]).encode()
        entry = "CX-" + hashlib.sha256(identity).hexdigest()[:20]
    previous, current = _previous(pub, host, day, entry, revision)
    slot = day + "/" + entry
    owner, _ = _assignment(pub, slot, current)
    if owner and owner != chat:
        raise CaptureConflict("Chat label mismatch. Leave this investigation with its original chat.")
    draft = _markdown(event, fields, previous if ref else None)
    if previous == draft:
        if not check:
            host.prepare(now)
        return f"{day}/{entry}/r{current} unchanged"
    if current and not ref:
        raise CaptureConflict("Existing investigation. Review the original reference before updating.")
    _ready(pub, host)
    if check:
        return "Valid draft. Nothing saved."
    path = pub.root / ".lab-notes" / "outbox" / day / (entry + ".md")
    notes.save(path, draft)
    if not record_draft(pub, host, day, entry, now):
        raise ValueError("Unexpected record state")
    # Commit the reference and its local attribution together. Older revisions
    # retain unknown provenance when continuing a pre-upgrade investigation.
    with pub.db:
        pub.db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)", ("codex/" + slot, str(current + 1)))
        if chat and not owner:
            pub.db.execute("INSERT INTO controls VALUES (?,?)",
                           ("capture-chat/" + slot, json.dumps([chat, current + 1])))
    host.prepare(now)
    return f"{day}/{entry}/r{current + 1} recorded"


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices=("init", "status", *EVENTS))
    parser.add_argument("--update", metavar="DATE/ID/rN")
    labels = parser.add_mutually_exclusive_group()
    labels.add_argument("--chat", help="manual label for continuing older investigations")
    labels.add_argument("--auto-chat", choices=("detect", "claude", "codex", "antigravity"),
                        help="require a local session label for status or a capture")
    parser.add_argument("--check", action="store_true", help="validate a proposed note without saving")
    parser.add_argument("--summary", action="store_true", help="show local capture counts with status")
    args = parser.parse_args()
    if args.action not in EVENTS and (args.update is not None or args.chat is not None or args.check):
        parser.error("Use --update, --chat and --check only with a milestone")
    if args.summary and args.action != "status":
        parser.error("Use --summary only with status")
    if args.auto_chat and (args.action == "init" or args.summary):
        parser.error("Use --auto-chat with a milestone or plain status")
    try:
        if Path.cwd() != ROOT.parent:
            raise ValueError("Run from the exact research project root")
        if Path(__file__).absolute() != Path(__file__).resolve():
            raise ValueError("Run the project-local helper without links")
        init = ("Researcher", "Project-monitor") if args.action == "init" else None
        # Never wait for a writer's stdin while holding the exclusive lock.
        chat = args.chat
        if args.action in EVENTS or args.auto_chat:
            if chat is None:
                chat = conversation_label(args.auto_chat)
            elif LABEL.fullmatch(chat):
                raise CaptureConflict("Use --auto-chat for an automatic label, never copy one.")
        if args.action in EVENTS:
            stream = io.BytesIO(sys.stdin.buffer.read(notes.MAX_BYTES + 1))
        with workspace(STATE, initialize=init, lock_timeout=0 if init else LOCK_WAIT,
                       allow_unbound=args.action == "status") as (pub, host):
            if init:
                pub.set_control(ENROLLMENT, "enabled")
            if args.action in ("init", "status"):
                _ready(pub, host, allow_unbound=args.action == "status")
                if not check_folder(pub, allow_unbound=True):
                    raise CaptureConflict("Folder requires an explicit helper update before capture.")
                if args.summary:
                    print(json.dumps(summary(pub), sort_keys=True))
                elif args.auto_chat:
                    print("Ready for offline notes. Local label:", chat)
                else:
                    print("Ready for offline notes")
            else:
                print(capture(pub, host, args.action, args.update, stream, _now(),
                              chat=chat, check=args.check))
    except WorkspaceBusy:
        parser.exit(2, "Workspace busy. Nothing saved. Retry the same request after the other writer finishes.\n")
    except CaptureConflict as exc:
        parser.exit(1, f"Stopped. {exc}\n")
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError, KeyError):
        # Never echo note text, parser output, paths or the contents of a failed command.
        parser.exit(1, "Stopped. Check local note status, input and revision before retrying.\n")


if __name__ == "__main__":
    sys.addaudithook(offline_only)
    main()
