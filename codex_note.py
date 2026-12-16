#!/usr/bin/env python3
"""Record one structured research milestone from the active Codex turn, offline."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from labpilot import notes
from labpilot.localgit import offline_only
from single_user import _now, record_draft, workspace

STATE = ROOT / ".research-notes"
ENROLLMENT = "codex-notes-v1"
EVENTS = ("question", "result", "failure", "decision", "direction", "correction", "evidence")
REF = re.compile(r"(\d{4}-\d{2}-\d{2})/(CX-[a-f0-9]{20})/r([1-9][0-9]{0,8})")
OPEN = {"method": "No test yet.", "evidence": "No observations yet.",
        "limits": "The question is open.", "finding": "Open question. No result yet."}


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
    data = notes.valid_content({**base, **fields})
    lines = ["# " + data["title"], ""]
    for name in notes.FIELDS:
        label = "URL" if name == "url" else name.title()
        lines.append(f"- **{label}** {data[name] or 'None'}")
    draft = "\n".join(lines) + "\n"
    notes.parse_draft(draft)
    return draft


def _ready(pub, host):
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
            or last != (row[1], hashlib.sha256(draft.encode()).hexdigest())
            or (revision and row[1] != revision)):
        raise ValueError("Manual or stale entry")
    return draft, row[1]


def capture(pub, host, event, ref, stream, now):
    """The caller holds the exclusive workspace lock for validation, save and import."""
    _ready(pub, host)
    if event not in EVENTS:
        raise ValueError("Unsupported milestone")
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
    draft = _markdown(event, fields, previous if ref else None)
    if previous == draft:
        host.prepare(now)
        return f"{day}/{entry}/r{current} unchanged"
    if current and not ref:
        raise ValueError("Use the original reference to update")
    _ready(pub, host)
    path = pub.root / ".lab-notes" / "outbox" / day / (entry + ".md")
    notes.save(path, draft)
    if not record_draft(pub, host, day, entry, now):
        raise ValueError("Unexpected record state")
    pub.set_control("codex/" + day + "/" + entry, str(current + 1))
    host.prepare(now)
    return f"{day}/{entry}/r{current + 1} recorded"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "status", *EVENTS))
    parser.add_argument("--update", metavar="DATE/ID/rN")
    args = parser.parse_args()
    if args.update is not None and args.action in ("init", "status"):
        parser.error("Only a research milestone can update a note")
    try:
        init = ("Researcher", "Project-monitor") if args.action == "init" else None
        with workspace(STATE, initialize=init) as (pub, host):
            if init:
                pub.set_control(ENROLLMENT, "enabled")
            if args.action in ("init", "status"):
                _ready(pub, host)
                print("Ready for offline notes")
            else:
                print(capture(pub, host, args.action, args.update, sys.stdin.buffer, _now()))
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError, KeyError):
        # Never echo note text, parser output, paths or the contents of a failed command.
        parser.exit(1, "Stopped. Check local note status, input and revision before retrying.\n")


if __name__ == "__main__":
    sys.addaudithook(offline_only)
    main()
