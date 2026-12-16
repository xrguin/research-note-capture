"""Render local pilot outputs from validated, current records. No I/O."""

from datetime import date, timedelta
from html import escape
from itertools import groupby
from operator import itemgetter
import re

from .notes import day_key, instant


def digest_revision(text: str, day: str) -> int:
    """Parse a dated digest envelope. The caller must also verify its source and bytes."""
    if not isinstance(day, str) or not isinstance(text, str) or "\r" in text or "\x00" in text:
        raise ValueError("Invalid digest")
    header, _, rest = text.partition("\n\n")
    updated, _, body = rest.partition("\n\n")
    match = re.fullmatch(rf"# Daily lab digest · {day_key(day)} · Revision ([1-9][0-9]*)", header)
    stamp = re.fullmatch(r"Updated ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                         r"(?:Z|[+-][0-9]{2}:[0-9]{2}))", updated)
    if not match or not stamp or not body.strip():
        raise ValueError("Invalid or incomplete dated digest")
    instant(stamp[1])
    return int(match[1])


def _line(value):
    return " ".join(value.splitlines()).strip()


def _md(value):
    """Keep submitted prose on one line, with no raw HTML or embedded images."""
    text = escape(_line(value), quote=False)
    for char in ("\\", "`", "*", "~"):
        text = text.replace(char, "\\" + char)
    return text.replace("![", r"\![").replace("](", r"]\(")


def _link_or_text(value):
    # Only the validated URL and code fields have intentional links.
    if value.startswith("https://") and not any(c.isspace() or c in "<>" for c in value):
        return f"<{value}>"
    return _md(value)


def daily_log(entries, revision: int, updated: str) -> str:
    """Detailed Markdown for one member, one project and one lab work date."""
    scope = itemgetter("author", "project", "day")
    rows = sorted(entries, key=itemgetter("recorded", "id"))
    if not rows:
        return "# Daily research log\n\nNo published entries.\n"
    if any(scope(row) != scope(rows[0]) for row in rows):
        raise ValueError("A daily log requires one author, project and work date")
    author, project, day = map(_md, scope(rows[0]))
    lines = [
        f"# {project} · {day} · {author}",
        "",
        f"**Lab day** America/Indiana/Indianapolis · **Revision** {revision} · **Updated** {_md(updated)}",
    ]
    for entry in rows:
        source = " · ".join(
            part for part in (_md(entry["source"]), _link_or_text(entry["url"]))
            if part and part != "None supplied"
        )
        reference = (f"{source} · **{_md(entry['review'])}**"
                     if source and entry["source"] != "None supplied" else "None supplied.")
        lines.extend([
            "",
            f"## {_md(entry['id'])} · {_md(entry['title'])}",
            "",
            f"**Revision** {entry['revision']} · **Recorded** {_md(entry['recorded'])} · "
            f"**Updated** {_md(entry['updated'])} · **Imported** {_md(entry['imported'])}",
            "",
            "### Questions I asked",
            "",
            f"“{_md(entry['question'])}”",
            "",
            "### Investigation",
            "",
            f"- **Agent suggestion** — {_md(entry['idea'])}",
            f"- **What I tried** — {_md(entry['method'])}",
            f"- **Evidence** — {_md(entry['evidence'])}",
            f"- **Limits** — {_md(entry['limits'])}",
            "",
            "### References supplied by the agent",
            "",
            reference,
            "",
            "### Code on GitHub",
            "",
            _link_or_text(entry["code"]) or "No code link supplied.",
            "",
            "### Daily digest",
            "",
            f"- **Finding** — {_md(entry['finding'])}",
            f"- **Next step** — {_md(entry['next'])}",
            f"- **Decision needed** — {_md(entry['decision']) or 'None.'}",
        ])
    return "\n".join(lines) + "\n"


# Keep the publication boundary explicit. Never fall back to a title, question,
# evidence or other private field when an approved summary is empty.
_PUBLIC_FIELDS = ("day", "author", "project", "id", "revision", "decision", "finding", "next")


def _summaries(entries, first, last, format_text):
    rows = [
        {key: format_text(str(entry[key])) for key in _PUBLIC_FIELDS}
        for entry in entries if first <= entry["day"] <= last
    ]
    return sorted(rows, key=itemgetter("project", "day", "author", "id"))


def _citation(row):
    return f"{row['author']} · {row['project']} · {row['id']} · rev {row['revision']}"


def _findings(row):
    return f"{row['finding']} · Next step — {row['next']}"


def _daily_summary(entries, day, revision, updated, corrections, *, markdown):
    text = _md if markdown else _line
    heading = "## " if markdown else ""
    bullet = "- " if markdown else "• "
    rows = _summaries(entries, day, day, text)
    lines = [
        ("# " if markdown else "") + f"Daily lab digest · {day} · Revision {revision}",
        "",
        f"Updated {text(updated)}",
    ]
    decisions = [row for row in rows if row["decision"]]
    if decisions:
        lines.extend(["", heading + "Decisions needed", ""])
        lines.extend(f"{bullet}{_citation(row)} — {row['decision']}" for row in decisions)
    if rows:
        lines.extend(["", heading + "Findings and next steps", ""])
        lines.extend(f"{bullet}{_citation(row)} — {_findings(row)}" for row in rows)
    else:
        lines.extend(["", "No published entries for this date."])
    # The caller supplies only approved correction summaries or withdrawal IDs.
    if corrections:
        lines.extend(["", heading + "Corrections to earlier reports", ""])
        lines.extend(bullet + text(correction) for correction in corrections)
    return lines


def digest(entries, day: str, revision: int, updated: str, *, corrections=(), week=()) -> str:
    """Markdown for the digest repository. On Friday include Saturday through Friday."""
    lines = _daily_summary(entries, day, revision, updated, corrections, markdown=True)
    end = date.fromisoformat(day)
    if end.weekday() == 4:
        start = (end - timedelta(days=6)).isoformat()
        lines.extend(["", f"## Weekly overview · {start} to {day}"])
        rows = _summaries(week or entries, start, day, _md)
        if not rows:
            lines.extend(["", "No published entries for this period."])
        for project, group in groupby(rows, key=itemgetter("project")):
            lines.extend(["", f"### {project}", ""])
            for row in group:
                decision = f"Decision needed — {row['decision']} " if row["decision"] else ""
                lines.append(
                    f"- {row['day']} · {row['author']} · {row['id']} · rev {row['revision']} "
                    f"— {decision}{_findings(row)}"
                )
    return "\n".join(lines) + "\n"


def slack_preview(entries, day: str, revision: int, updated: str, *, corrections=()) -> str:
    """Local plain-text preview of the daily channel post."""
    lines = _daily_summary(entries, day, revision, updated, corrections, markdown=False)
    return "\n".join(lines) + "\n"
