"""Offline publisher and single-writer host with local SQLite state."""

from datetime import date, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import NamedTuple, Optional

from . import notes, render


def identity(row):
    return (row["author"], row["project"], row["day"], row["id"])


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _friday(day):
    work = date.fromisoformat(day)
    return (work + timedelta(days=(4 - work.weekday()) % 7)).isoformat()


def _hash(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


_PREVIEW = "digest-preview-v1/"


def _preview_mark(value):
    """A damaged cache is a miss. It can never authorize a display or publication."""
    if value:
        try:
            mark = json.loads(value)
            if (isinstance(mark, list) and len(mark) == 3
                    and all(part is None or isinstance(part, str) for part in mark)):
                if mark[1] is not None:
                    notes.instant(mark[1])
                return mark
        except (TypeError, ValueError):
            pass
    return None, None, None


def _open_state(state, role, scope, schema, *, optional_tables=()):
    """Bind a new database once. Never attach a new identity to existing data."""
    existing = str(state) != ":memory:" and Path(state).exists()
    db = sqlite3.connect(state)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            tables = {name for name, in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'")}
            if tables or existing:
                if (tables - set(optional_tables) != {"controls", *schema} or
                        db.execute("SELECT value FROM controls WHERE key='scope'").fetchall() != [(scope,)]):
                    raise ValueError(f"{role} state is unbound or belongs to another enrollment")
            else:
                db.execute("CREATE TABLE controls(key TEXT PRIMARY KEY, value TEXT)")
                db.execute("INSERT INTO controls VALUES ('scope',?)", (scope,))
                for name, columns in schema.items():
                    db.execute(f"CREATE TABLE {name}({columns})")
        return db
    except BaseException:
        db.close()
        raise


class Publisher:
    """Durable outbox for a single explicitly enrolled local project."""

    def __init__(self, root, state, author, project, repo):
        self.root, self.repo = Path(root).absolute(), repo
        self.author, self.project = notes.slug(author), notes.slug(project)
        key = encode([self.author, self.project, str(self.root), str(repo.path)])
        self.db = _open_state(state, "Publisher", key, {
            "queue": """path TEXT PRIMARY KEY, slot TEXT, rev INTEGER, recorded TEXT,
                        fingerprint TEXT, payload TEXT, sha TEXT, accepted INTEGER DEFAULT 0,
                        UNIQUE(slot, rev)""",
        })

    def control(self, key):
        row = self.db.execute("SELECT value FROM controls WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_control(self, key, value):
        if key == "scope":
            raise ValueError("Cannot change the publisher enrollment")
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)", (key, value))

    def pause(self, active=True):
        # An answer after resume must never complete a prompt from before a pause.
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO controls VALUES ('paused',?)",
                            ("yes" if active else "no",))
            if active:
                self.db.execute("INSERT OR REPLACE INTO controls VALUES ('pause-epoch',hex(randomblob(16)))")

    def exclude(self, day, key):
        self.set_control(notes.day_key(day) + "/" + notes.slug(key), "excluded")

    def capture(self, day, key, updated, *, recorded=None):
        slot = notes.day_key(day) + "/" + notes.slug(key)
        if self.control(slot):
            return self.control(slot)
        if self.control("paused") == "yes":
            return "paused"
        try:
            draft = notes.read_draft(self.root, day, key)
        except FileNotFoundError:
            return "waiting"
        except (ValueError, OSError):
            self.set_control(slot, "held")
            return "held"
        fingerprint = hashlib.sha256(draft.encode()).hexdigest()
        last = self.db.execute(
            "SELECT rev,recorded,fingerprint FROM queue WHERE slot=? ORDER BY rev DESC LIMIT 1",
            (slot,)).fetchone()
        if last and last[2] == fingerprint:
            return "unchanged"
        recorded = last[1] if last else recorded or updated
        rev = last[0] + 1 if last else 1
        path, payload = notes.serialize(self.project, day, key, rev, recorded, updated, draft)
        with self.db:
            self.db.execute("INSERT INTO queue(path,slot,rev,recorded,fingerprint,payload) "
                            "VALUES (?,?,?,?,?,?)", (path, slot, rev, recorded, fingerprint, payload))
        return "queued"

    def sync(self, now, *, online=True):
        """Called by a simulated hour, sleep, shutdown, or reconnect event."""
        if not online or self.control("paused") == "yes":
            return []
        commits = []
        pending = self.db.execute("SELECT path,slot,payload FROM queue WHERE sha IS NULL "
                                  "AND accepted=0 ORDER BY rowid").fetchall()
        for path, slot, payload in pending:
            if self.control(slot) or self.control("paused") == "yes":
                continue
            sha = self.repo.write(path, payload, now)
            with self.db:
                self.db.execute("UPDATE queue SET sha=? WHERE path=?", (sha, path))
            commits.append(sha)
        return commits

    def reconcile(self, host):
        """Only the bound local host's exact repository and commit count as a receipt."""
        if self.control("paused") == "yes":
            return 0
        count = 0
        for path, sha in self.db.execute("SELECT path,sha FROM queue WHERE accepted=0 AND sha IS NOT NULL").fetchall():
            if host.received(self.repo, self.author, self.project, path, sha):
                with self.db:
                    self.db.execute("UPDATE queue SET accepted=1,payload=NULL WHERE path=?", (path,))
                count += 1
        return count

    def pending(self):
        return self.db.execute("SELECT COUNT(*) FROM queue WHERE accepted=0").fetchone()[0]

    def pending_entry(self, day, key):
        slot = notes.day_key(day) + "/" + notes.slug(key)
        return self.db.execute(
            "SELECT 1 FROM queue WHERE slot=? AND accepted=0 LIMIT 1", (slot,)
        ).fetchone() is not None

    def close(self):
        self.db.close()


class _Report(NamedTuple):
    revision: int
    content: str
    sha: Optional[str]
    preview: str
    updated: str


class Host:
    """Local host bound to one explicit set of repositories, authors and readers."""

    def __init__(self, state, enrollments, members, digests):
        self.enrollments = dict(enrollments)
        self.members = set(members)
        self.digests = digests
        paths = {repo.path for repo in self.enrollments}
        if len(paths) != len(self.enrollments) or digests.path in paths:
            raise ValueError("Use distinct submission and digest repositories")
        self._scope = self._scope_key()
        self.db = _open_state(state, "Host", self._scope, {
            "records": """key TEXT PRIMARY KEY, body TEXT, rev INTEGER,
                          manual INTEGER, summary_rev INTEGER NOT NULL""",
            "receipts": "repo TEXT, path TEXT, sha TEXT, PRIMARY KEY(repo,path,sha)",
            "changes": "due TEXT, key TEXT, PRIMARY KEY(due,key)",
            "reports": """day TEXT PRIMARY KEY, revision INTEGER, content TEXT,
                          sha TEXT, preview TEXT, updated TEXT""",
        }, optional_tables=("digest_publications",))

    def _scope_key(self):
        routes = sorted((str(repo.path), author, project)
                        for repo, (author, project) in self.enrollments.items())
        return encode([routes, sorted(self.members), str(self.digests.path)])

    def _check_scope(self):
        if self._scope_key() != self._scope:
            raise PermissionError("Host enrollment or membership changed")

    def require(self, user):
        self._check_scope()
        if user not in self.members:
            raise PermissionError("Current lab membership required")

    def received(self, repo, author, project, path, sha):
        if (author not in self.members or self.enrollments.get(repo) != (author, project)
                or self._scope_key() != self._scope):
            return False
        return bool(self.db.execute(
            "SELECT 1 FROM receipts WHERE repo=? AND path=? AND sha=?",
            (str(repo.path), path, sha)).fetchone())

    def _record(self, key):
        return self.db.execute("SELECT body,rev,manual,summary_rev FROM records WHERE key=?",
                               (encode(key),)).fetchone()

    def current(self):
        self._check_scope()
        return [json.loads(body) for body, in self.db.execute(
            "SELECT body FROM records WHERE body IS NOT NULL ORDER BY key")]

    def _save(self, key, entry, revision, now, *, manual=False):
        old = self._record(key)
        before = json.loads(old[0]) if old and old[0] else {}
        after = entry or {}
        changed = any(before.get(f) != after.get(f) for f in notes.SUMMARY)
        day = key[2]
        # An entry may have appeared in a finalized weekly overview alone.
        if changed and self.db.execute("SELECT 1 FROM reports WHERE day IN (?,?)",
                                       (day, _friday(day))).fetchone():
            # The supplied pilot clock uses an Eastern UTC offset, including for late arrivals.
            today = now[:10]
            sent_today = self.db.execute("SELECT 1 FROM reports WHERE day=?", (today,)).fetchone()
            due = (date.fromisoformat(today) + timedelta(days=int(bool(sent_today)))).isoformat()
            self.db.execute("INSERT OR IGNORE INTO changes VALUES (?,?)", (due, encode(key)))
        # Private edits advance the log but leave all public citations unchanged.
        summary_rev = revision if changed or not old else old[3]
        self.db.execute("INSERT OR REPLACE INTO records VALUES (?,?,?,?,?)",
                        (encode(key), encode(entry) if entry else None, revision, manual, summary_rev))

    def collect(self, repo, now):
        if repo not in self.enrollments:
            raise PermissionError("Unenrolled repository")
        author, project = self.enrollments[repo]
        self.require(author)
        result = []
        for path, sha in repo.entries():
            if self.received(repo, author, project, path, sha):
                continue
            try:
                row = notes.decode(path, repo.read(path, sha))
                if row["project"] != project:
                    raise ValueError("Project mismatch")
            except ValueError:
                result.append("rejected")
                continue
            row.update(author=author, imported=now)
            key = identity(row)
            old = self._record(key)
            if (old and old[2]) or row["revision"] != (old[1] if old else 0) + 1:
                result.append("conflict")
                continue
            with self.db:
                self._save(key, row, row["revision"], now)
                self.db.execute("INSERT INTO receipts VALUES (?,?,?)", (str(repo.path), path, sha))
            result.append("accepted")
        return result

    def edit(self, user, key, expected, now, *, withdraw=False, **changes):
        self.require(user)
        if key[0] != user:
            raise PermissionError("Only the author can edit")
        old = self._record(key)
        if not old or not old[0] or old[1] != expected:
            raise ValueError("Withdrawn or stale revision")
        row = json.loads(old[0])
        allowed = {"title", *notes.FIELDS}
        if set(changes) - allowed or (withdraw and changes):
            raise ValueError("Invalid edit")
        row.update(changes)
        notes.valid_content({k: row[k] for k in allowed}, author_edit=True)
        row.update(updated=now, revision=expected+1)
        with self.db:
            self._save(key, None if withdraw else row, expected+1, now, manual=True)

    def search(self, user, query):
        """Return citations for current entries. Questions are never inserted into storage."""
        self.require(user)
        words = query.casefold().split()
        return [(identity(row), row["revision"]) for row in self.current()
                if words and all(word in " ".join(str(v) for v in row.values()).casefold()
                                 for word in words)]

    def open_result(self, user, citation):
        self.require(user)
        key, revision = citation
        current = self._record(key)
        if not current or not current[0]:
            return "withdrawn", None
        return ("current" if current[1] == revision else "superseded"), json.loads(current[0])

    def _corrections(self, day):
        items = []
        for key, in self.db.execute("SELECT key FROM changes WHERE due=? ORDER BY key", (day,)):
            author, project, original, entry_id = json.loads(key)
            body, _, _, revision = self._record(json.loads(key))
            status = "withdrawn"
            if body:
                row = json.loads(body)
                status = " ".join(row[f] for f in notes.SUMMARY if row[f])
            items.append(f"{original} · {author} · {project} · {entry_id} · rev {revision} — {status}")
        return items

    def _render_report(self, day, revision, updated):
        rows = [dict(json.loads(body), revision=summary_rev) for body, summary_rev in self.db.execute(
            "SELECT body,summary_rev FROM records WHERE body IS NOT NULL")]
        corrections = self._corrections(day)
        return (render.digest(rows, day, revision, updated, corrections=corrections, week=rows),
                render.slack_preview(rows, day, revision, updated, corrections=corrections))

    def _check_git(self, day, report):
        path = f"daily/{day}.md"
        commit = dict(self.digests.entries()).get(path)
        if report is None and commit is None:
            return
        if not report or not commit or commit != report.sha:
            raise ValueError("Local digest commit does not match host state")
        try:
            body = self.digests.read(path)
        except FileNotFoundError as exc:
            raise ValueError("Missing local digest") from exc
        if (body != report.content or render.digest_revision(body, day) != report.revision
                or body.splitlines()[2] != f"Updated {report.updated}"):
            raise ValueError("Local digest content does not match host state")

    def _stored_report(self, day):
        self._check_scope()
        notes.day_key(day)
        row = self.db.execute("SELECT revision,content,sha,preview,updated FROM reports WHERE day=?",
                              (day,)).fetchone()
        report = _Report(*row) if row else None
        self._check_git(day, report)
        return report

    def read_digest(self, day):
        """Return a verified (revision, commit, body), or None if never published."""
        report = self._stored_report(day)
        if not report:
            return None
        if self._render_report(day, report.revision, report.updated) != (report.content, report.preview):
            raise ValueError("Digest is stale. Regenerate it locally before use.")
        return report.revision, report.sha, report.content

    def _plan_report(self, day, now):
        """Return the current report or a proposed replacement without committing it."""
        old = self._stored_report(day)
        if old and self._render_report(day, old.revision, old.updated) == (old.content, old.preview):
            return old
        rev = old.revision + 1 if old else 1
        body, preview = self._render_report(day, rev, now)
        render.digest_revision(body, day)
        return _Report(rev, body, None, preview, now)

    def publish(self, day, now):
        """Upsert a single dated digest and a local channel preview. No network."""
        report = self._plan_report(day, now)
        if report.sha is not None:
            return report.revision, report.sha, report.preview
        sha = self.digests.write(f"daily/{day}.md", report.content, now, replace=True)
        report = report._replace(sha=sha)
        self._check_git(day, report)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO reports VALUES (?,?,?,?,?,?)",
                            (day, *report))
        return report.revision, sha, report.preview

    def close(self):
        self.db.close()


