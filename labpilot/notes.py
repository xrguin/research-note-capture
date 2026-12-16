"""A deliberately small Markdown interchange format for the offline pilot."""

from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
import json
import os
import re
import stat
import tempfile


FIELDS = ("question", "idea", "method", "evidence", "limits", "source", "url",
          "review", "code", "finding", "next", "decision")
SUMMARY = ("finding", "next", "decision")
MAX_BYTES = 16_384
# Demonstration checks only. A pattern match cannot make real research safe to share.
CREDENTIAL = re.compile(
    r"(?i)(?:\b(?:password|access[_ -]?token|api[_ -]?key|authorization)\s*[:=]|"
    r"\bbearer\s+\S+|-----BEGIN|\b(?:gh[pousr]_|github_pat_|sk-)[A-Za-z0-9_-]{8,})"
)
UNSAFE = re.compile(
    r"(?i)(?:PRIVATE[_-]MARKER|FAKE[_-]SECRET|SECRET[_-]MARKER|"
    r"[\w.%-]+@[\w.-]+\.[a-z]{2,}|(?:/home/|/Users/|[a-z]:\\)|"
    r"\b(?:assistant|system|user)\s*:|~~~|[<>`]|!\[|\]\(|@(?:here|channel|everyone)\b)"
)
ID = r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}"
REV_PATH = re.compile(
    rf"(?P<project>{ID})/(?P<day>\d{{4}}-\d{{2}}-\d{{2}})/(?P<id>{ID})/"
    r"(?P<stamp>\d{8}T\d{6}Z)-r(?P<rev>\d{3,9})\.md"
)


def slug(name):
    if not isinstance(name, str) or not re.fullmatch(ID, name):
        raise ValueError("Invalid identifier")
    return name


def day_key(day):
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("Invalid work date")
    return day


def instant(value):
    dt = datetime.fromisoformat(value.removesuffix("Z") + ("+00:00" if value.endswith("Z") else ""))
    if dt.tzinfo is None or dt.microsecond:
        raise ValueError("Use whole seconds with a UTC offset")
    try:
        return dt.astimezone(timezone.utc)
    except OverflowError as exc:
        raise ValueError("Invalid timestamp range") from exc


def valid_content(data, *, author_edit=False):
    if set(data) != {"title", *FIELDS}:
        raise ValueError("Unexpected fields")
    for key, value in data.items():
        limit = 320 if key in SUMMARY else 1200
        if (not isinstance(value, str) or (not value and key != "decision")
                or len(value) > limit or not value.isprintable()
                or CREDENTIAL.search(value) or UNSAFE.search(value) or value != value.strip()):
            raise ValueError("Hold for local review")
        if key not in ("url", "code") and re.search(r"(?i)://|www\.", value):
            raise ValueError("Links belong in designated fields")
    if data["review"] not in ({"Suggested", "Unverified", "Member checked", "Disputed"}
                              if author_edit else {"Suggested", "Unverified"}):
        raise ValueError("Only a member can verify references")
    if data["url"] != "None supplied":
        url = urlsplit(data["url"])
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.query or url.fragment or url.port or " " in data["url"]
                or "\\" in data["url"]):
            raise ValueError("Use an HTTPS reference without credentials or query strings")
    if data["code"] not in ("Not committed", "No code change"):
        if not re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+/commit/[0-9a-f]{40}", data["code"]):
            raise ValueError("Use a commit permalink or code status")
    return data


def parse_draft(text):
    if len(text.encode("utf-8")) > MAX_BYTES or "\r" in text:
        raise ValueError("Invalid draft size or line endings")
    lines = text.removesuffix("\n").split("\n")
    if len(lines) != len(FIELDS) + 2 or not lines[0].startswith("# ") or lines[1] != "":
        raise ValueError("Unexpected Markdown structure")
    result = {"title": lines[0][2:]}
    for label, line in zip(FIELDS, lines[2:]):
        prefix = "- **" + ("URL" if label == "url" else label.title()) + "** "
        if not line.startswith(prefix):
            raise ValueError("Unexpected or duplicate field")
        result[label] = line[len(prefix):]
    if result["decision"] == "None":
        result["decision"] = ""
    return valid_content(result)


def serialize(project, day, key, number, recorded, updated, draft):
    parse_draft(draft)
    if instant(recorded) > instant(updated) or not 1 <= number <= 999999999:
        raise ValueError("Invalid revision")
    stamp = instant(updated).strftime("%Y%m%dT%H%M%SZ")
    path = f"{slug(project)}/{day_key(day)}/{slug(key)}/{stamp}-r{number:03d}.md"
    fields = json.dumps([recorded, updated], separators=(",", ":"))
    return path, f"<!-- lab-time {fields} -->\n{draft}"


def decode(path, payload):
    """Revalidate received files. Identity comes from the enrolled repository."""
    match = REV_PATH.fullmatch(path)
    header, _, draft = payload.partition("\n")
    if (not match or len(header) > 160 or not header.startswith("<!-- lab-time ")
            or not header.endswith(" -->")):
        raise ValueError("Malformed entry")
    times = json.loads(header[len("<!-- lab-time "):-4])
    if not isinstance(times, list) or len(times) != 2 or not all(isinstance(t, str) for t in times):
        raise ValueError("Missing timestamps")
    project, day, key, _, rev = match.groups()
    if (path, payload) != serialize(project, day, key, int(rev), *times, draft):
        raise ValueError("Noncanonical revision")
    return dict(parse_draft(draft), project=project, day=day, id=key,
                recorded=times[0], updated=times[1], revision=int(rev))


def save(path, text):
    """Replace a file in a fresh, isolated pilot directory."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as tmp:
        tmp.write(text.encode("utf-8"))
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name, path)


def read_draft(root, day, key):
    """Read one assigned filename only. Never enumerate sibling files."""
    path = Path(root)
    parts = (".lab-notes", "outbox", day_key(day), slug(key) + ".md")
    if path.is_symlink() or path.resolve() != path.absolute():
        raise ValueError("Untrusted project path")
    for part in parts:
        path = path / part
        if path.is_symlink() or path.resolve() != path:
            raise ValueError("Links are prohibited")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_BYTES:
        raise ValueError("Not a single regular draft")
    with path.open("rb") as file:
        current = os.fstat(file.fileno())
        if not os.path.samestat(info, current) or current.st_nlink != 1:
            raise ValueError("File changed during access")
        raw = file.read(MAX_BYTES + 1)
    text = raw.decode("utf-8").replace("\r\n", "\n")
    parse_draft(text)
    return text
