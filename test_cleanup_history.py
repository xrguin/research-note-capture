"""History review uses disposable projects and reads only the monitor's own stores."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cleanup_history as history
import conversation_hooks as hooks
import desktop_support as desktop
import install_capture as installer
from github_sender import STATE


class HistoryReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        env = patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.root = self.home / "example"
        self.root.mkdir()
        command, env = desktop.git_command()
        subprocess.run([*command, "init", "-q", "--template=", "."], cwd=self.root, env=env, check=True)
        subprocess.run([sys.executable, "-I", "-B", str(Path(installer.__file__).resolve()),
                        "--install", "--project", "Example"], cwd=self.root, capture_output=True, check=True)

    def test_empty_and_late_history(self):
        def review():
            return history.preview([self.root])
        empty = review()
        self.assertEqual(empty["unverified"], 0)
        self.assertEqual(empty["folders"], 1)
        self.assertFalse((self.root / hooks.DB).exists())
        self.assertEqual(empty, review())
        helper = self.root / ".project-monitor/codex_note.py"
        body = dict(title="Fictional question", question="What is the outcome?", idea="Try a synthetic test.",
                    next="Check the result.")
        subprocess.run([sys.executable, "-I", "-B", str(helper), "question", "--chat", "fictional"],
                       input=json.dumps(body).encode(), cwd=self.root, capture_output=True, check=True)
        with hooks.store(self.root, create=True) as db, db:
            db.execute("INSERT INTO turns(client,chat,asked,question) VALUES ('codex','test','now','one')")
        (self.root / hooks.DB).chmod(0o600)
        seen = review()
        self.assertEqual([seen[k] for k in ("turns", "summaries", "versions", "drafts", "unverified")],
                         [1, 1, 1, 1, 2])
        with hooks.store(self.root) as db, db:
            db.execute("UPDATE turns SET question='two'")
        self.assertNotEqual(review()["stamp"], seen["stamp"])
        draft, = (self.root / STATE / ".lab-notes/outbox").glob("*/*.md")
        draft.write_bytes(draft.read_bytes().replace(b"What is the outcome?", b"What is the result?"))
        self.assertEqual(review()["unverified"], 3)
        with sqlite3.connect(self.root / hooks.DB) as db:
            db.execute("ALTER TABLE turns ADD COLUMN unknown TEXT")
        with self.assertRaises(ValueError):
            review()

    def test_retained_replaced_folder_and_unknown_file(self):
        history.remember(self.root)
        history.remember(self.root)
        self.assertEqual(history.retained(), [self.root])
        moved = self.home / "moved"
        self.root.rename(moved)
        other=self.home/"other"
        other.mkdir()
        history.remember(other)
        history.forget(other)
        with self.assertRaises(ValueError): history.retained()
        self.root.mkdir()
        with self.assertRaises(ValueError):
            history.forget(self.root)
        self.root.rmdir()
        moved.rename(self.root)
        history.forget(self.root)
        self.assertEqual(history.retained(), [])
        receipt = history.ledger_path()
        receipt.write_text('{"data": 1}')
        receipt.chmod(0o600)
        with self.assertRaises(ValueError):
            history.remember(self.root)
        self.assertEqual(receipt.read_text(), '{"data": 1}')

    @unittest.skipIf(os.name == "nt", "Windows links require special privileges")
    def test_linked_history_refused(self):
        path = self.root / STATE / "publisher.sqlite"
        safe = self.home / "saved.sqlite"
        path.rename(safe)
        before = hashlib.sha256(safe.read_bytes()).digest()
        path.symlink_to(safe)
        with self.assertRaises(ValueError):
            history.preview([self.root])
        self.assertEqual(hashlib.sha256(safe.read_bytes()).digest(), before)


if __name__ == "__main__":
    unittest.main()