class WorkspaceHost(Host):
    """Single-user host with the queue and exclusive lock from the same workspace."""

    def __init__(self, publisher: Publisher, digests, lock: sqlite3.Connection):
        self._publisher = publisher
        self._lock = lock
        route = {publisher.repo: (publisher.author, publisher.project)}
        super().__init__(publisher.root / "host.sqlite", route, {publisher.author}, digests)

    def publication_blocker(self):
        """Read live controls, including outstanding receipts for any work date."""
        self._check_scope()
        pub = self._publisher
        try:
            if not self._lock.in_transaction:
                return "The workspace lock is no longer held"
            if self.enrollments.get(pub.repo) != (pub.author, pub.project):
                return "Publisher enrollment changed"
            if pub.control("paused") not in (None, "no"):
                return "Workspace paused"
            if pub.pending():
                return "Resolve pending entries before publishing"
        except sqlite3.Error:
            return "Workspace controls unavailable"
        return None

    def _due_sources(self, today):
        """Group public revision IDs, without opening private drafts or reading log bodies."""
        reports = dict(self.db.execute("SELECT day,sha FROM reports"))
        if dict(self.digests.entries()) != {f"daily/{day}.md": sha for day, sha in reports.items()}:
            raise ValueError("Local digest commits do not match host state")
        # Existing reports may need a replacement even after their last entry is gone.
        sources = {day: [] for day in reports if day <= today}
        revisions = {}
        for key, rev, active in self.db.execute(
                "SELECT key,summary_rev,body IS NOT NULL FROM records ORDER BY key"):
            revisions[key] = rev
            day = json.loads(key)[2]
            if active and day <= today:
                sources.setdefault(day, []).append((key, rev))
                friday = _friday(day)
                if day < friday <= today:
                    sources.setdefault(friday, []).append((key, rev))
        # Every earlier notice cites the latest summary, including withdrawals.
        for due, key in self.db.execute(
                "SELECT due,key FROM changes WHERE due<=? ORDER BY due,key", (today,)):
            sources.setdefault(due, []).append(("notice", key, revisions[key]))
        for day in sorted(sources):
            yield day, (day, reports.get(day), sources[day])

    def _require_preparation(self):
        reason = self.publication_blocker()
        if reason:
            raise ValueError(reason)

    def prepare(self, now, *, list_all=False):
        """Prepare changed, due previews. Only timestamps and hashes survive the run."""
        self._require_preparation()
        today = notes.day_key(now[:10])
        saved = {key[len(_PREVIEW):]: value for key, value in self.db.execute(
            "SELECT key,value FROM controls WHERE key GLOB ?", (_PREVIEW + "*",))}
        ready = []
        with self.db:
            for day, source in self._due_sources(today):
                signature, stamp, checksum = _preview_mark(saved.pop(day, None))
                if signature == _hash([source, stamp, checksum]):
                    if list_all and stamp:
                        ready.append(day)
                    continue
                report = self._plan_report(day, now)
                # Preparing never advances a digest revision or creates a correction notice.
                stamp, checksum = None, None
                if report.sha is None:
                    stamp = now
                    checksum = _hash(report)
                    ready.append(day)
                signature = _hash([source, stamp, checksum])
                self.db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)",
                                (_PREVIEW + day, encode([signature, stamp, checksum])))
            # The last entry of a never-finalized draft may have been withdrawn.
            for day in saved:
                if day <= today:
                    self.db.execute("DELETE FROM controls WHERE key=?", (_PREVIEW + day,))
            self._require_preparation()
        return ready

    def preview(self, day, now, *, slack=False):
        """Rebuild from accepted records and verify before displaying either format."""
        self._require_preparation()
        if notes.day_key(day) > notes.day_key(now[:10]):
            raise ValueError("Preview date is in the future")
        row = self.db.execute("SELECT value FROM controls WHERE key=?",
                              (_PREVIEW + day,)).fetchone()
        _, stamp, checksum = _preview_mark(row[0] if row else None)
        report = self._plan_report(day, stamp or now)
        if report.sha is None and (not stamp or _hash(report) != checksum):
            raise ValueError("Missing or stale preview. Run prepare --list to see available dates.")
        self._require_preparation()
        return report.preview if slack else report.content
