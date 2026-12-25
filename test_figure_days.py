"""Figures by day on fictional repositories: the cases that move a file time without drawing anything."""
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parent))
import desktop_support as desktop
import figure_days
import figures

NOW = time.time()
TODAY = figures.day_of(NOW)


def day(ago):
    return (date.fromisoformat(TODAY) - timedelta(days=ago)).isoformat()


def noon(ago):
    return figures.midnight(day(ago)) + 12 * 3600


def png(width=4, height=4, shade=0):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = b"".join(b"\0" + bytes([shade % 256]) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def pdf(width=460.8, height=345.6, pages=1, packed=False):
    """As matplotlib writes it, or with the pages packed as newer programs do."""
    body = b"<< /Type /Pages /Count %d >>\n" % pages + b"<< /Type /Page /MediaBox [ 0 0 %g %g ] >>\n" % (width, height) * pages
    if packed:
        data = zlib.compress(body)
        body = b"<< /Type /ObjStm /Length %d /Filter /FlateDecode >>\nstream\n" % len(data) + data + b"\nendstream\n"
    return b"%PDF-1.5\n" + body + b"%%EOF\n"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(figure_days.wait_pictures)     # before the folder goes
        self.tmp = Path(tmp.name).resolve()
        self.origin = self.repository("origin")
        self.root = self.origin
        self.store = self.tmp / "store"

    def git(self, root, *args, when=None):
        command, env = desktop.git_command()
        env.update(GIT_AUTHOR_NAME="a", GIT_AUTHOR_EMAIL="a@example.invalid", GIT_COMMITTER_NAME="a",
                   GIT_COMMITTER_EMAIL="a@example.invalid", GIT_ALLOW_PROTOCOL="file")
        if when:
            env.update(GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
        return subprocess.run([*command, *args], cwd=root, env=env, capture_output=True, check=True).stdout

    def repository(self, name):
        root = self.tmp / name
        root.mkdir()
        self.git(root, "init", "-q", "-b", "main", "--template=")
        return root

    def draw(self, path, shade=0, ago=0, root=None, data=None):
        target = (root or self.root) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(png(shade=shade) if data is None else data)
        if ago:                 # a figure of today keeps the time it was written
            os.utime(target, (noon(ago),) * 2)
        elif os.name == "nt":
            time.sleep(.02)     # the clock of Windows moves in steps of 16 ms: the next figure is a later one
        return target

    def commit(self, ago=0, root=None, when=None):
        root = root or self.root
        self.git(root, "add", "-A")
        when = when or datetime.fromtimestamp(noon(ago) if ago else NOW, figures.ZONE).isoformat()
        self.git(root, "commit", "-qm", "work", when=when)

    def clone(self):
        target = self.tmp / "clone"
        self.git(self.tmp, "clone", "-q", "--template=", str(self.origin), str(target))
        self.root = target
        return target

    def look(self, now=NOW):
        return figure_days.look(self.root, self.store, now)

    def paths(self, ago=0):
        return sorted(item["path"] for item in self.look().get(day(ago), []))

    def one(self, ago=0, path="a.png"):
        item, = [item for item in figure_days.of_day(self.root, self.store, day(ago)) if item["path"] == path]
        return item

    def lose_store(self):
        """The list and the small pictures are gone. The thread that draws them has to be done first."""
        figure_days.wait_pictures()
        shutil.rmtree(self.store)

    def selected(self, ago=0):
        folder = self.root / "selected_figures" / day(ago)
        return {path.name: path.read_bytes() for path in folder.iterdir()} if folder.is_dir() else None

    def save(self, ago, *ticked):
        keep, drop = self.ticks(ago, *ticked)
        return figure_days.save(self.root, self.store, day(ago), keep, drop)

    def ticks(self, ago, *ticked):
        """What the page sends: the drawings with a tick, and those that were saved and have none any more. ticked holds
        paths, for each drawing of that file, or a path with the shade of one drawing."""
        items = figure_days.of_day(self.root, self.store, day(ago))
        keep = [item["id"] for item in items if item["path"] in ticked or (item["path"], self.shade(item)) in ticked]
        return keep, [item["id"] for item in items if item["saved"] and item["id"] not in keep]

    def shade(self, item):
        """Which drawing an entry of the page is."""
        return next((shade for shade in range(100)
                     if figure_days.figure_id(figure_days.blob(png(shade=shade)), item["path"]) == item["id"]), None)

    def page(self, ago=0):
        """What the owner sees: the file, the drawing and the word of each entry. "Saved" is the one with the tick."""
        return [(item["path"], self.shade(item), "Saved" if item["saved"] else "New drawing" if item["new"] else "")
                for item in figure_days.of_day(self.root, self.store, day(ago))]


class Days(Base):
    def setUp(self):
        super().setUp()
        self.draw("a.png", 1, ago=7)
        self.draw("b.png", 2, ago=7)
        self.commit(ago=7)

    def test_fresh_clone_keeps_the_days_of_git(self):
        self.clone()
        self.assertEqual(self.paths(), [])
        self.assertEqual(self.paths(7), ["a.png", "b.png"])
        self.assertEqual(self.one(7)["origin"], "git")

    def test_a_commit_made_here_is_from_here_also_unseen(self):
        self.assertEqual(self.one(7)["origin"], "here")

    def test_pull_of_an_older_figure(self):
        self.clone()
        self.look()
        self.draw("a.png", 3, root=self.origin, ago=4)
        self.commit(ago=4, root=self.origin)
        self.git(self.root, "pull", "-q")
        self.assertEqual(self.paths(), [])
        self.assertEqual(self.paths(4), ["a.png"])
        self.assertEqual(self.one(4)["origin"], "git")

    def test_branch_switch(self):
        self.git(self.root, "switch", "-qc", "side")
        self.draw("a.png", 4, ago=5)
        self.commit(ago=5)
        self.look()
        for branch in ("main", "side"):
            self.git(self.root, "switch", "-q", branch)
            self.assertEqual(self.paths(), [])
        self.assertEqual(self.paths(5), ["a.png"])

    def test_redrawn_five_times_is_one_figure(self):
        for shade in range(10, 15):
            self.draw("a.png", shade)
            self.look()
        self.assertEqual(self.paths(), ["a.png"])
        item = self.one()
        self.assertEqual((item["state"], item["origin"]), ("", "here"))
        self.save(0, "a.png")
        self.assertEqual(self.selected(), {"a.png": png(shade=14)})
        self.commit()
        self.assertEqual(self.paths(), ["a.png"])
        self.assertEqual(self.one()["origin"], "here")

    def test_a_reverted_redraw_shows_what_is_there(self):
        for shade in (10, 11, 10):
            self.draw("a.png", shade)
            self.look()
        self.save(0, "a.png")
        self.assertEqual(self.selected(), {"a.png": png(shade=10)})

    def test_the_same_bytes_written_again(self):
        self.draw("c.png", 5, ago=3)
        self.look()
        self.draw("a.png", 1)       # tracked
        self.draw("c.png", 5)       # not tracked
        self.assertEqual(self.paths(), [])
        self.assertEqual(self.paths(3), ["c.png"])

    def test_same_name_in_two_folders(self):
        self.draw("run1/loss.png", 6)
        self.draw("run2/loss.png", 7)
        self.assertEqual(self.paths(), ["run1/loss.png", "run2/loss.png"])
        self.assertEqual(self.save(0, "run1/loss.png", "run2/loss.png"),
                         "2 saved")
        self.assertEqual(sorted(self.selected()), ["run1--loss.png", "run2--loss.png"])
        self.assertNotIn("selected_figures", " ".join(self.paths()))

    def test_ignored_output_and_the_folders_that_count(self):
        (self.root / ".gitignore").write_text("out/\n.research/\n")
        for path in ("out/i.png", ".research/runs/r/x.png", ".research/previews/topic/draft.png", "previews/p.png",
                     ".research/previews/topic/prior/grid.png",      # earlier plots in full size, not pages of a document
                     ".research/previews/topic/render/page-1.png", "previews/tmp/print.png", "render/r.png",
                     ".hidden/h.png", "paper/main.pdf", "figures/f.pdf"):
            self.draw(path, len(path), data=path.encode() if path.endswith(".pdf") else None)
        self.assertEqual(self.paths(), [".research/previews/topic/draft.png", ".research/previews/topic/prior/grid.png",
                                        ".research/runs/r/x.png", "figures/f.pdf", "out/i.png", "previews/p.png", "render/r.png"])

    def test_a_pdf_is_a_figure_or_a_document(self):
        documents = dict(two=pdf(pages=2), a4=pdf(595.276, 841.89), letter=pdf(792, 612), empty=b"",
                         packed_a4=pdf(595, 842, packed=True), packed_two=pdf(pages=2, packed=True),
                         broken=b"%PDF-1.5 /Type /ObjStm >>\nstream\nnonsense\nendstream")
        drawings = dict(plot=pdf(), square=pdf(300, 300), wide=pdf(612, 300), packed=pdf(400, 300, packed=True))
        for name, data in {**documents, **drawings}.items():
            self.draw(f"out/{name}.pdf", data=data)
        want = sorted(f"out/{name}.pdf" for name in drawings)
        self.assertEqual(self.paths(), want)
        with patch.object(figure_days, "drawing", side_effect=AssertionError("an unchanged PDF was read again")):
            self.assertEqual(self.paths(), want)
        self.draw("out/two.pdf", data=pdf(200, 200))        # the same name, now a figure
        self.assertIn("out/two.pdf", self.paths())

    def test_a_pdf_beside_the_picture_of_the_same_name_is_one_figure(self):
        self.draw("out/loss.png", 51)
        self.draw("out/loss.pdf", data=pdf())
        self.draw("out/only.pdf", data=pdf(300, 200))
        self.draw("out/swing.mp4", 52)                      # a film is not the same figure
        self.draw("out/swing.pdf", data=pdf(310, 200))
        self.assertEqual(self.paths(), ["out/loss.png", "out/only.pdf", "out/swing.mp4", "out/swing.pdf"])

    def test_a_pdf_keeps_the_day_of_its_commit(self):
        """Also with a list from before the rule: it reads all commits once more."""
        self.draw("out/plot.pdf", data=pdf(), ago=3)
        self.draw("out/text.pdf", data=pdf(pages=3), ago=3)
        self.commit(ago=3)
        self.clone()
        self.assertEqual((self.paths(), self.paths(3)), ([], ["out/plot.pdf"]))
        with closing(sqlite3.connect(self.store / "figures.sqlite")) as db, db:
            db.execute("DELETE FROM history WHERE path LIKE '%.pdf'")
            db.execute("DELETE FROM meta WHERE key='rule'")
        with patch.object(figure_days, "committed", side_effect=ValueError("Git does not answer")):
            self.assertEqual(self.paths(7), ["a.png", "b.png"])     # what was read before stays
        self.assertEqual((self.paths(), self.paths(3)), ([], ["out/plot.pdf"]))
        (self.root / "out/plot.pdf").unlink()
        self.assertEqual(self.paths(3), ["out/plot.pdf"])

    def test_copies_of_one_file_are_one_figure(self):
        for path in (".research/previews/t/x.png", "results/final/loss.png", "results/final/copy/loss.png"):
            self.draw(path, 61)
        self.assertEqual(self.paths(), ["results/final/loss.png"])
        self.save(0, "results/final/loss.png")
        self.draw("loss.png", 61)                           # a better place, but the other one was saved
        self.assertEqual(self.paths(), ["results/final/loss.png"])
        self.assertTrue(self.one(path="results/final/loss.png")["saved"])
        self.save(0)
        self.assertIsNone(self.selected())

    def test_copy_that_keeps_the_old_time(self):
        self.draw("from_pc.png", 8, ago=6)
        self.assertEqual(self.paths(), [])
        self.assertEqual(self.paths(6), ["from_pc.png"])

    def test_committed_today_then_deleted(self):
        self.draw("t.png", 9)
        self.commit()
        self.look()
        (self.root / "t.png").unlink()
        self.assertEqual(self.paths(), ["t.png"])
        self.assertEqual(self.one(path="t.png")["state"], "gone")
        self.save(0, "t.png")
        self.assertEqual(self.selected(), {"t.png": png(shade=9)})

    def test_drawn_one_day_committed_later(self):
        self.draw("late.png", 12, ago=2)
        figure_days.collect(self.root, self.store, noon(2))
        self.commit()
        self.assertEqual(self.paths(), [])
        self.assertEqual(self.paths(2), ["late.png"])
        self.assertEqual(self.one(2, "late.png")["origin"], "here")

    def test_stash_and_pop_of_an_old_edit(self):
        self.draw("a.png", 13, ago=3)
        self.look()
        self.git(self.root, "stash", "-q")
        self.git(self.root, "stash", "pop", "-q")
        self.assertEqual(self.paths(), [])
        self.assertEqual(self.paths(3), ["a.png"])

    def test_a_moved_file_is_one_figure(self):
        self.draw("m.png", 14)
        self.look()
        (self.root / "figures").mkdir()
        (self.root / "m.png").rename(self.root / "figures" / "m.png")
        self.assertEqual(self.paths(), ["figures/m.png"])

    def test_project_day_and_other_time_zones(self):
        # 09:00 in Tokyo is the evening before in Indianapolis.
        self.draw("z.png", 15)
        self.commit(when=day(3) + "T09:00:00+09:00")
        self.draw("late.png", 16, ago=0)
        os.utime(self.root / "late.png", (figures.midnight(day(5)) - 1,) * 2)
        self.draw("early.png", 17, ago=0)
        os.utime(self.root / "early.png", (figures.midnight(day(5)) + 1,) * 2)
        old = os.environ.get("TZ")
        try:
            for zone in ("Asia/Tokyo", "America/Los_Angeles"):
                os.environ["TZ"] = zone
                time.tzset() if hasattr(time, "tzset") else None
                shutil.rmtree(self.store, ignore_errors=True)
                self.assertEqual(self.paths(4), ["z.png"])
                self.assertEqual(self.paths(5), ["early.png"])
                self.assertEqual(self.paths(6), ["late.png"])
        finally:
            os.environ.pop("TZ") if old is None else os.environ.__setitem__("TZ", old)
            time.tzset() if hasattr(time, "tzset") else None

    def test_redrawn_or_deleted_after_its_day_stays_for_seven_days(self):
        figure_days.collect(self.root, self.store, noon(3))     # the first check keeps no copies
        self.draw("u.png", 20, ago=2)
        self.draw("w.png", 22, ago=2)
        figure_days.collect(self.root, self.store, noon(2))
        self.draw("w.png", 23)
        (self.root / "u.png").unlink()
        found = {item["path"]: item["state"] for item in figure_days.of_day(self.root, self.store, day(2))}
        self.assertEqual(found, {"u.png": "gone", "w.png": "changed"})
        self.assertEqual(self.paths(), ["w.png"])
        self.save(2, "u.png", "w.png")
        self.assertEqual(self.selected(2), {"u.png": png(shade=20), "w.png": png(shade=22)})
        self.save(2)
        figure_days.collect(self.root, self.store, noon(2) + 8 * 86400)
        self.assertEqual(self.paths(2), [])

    def test_versions_written_out_for_opening_are_removed_later(self):
        self.draw("t.png", 9, ago=3)
        self.commit(ago=3)
        (self.root / "t.png").unlink()
        item = self.one(3, "t.png")
        made = Path(figure_days.path_of(self.root, self.store, day(3), item["id"]))
        self.assertEqual(made.read_bytes(), png(shade=9))
        figure_days.collect(self.root, self.store, NOW + 8 * 86400)
        self.assertFalse(made.exists())

    def test_first_check_takes_no_copies(self):
        self.draw("n.png", 24)
        figure_days.collect(self.root, self.store, NOW)
        self.assertEqual(list((self.store / "copies").iterdir()), [])
        self.draw("o.png", 25)
        self.assertEqual(figure_days.collect(self.root, self.store, NOW), 1)
        self.assertEqual(len(list((self.store / "copies").iterdir())), 2)

    def test_copies_have_a_limit(self):
        figure_days.collect(self.root, self.store, NOW)
        for shade in (30, 31, 32):
            self.draw(f"c{shade}.png", shade)
        with patch.object(figure_days, "COPY_PROJECT", len(png()) * 2 + 8):
            figure_days.collect(self.root, self.store, NOW)
        self.assertEqual(len(list((self.store / "copies").iterdir())), 2)
        self.lose_store()
        figure_days.collect(self.root, self.store, NOW)
        self.draw("big.png", 33)
        with patch.object(figure_days, "COPY_FILE", 10):
            figure_days.collect(self.root, self.store, NOW)
        self.assertEqual(list((self.store / "copies").iterdir()), [])

    def test_svg_of_a_windows_checkout(self):
        self.draw("s.svg", data=b"<svg>\n</svg>\n", ago=7)
        self.commit(ago=7)
        self.draw("s.svg", data=b"<svg>\r\n</svg>\r\n")
        self.assertEqual(self.paths(), [])
        self.assertIn("s.svg", self.paths(7))
        self.save(7, "s.svg")
        self.assertEqual(self.selected(7), {"s.svg": b"<svg>\r\n</svg>\r\n"})

    @unittest.skipUnless(hasattr(os, "chflags"), "needs file flags")
    def test_a_file_in_icloud_only_is_never_read(self):
        target = self.draw("cloud.png", 34)
        os.chflags(target, stat.UF_HIDDEN)      # stands in for SF_DATALESS, which only the system can set
        real, whole = open, Path.read_bytes

        def guarded(file, *args, **kwargs):
            self.assertNotEqual(Path(str(file)).name, "cloud.png")
            return real(file, *args, **kwargs)

        def read_bytes(path):
            self.assertNotEqual(path.name, "cloud.png")
            return whole(path)
        with patch.object(figures, "DATALESS", stat.UF_HIDDEN), patch("builtins.open", guarded), \
                patch("io.open", guarded), patch.object(Path, "read_bytes", read_bytes):
            self.assertEqual(self.paths(), [])
        os.chflags(target, 0)
        self.look()
        self.draw("other.png", 35)
        self.look()
        os.chflags(target, stat.UF_HIDDEN)
        with patch.object(figures, "DATALESS", stat.UF_HIDDEN), patch.object(Path, "read_bytes", read_bytes):
            found = {item["path"]: item["state"] for item in figure_days.of_day(self.root, self.store, TODAY)}
        self.assertEqual(found["cloud.png"], "")            # waiting in iCloud is not deleted

    @unittest.skipUnless(hasattr(os, "chflags"), "a flag stands in for iCloud")
    def test_a_figure_that_moved_to_icloud_is_saved(self):
        """Without a private copy, and Git does not know it: saving reads the original, which brings it back."""
        self.look()
        target = self.draw("cloud.png", 34)
        self.look()
        shutil.rmtree(self.store / "copies")
        os.chflags(target, stat.UF_HIDDEN)
        with patch.object(figures, "DATALESS", stat.UF_HIDDEN):
            self.assertEqual(self.paths(), ["cloud.png"])
            self.assertEqual(self.save(0, "cloud.png"), "1 saved")
        self.assertEqual(self.selected(), {"cloud.png": png(shade=34)})

    @unittest.skipUnless(hasattr(os, "chflags"), "a flag stands in for iCloud")
    def test_the_check_brings_recent_figures_back_from_icloud_once(self):
        new, old = self.draw("new.png", 71, ago=2), self.draw("old.png", 72, ago=8)
        asked = []

        def fetch(commands):
            asked.append(commands)
            os.chflags(new, 0)
        for target in (new, old):
            os.chflags(target, stat.UF_HIDDEN)
        with patch.object(figures, "DATALESS", stat.UF_HIDDEN):
            figure_days.collect(self.root, self.store, NOW)     # where nothing can be fetched
            self.assertEqual(self.paths(2), [])
            figure_days.collect(self.root, self.store, NOW, fetch)
            self.assertEqual(asked, [[["/bin/cat", str(new)]]])
            self.assertEqual(self.paths(2), ["new.png"])
            os.chflags(new, stat.UF_HIDDEN)                     # it moves out again and stays known
            figure_days.collect(self.root, self.store, NOW, fetch)
            self.assertEqual(self.paths(2), ["new.png"])
        self.assertEqual(len(asked), 1)

    def test_a_file_that_came_back_with_a_slightly_other_time_is_not_read_again(self):
        target = self.draw("back.png", ago=1, data=png() + bytes(2000))
        self.look()
        info = target.stat()
        os.utime(target, ns=(info.st_atime_ns, info.st_mtime_ns - 109))      # as iCloud was seen to do
        real = open

        def guarded(file, *args, **kwargs):
            self.assertNotEqual(Path(file).name, "back.png")
            return real(file, *args, **kwargs)
        with patch.object(figure_days, "open", guarded, create=True):
            self.assertEqual(self.paths(1), ["back.png"])


class Week(Base):
    def test_what_was_not_saved_is_forgotten_after_a_week(self):
        """It leaves the page, and the copies of the app are deleted. The original stays, and so does what was saved."""
        self.look()
        for shade, name in enumerate(("kept.png", "not_saved.png", "replaced.png"), 1):
            self.draw(name, shade)
        self.assertEqual(self.save(0, "kept.png"), "1 saved")
        figure_days.wait_pictures()
        self.draw("replaced.png", 4, ago=-1)
        copies, pictures = self.store / "copies", self.store / "pictures"
        everything = ["kept.png", "not_saved.png", "replaced.png"]
        figure_days.collect(self.root, self.store, noon(-7))
        self.assertEqual([item["path"] for item in self.look(noon(-7))[TODAY]], everything)
        self.assertEqual(len(list(copies.iterdir())), 4)
        figure_days.collect(self.root, self.store, noon(-8))
        found = self.look(noon(-8))
        self.assertEqual({of: [item["path"] for item in items] for of, items in found.items()},
                         {TODAY: ["kept.png"], day(-1): ["replaced.png"]})
        self.assertEqual([path.stem for path in copies.iterdir()], [figure_days.blob(png(shade=4))])
        if sys.platform == "darwin":
            self.assertEqual([path.stem for path in pictures.iterdir()], [figure_days.blob(png(shade=1))])
        self.assertEqual([(self.root / name).read_bytes() for name in everything], [png(shade=n) for n in (1, 2, 4)])
        self.assertEqual(self.selected(), {"kept.png": png(shade=1)})

    def test_a_saved_figure_of_an_old_day_can_be_taken_back(self):
        self.draw("a.png", 1)
        self.save(0, "a.png")
        with patch.object(figure_days.time, "time", lambda: noon(-30)):
            self.assertTrue(self.one()["saved"])
            self.assertEqual(self.save(0), "None saved")
            self.assertEqual(figure_days.of_day(self.root, self.store, TODAY), [])
        self.assertIsNone(self.selected())
        self.assertTrue((self.root / "a.png").is_file())


class Failures(Base):
    def setUp(self):
        super().setUp()
        self.draw("a.png", 1, ago=7)
        self.commit(ago=7)

    def test_damaged_list_locked_repository_missing_git_full_disk(self):
        figure_days.collect(self.root, self.store, NOW)
        (self.store / "figures.sqlite").write_bytes(b"not a database" * 100)
        self.assertEqual(self.paths(7), ["a.png"])
        (self.root / ".git" / "index.lock").write_bytes(b"")
        self.assertEqual(self.paths(7), ["a.png"])
        self.draw("d.png", 2)
        with patch.object(figure_days.shutil, "copyfile", side_effect=OSError(28, "full")), \
                patch.object(figure_days.sys, "platform", "linux"):
            self.assertEqual(figure_days.collect(self.root, self.store, NOW), 1)
        with patch.object(figure_days, "database", side_effect=sqlite3.OperationalError("locked")):
            self.assertEqual(figure_days.collect(self.root, self.store, NOW), 0)
        self.lose_store()
        with patch.object(desktop, "git_command", side_effect=ValueError("Install Git")):
            self.assertEqual(figure_days.collect(self.root, self.store, NOW), 0)
            self.assertEqual(self.look(), {})   # an old figure must not pass as new

    def test_a_folder_without_git_uses_the_file_times(self):
        figure_days.wipe(self.root / ".git")       # Git writes read-only files
        self.assertFalse((self.root / ".git").exists())
        self.assertEqual(self.paths(7), ["a.png"])

    def test_git_only_answers(self):
        index = (self.root / ".git" / "index").stat().st_mtime_ns
        head = self.git(self.root, "for-each-ref")
        self.draw("a.png", 1)
        self.look()
        self.save(7, "a.png")
        self.assertEqual((self.root / ".git" / "index").stat().st_mtime_ns, index)
        self.assertEqual(self.git(self.root, "for-each-ref"), head)


class Saving(Base):
    def setUp(self):
        super().setUp()
        self.draw("a.png", 1)
        self.draw("b.png", 2)
        self.look()

    def test_save_change_and_save_again(self):
        """The new drawing of a saved file comes beside the saved one, with a number. Without a tick both go."""
        self.assertEqual(self.save(0, "a.png", "b.png"), "2 saved")
        self.assertTrue(self.one()["saved"])
        self.assertEqual(self.save(0, "a.png"), "1 saved")
        self.assertEqual(sorted(self.selected()), ["a.png"])
        self.draw("a.png", 40)
        self.assertEqual(self.page(), [("a.png", 1, "Saved"), ("b.png", 2, ""), ("a.png", 40, "New drawing")])
        self.assertEqual(self.save(0, "a.png"), "2 saved")
        self.assertEqual(self.selected(), {"a.png": png(shade=1), "a-2.png": png(shade=40)})
        self.assertEqual(self.save(0), "None saved")
        self.assertFalse((self.root / "selected_figures").exists())
        self.assertEqual((self.root / "a.png").read_bytes(), png(shade=40))

    def test_a_saved_figure_that_is_drawn_again_stays_chosen(self):
        """The owner sees both drawings: the saved one with its tick, the new one without. Saving another figure
        changes neither, and each of the two can be saved or taken out by itself."""
        self.save(0, "a.png")
        self.draw("a.png", 41)
        self.draw("c.png", 3)
        first, second = ("a.png", 1), ("a.png", 41)
        self.assertEqual(self.page(), [(*first, "Saved"), ("b.png", 2, ""), (*second, "New drawing"), ("c.png", 3, "")])
        self.assertEqual(self.save(0, first, "c.png"), "2 saved")
        self.assertEqual(self.selected(), {"a.png": png(shade=1), "c.png": png(shade=3)})
        self.assertEqual(self.save(0, first, second, "c.png"), "3 saved")
        self.assertEqual(self.selected(), {"a.png": png(shade=1), "a-2.png": png(shade=41), "c.png": png(shade=3)})
        self.assertEqual(self.page(), [(*first, "Saved"), ("b.png", 2, ""), (*second, "Saved"), ("c.png", 3, "Saved")])
        self.assertEqual(self.save(0, second, "c.png"), "2 saved")
        self.assertEqual(self.selected(), {"a-2.png": png(shade=41), "c.png": png(shade=3)})

    def test_foreign_files_are_never_touched(self):
        folder = self.root / "selected_figures" / TODAY
        folder.mkdir(parents=True)
        (folder / "a.png").write_bytes(b"mine")
        (folder / "b.png").write_bytes(png(shade=2))       # the same bytes, put there by hand
        self.save(0, "a.png", "b.png")
        self.assertEqual(self.selected(), {"a.png": b"mine", "a-2.png": png(shade=1), "b.png": png(shade=2)})
        self.save(0)
        self.assertEqual(self.selected(), {"a.png": b"mine", "b.png": png(shade=2)})
        self.save(0)
        self.assertTrue(folder.is_dir())                    # not made by the app

    def test_a_copy_the_owner_changed_stays(self):
        self.save(0, "a.png")
        copy = self.root / "selected_figures" / TODAY / "a.png"
        copy.write_bytes(b"annotated")
        self.assertFalse(self.one()["saved"])
        self.save(0)
        self.assertEqual(copy.read_bytes(), b"annotated")
        self.save(0, "a.png")
        self.assertEqual(self.selected(), {"a.png": b"annotated", "a-2.png": png(shade=1)})

    def test_an_interrupted_save_leaves_old_or_new(self):
        """The computer goes off during Save: the saved one is as it was, the new one can still be saved."""
        self.save(0, "a.png")
        self.draw("a.png", 41)
        page = [("a.png", 1, "Saved"), ("b.png", 2, ""), ("a.png", 41, "New drawing")]
        with patch.object(figure_days.os, "link", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.save(0, "a.png")
        self.assertEqual((self.page(), self.selected()["a.png"]), (page, png(shade=1)))
        self.assertEqual(self.save(0, "a.png"), "2 saved")
        self.assertEqual(self.selected(), {"a.png": png(shade=1), "a-2.png": png(shade=41)})
        with patch.object(Path, "unlink", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.save(0, ("a.png", 1))
        self.assertEqual(self.save(0, ("a.png", 1)), "1 saved")
        self.assertEqual((self.page(), self.selected()), (page, {"a.png": png(shade=1)}))
        self.save(0)
        self.assertIsNone(self.selected())

    def test_a_lost_list_makes_no_duplicate(self):
        self.save(0, "a.png")
        self.lose_store()
        self.save(0, "a.png")
        self.assertEqual(self.selected(), {"a.png": png(shade=1)})

    def test_an_unlisted_saved_version_is_not_removed(self):
        self.save(0, "a.png")
        self.save(0, "b.png")
        self.assertEqual(sorted(self.selected()), ["b.png"])
        (self.root / "b.png").unlink()
        shutil.rmtree(self.store / "copies")
        self.assertIn("b.png", self.paths())                # the saved copy is still a source

    def test_only_what_was_listed_can_be_removed(self):
        self.save(0, "a.png", "b.png")
        only = [item["id"] for item in self.look()[TODAY] if item["path"] == "b.png"]
        figure_days.save(self.root, self.store, TODAY, [], only)
        self.assertEqual(sorted(self.selected()), ["a.png"])

    def test_a_moved_figure_keeps_its_copy_and_its_tick(self):
        self.save(0, "a.png")
        (self.root / "figures").mkdir()
        (self.root / "a.png").rename(self.root / "figures" / "a.png")
        self.assertTrue(self.one(path="figures/a.png")["saved"])
        self.save(0)
        self.assertIsNone(self.selected())

    def test_a_link_is_refused(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        try:
            (self.root / "selected_figures").symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("no links")
        self.assertEqual(self.save(0, "a.png"), "selected_figures is not an ordinary folder. Nothing saved.")
        self.assertEqual(list(outside.iterdir()), [])

    def test_only_listed_ids_are_saved(self):
        self.assertEqual(figure_days.save(self.root, self.store, TODAY, ["../../etc"]),
                         "None saved, 1 failed")
        self.assertEqual(figure_days.save(self.root, self.store, "../x", []), "Choose a day.")

    def test_file_to_open(self):
        item = self.one()
        self.assertEqual(figure_days.path_of(self.root, self.store, TODAY, item["id"]), str(self.root / "a.png"))
        self.assertIsNone(figure_days.path_of(self.root, self.store, TODAY, "nothing"))


class Review(Base):
    """One test for each finding of the independent review, and for the rules it found untested."""

    def kept(self, ago=0):
        return {name: data for name, data in (self.selected(ago) or {}).items()}

    def rows(self, table="seen"):
        with closing(sqlite3.connect(self.store / "figures.sqlite")) as db:
            return db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]

    def test_one_copy_never_takes_the_place_of_another(self):
        self.draw("fig.png", 1)
        self.draw("fig-2.png", 2)
        self.save(0, "fig.png", "fig-2.png")
        (self.root / "selected_figures" / TODAY / "fig.png").write_bytes(b"annotated")
        for _ in range(2):
            self.assertEqual(self.save(0, "fig.png", "fig-2.png"), "2 saved")
            self.assertEqual(self.kept(), {"fig.png": b"annotated", "fig-2.png": png(shade=2),
                                           "fig-3.png": png(shade=1)})

    def test_path_names_that_meet(self):
        for number, path in enumerate(("run/loss.png", "x/loss.png", "run--loss.png")):
            self.draw(path, number)
        self.assertEqual(self.save(0, "run/loss.png", "x/loss.png", "run--loss.png"), "3 saved")
        self.assertEqual(sorted(self.kept().values()), sorted(png(shade=n) for n in range(3)))

    def test_a_rename_only_in_case_keeps_a_copy(self):
        self.draw("loss.png", 1)
        self.save(0, "loss.png")
        (self.root / "loss.png").rename(self.root / "Loss.png")
        self.assertEqual(self.paths(), ["Loss.png"])
        self.assertEqual(self.save(0, "Loss.png"), "1 saved")
        self.assertEqual(list(self.kept().values()), [png(shade=1)])

    def test_a_tick_that_cannot_be_had_keeps_the_copy(self):
        with patch.object(figure_days, "COPY_FILE", 10):        # as a movie over the limit
            self.draw("a.png", 1)
            self.save(0, "a.png")
            self.draw("a.png", 2)
            keep, drop = self.ticks(0, "a.png")
            self.draw("a.png", 3)
            self.assertEqual(figure_days.save(self.root, self.store, TODAY, keep, drop), "1 saved, 1 failed")
        self.assertEqual(self.kept(), {"a.png": png(shade=1)})      # the first is saved, the second is gone

    @unittest.skipUnless(hasattr(os, "chflags"), "macOS lock")
    def test_a_locked_figure_does_not_empty_the_project(self):
        self.look()
        target = self.draw("a.png", 1)
        os.chflags(target, stat.UF_IMMUTABLE)
        self.addCleanup(os.chflags, target, 0)
        self.look()
        self.assertEqual(len(list((self.store / "copies").iterdir())), 1)
        self.commit()
        self.assertEqual(self.paths(), ["a.png"])
        self.assertEqual(list((self.store / "copies").iterdir()), [])

    def test_an_odd_commit_does_not_empty_the_project(self):
        self.draw("a.png", 1, ago=3)
        self.commit(ago=3)
        oid = self.git(self.root, "rev-parse", "HEAD:a.png").decode().strip()
        self.git(self.root, "update-index", "--add", "--cacheinfo", "100644," + oid + ",b\udcff.png")
        self.git(self.root, "update-index", "--add", "--cacheinfo", "100644," + oid + ",c.png")
        tree = self.git(self.root, "write-tree").decode().strip()
        head = self.git(self.root, "rev-parse", "HEAD").decode().strip()
        for number, when in enumerate((f"{int(noon(3))} +51800", "99999999999999 +0000", "-100 +0000")):
            body = self.tmp / "commit"
            body.write_bytes(f"tree {tree}\nparent {head}\nauthor a <a@b> {when}\ncommitter a <a@b> {when}\n\nx\n".encode())
            made = self.git(self.root, "hash-object", "-t", "commit", "-w", "--literally", str(body)).decode().strip()
            self.git(self.root, "update-ref", f"refs/heads/odd{number}", made)
        self.assertEqual(self.paths(3), ["a.png"])

    def test_copies_are_counted_before_they_are_made(self):
        self.look()
        for shade in range(5):
            self.draw(f"c{shade}.png", shade)
        made = []

        def copy(source, target):
            made.append(source)
            shutil.copyfile(source, target)
            return True
        with patch.object(figure_days, "COPY_PROJECT", len(png()) * 2 + 8), patch.object(figure_days, "clone", copy):
            self.look()
            self.look()
        self.assertEqual(len(made), 2)

    def test_only_the_last_version_of_a_day_is_copied(self):
        self.look()
        for shade in (1, 2, 3):
            self.draw("a.png", shade)
            self.look()
        self.look(NOW + 3600)       # a version replaced in the last ten minutes keeps its copy too
        self.assertEqual(len(list((self.store / "copies").iterdir())), 1)

    def test_a_copy_that_does_not_match_or_fails_stops_no_other(self):
        self.look()
        self.draw("a.png", 1)
        self.draw("b.png", 2)

        def copy(source, target):
            if source.name == "a.png":
                raise OSError("no")
            shutil.copyfile(source, target)
            return True
        with patch.object(figure_days, "clone", copy):
            self.look()
        self.assertEqual([file.read_bytes() for file in (self.store / "copies").iterdir()], [png(shade=2)])
        shutil.rmtree(self.store / "copies")
        with patch.object(figure_days, "clone", lambda source, target: target.write_bytes(b"drawn again")):
            self.look()
        self.assertEqual(list((self.store / "copies").iterdir()), [])

    def test_committed_figures_get_no_private_copy(self):
        self.look()
        self.draw("a.png", 1)
        self.commit()
        self.look()
        self.assertEqual(list((self.store / "copies").iterdir()), [])

    def test_a_time_in_the_future_counts_as_today(self):
        os.utime(self.draw("a.png", 1), (NOW + 10 * 86400,) * 2)
        self.assertEqual(self.paths(), ["a.png"])

    @unittest.skipIf(os.name == "nt", "modes")
    def test_the_store_is_private_and_what_is_saved_is_not(self):
        self.addCleanup(os.umask, os.umask(0o022))
        self.draw("a.png", 1)
        with patch.object(figure_days, "UMASK", 0o022):
            self.save(0, "a.png")
        folder = self.root / "selected_figures"
        self.assertEqual([stat.S_IMODE(path.stat().st_mode) for path in (folder, folder / TODAY, folder / TODAY / "a.png")],
                         [0o755, 0o755, 0o644])
        self.assertEqual(stat.S_IMODE(self.store.stat().st_mode), 0o700)

    def test_a_windows_computer_ignores_names_it_cannot_make(self):
        self.assertEqual(figure_days.BAD_NAME is None, sys.platform != "win32")
        if sys.platform == "win32":
            return
        target = self.draw("x\\..\\y.png", 1, ago=3)
        self.commit(ago=3)
        target.unlink()
        with patch.object(figure_days, "BAD_NAME", re.compile(r'[\\:*?"<>|]')):
            self.assertEqual(self.paths(3), [])

    def test_a_pointer_of_git_lfs_is_no_figure(self):
        pointer = b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"0" * 64 + b"\nsize 5\n"
        (self.root / ".gitattributes").write_text("*.png filter=lfs\n")
        self.draw("a.png", data=pointer)
        self.assertEqual(self.paths(), [])
        self.commit()
        self.look()
        self.assertEqual(self.rows("history"), 0)

    @unittest.skipIf(os.name == "nt", "a shell command as filter")
    def test_git_starts_no_filter(self):
        (self.root / ".gitattributes").write_text("a.png filter=lfs\nb.png filter=own\n")
        self.draw("a.png", 1)
        self.draw("b.png", 2)
        self.commit(ago=3)
        mark = self.tmp / "started"
        for name in ("lfs", "own"):
            self.git(self.root, "config", f"filter.{name}.clean", f"touch '{mark}'; cat")
        self.draw("a.png", 1)
        self.draw("b.png", 2)
        index = (self.root / ".git" / "index").read_bytes()
        figures.newest(self.root, TODAY)
        self.assertFalse(mark.exists())
        self.assertEqual((self.root / ".git" / "index").read_bytes(), index, "an optional lock wrote the index")

    def test_removal_waits_for_a_picture_and_none_brings_the_store_back(self):
        self.draw("a.png", 1)
        item, = self.look()[TODAY]
        started, go, removed = threading.Event(), threading.Event(), threading.Event()

        def slow(source, target):
            started.set()
            go.wait(5)
            target.write_bytes(b"picture")
        target = self.store / "pictures" / "x.png"
        with patch.object(figure_days, "shrink", slow):
            making = threading.Thread(target=figure_days.make_picture, args=(self.root, self.store, item, target))
            making.start()
            self.assertTrue(started.wait(5))
            removing = threading.Thread(target=lambda: (figure_days.remove(self.store), removed.set()))
            removing.start()
            self.assertFalse(removed.wait(.2))
            go.set()
            making.join()
            removing.join()
            figure_days.make_picture(self.root, self.store, item, target)
        self.assertFalse(self.store.exists())

    @unittest.skipUnless(hasattr(os, "chflags"), "a flag stands in for iCloud")
    def test_saved_copies_that_are_only_in_the_cloud(self):
        self.draw("a.png", 1)
        self.save(0, "a.png")
        with patch.object(figures, "DATALESS", stat.UF_HIDDEN):
            os.chflags(self.root / "selected_figures" / TODAY / "a.png", stat.UF_HIDDEN)
            self.assertTrue(self.one()["saved"])
            self.assertEqual(self.save(0, "a.png"), "1 saved")
            self.assertEqual(sorted(self.kept()), ["a.png"])
            self.assertEqual(self.save(0), "None saved, 1 failed")
            self.assertTrue(self.one()["saved"])

    def test_a_figure_drawn_after_the_page_was_read_is_not_touched(self):
        self.draw("a.png", 1)
        keep, drop = self.ticks(0)
        self.draw("c.png", 3)
        self.save(0, "c.png")
        figure_days.save(self.root, self.store, TODAY, keep, drop)      # of the page that did not show it yet
        self.assertEqual(self.selected(), {"c.png": png(shade=3)})

    def test_a_popped_stash_keeps_its_day(self):
        self.draw("a.png", 1, ago=7)
        self.commit(ago=7)
        self.draw("a.png", 2)
        self.git(self.root, "stash", "-q", when=datetime.fromtimestamp(noon(5), figures.ZONE).isoformat())
        self.look()
        self.git(self.root, "stash", "pop", "-q")
        self.assertEqual(self.paths(), [])
        self.assertEqual(self.paths(5), ["a.png"])

    def test_an_amend_does_not_date_a_new_figure_back(self):
        self.draw("a.png", 1, ago=3)
        self.commit(ago=3)
        self.draw("b.png", 2)
        self.git(self.root, "add", "-A")
        self.git(self.root, "commit", "-q", "--amend", "--no-edit")
        self.assertEqual(self.paths(), ["b.png"])
        self.assertEqual(self.paths(3), ["a.png"])

    def test_one_entry_per_content(self):
        self.draw("a.png", 1, ago=7)
        self.commit(ago=7)
        self.look()
        (self.root / "a.png").rename(self.root / "b.png")
        self.draw("a.png", 2)
        self.assertEqual(self.paths(7), ["b.png"])
        for old, new in (("b.png", "B.png"), ("B.png", unicodedata.normalize("NFC", "\u00e9.png"))):
            (self.root / old).rename(self.root / new)
            self.assertEqual(self.paths(7), [new])
        (self.root / new).rename(self.root / unicodedata.normalize("NFD", new))
        self.assertEqual(len(self.paths(7)), 1)

    def test_an_older_version_is_opened_as_a_read_only_copy(self):
        self.look()
        self.draw("a.png", 1, ago=2)
        item = self.look()[day(2)][0]
        self.draw("a.png", 2)
        opened = Path(figure_days.path_of(self.root, self.store, day(2), item["id"]))
        self.assertEqual(opened.read_bytes(), png(shade=1))
        self.assertEqual(opened.parent.parent, self.store / "open")
        self.assertFalse(stat.S_IMODE(opened.stat().st_mode) & 0o222)
        figure_days.remove(self.store)
        self.assertFalse(self.store.exists())

    def test_elsewhere_one_odd_name_and_no_second_reading(self):
        self.draw("a.png", 1)
        with patch.object(figure_days.sys, "platform", "linux"):
            with patch.object(figure_days, "file_of", side_effect=OSError("name")):
                (self.root / "a.png").unlink()
                self.look()
            self.draw("b.png", 2)
            figure_days.of_day(self.root, self.store, TODAY)
            with patch.object(figure_days, "read", side_effect=AssertionError("read twice")):
                item = self.one(path="b.png")
        self.assertEqual(item["picture"], str(self.root / "b.png"))

    def test_elsewhere_a_name_that_cannot_be_written_and_the_open_limit(self):
        self.draw("a.png", 1, ago=2)
        self.commit(ago=2)
        (self.root / "a.png").unlink()      # the version can be had from Git only
        with patch.object(figure_days.sys, "platform", "linux"):
            with patch.object(figure_days, "OPEN_LIMIT", 0):
                self.assertIsNone(self.one(2)["picture"])
                self.assertFalse((self.store / "open").exists())
            with patch.object(figure_days, "file_of", side_effect=OSError("name")):
                self.assertIsNone(self.one(2)["picture"])
            self.assertEqual(Path(self.one(2)["picture"]).read_bytes(), png(shade=1))

    def test_a_list_damaged_inside_is_made_anew(self):
        self.draw("a.png", 1)
        self.look()
        real, calls = figure_days.refresh, []

        def damaged(*args):
            calls.append(1)
            if len(calls) == 1:
                raise sqlite3.DatabaseError("database disk image is malformed")
            return real(*args)
        for work in (self.paths, lambda: figure_days.collect(self.root, self.store, NOW)):
            calls.clear()
            with patch.object(figure_days, "refresh", damaged):
                work()
            self.assertEqual(len(calls), 2)

    def test_a_file_that_appears_just_now_is_not_overwritten(self):
        self.draw("a.png", 1)
        target = self.root / "selected_figures" / TODAY / "a.png"

        def appears(path, folder=False):
            if not folder:
                target.write_bytes(b"own")
        with patch.object(figure_days, "rights", appears):
            self.assertEqual(self.save(0, "a.png"), "None saved, 1 failed")
        self.assertEqual(self.kept(), {"a.png": b"own"})

    def test_old_versions_go_at_the_check_only(self):
        for shade in (1, 2, 3, 2, 4, 5):
            self.draw("a.png", shade)
            self.look()
        self.assertEqual(self.rows(), 5)
        figure_days.collect(self.root, self.store, NOW)
        self.assertEqual(self.rows(), 5)        # replaced less than 7 days ago
        figure_days.collect(self.root, self.store, NOW + 8 * 86400)
        self.assertEqual(self.rows(), 1)
        self.assertEqual(self.paths(), ["a.png"])

    def test_commits_are_read_once(self):
        self.draw("a.png", 1, ago=3)
        self.commit(ago=3)
        rows, tips, _ = figure_days.committed(self.root, [], 10)
        self.assertEqual(len(rows), 1)
        self.draw("b.png", 2)
        self.commit()
        self.assertEqual([row[1] for row in figure_days.committed(self.root, tips, 10)[0]], ["b.png"])
        self.assertEqual(len(figure_days.committed(self.root, ["1" * 40], 10)[0]), 2)


class Recheck(Base):
    """One test for each point of the second review."""

    def test_an_own_file_that_appears_after_the_name_was_chosen(self):
        self.draw("a.png", 1)
        target = self.root / "selected_figures" / TODAY / "a.png"
        choose = figure_days.target_name

        def chosen(*args):
            answer = choose(*args)
            target.write_bytes(b"own")
            return answer
        with patch.object(figure_days, "target_name", chosen):
            self.assertEqual(self.save(0, "a.png"), "None saved, 1 failed")
        self.assertEqual(target.read_bytes(), b"own")

    @unittest.skipIf(os.name == "nt", "modes")
    def test_a_folder_that_is_written_while_it_is_removed_stays_readable(self):
        folder = self.tmp / "busy"
        folder.mkdir()
        (folder / "new").write_bytes(b"x")

        def not_empty(path, onerror):
            onerror(os.rmdir, str(path), None)
        with patch.object(figure_days.shutil, "rmtree", not_empty):
            figure_days.wipe(folder)
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)

    def test_merges_are_read_combined_and_from_a_subfolder(self):
        top = self.root
        self.root = top / "project"
        self.draw("a.png", 1, ago=3)
        self.commit(ago=3, root=top)
        self.git(top, "switch", "-qc", "side")
        self.draw("a.png", 2, ago=4)      # another time, so that Git reads it
        self.commit(ago=3, root=top)
        self.git(top, "switch", "-q", "main")
        self.draw("a.png", 3, ago=5)      # another time, so that Git reads it
        self.commit(ago=3, root=top)
        with self.assertRaises(subprocess.CalledProcessError):
            self.git(top, "merge", "-q", "side")
        self.draw("a.png", 4, ago=6)      # another time, so that Git reads it
        self.commit(ago=3, root=top)
        asked, real = [], figure_days.git

        def git(root, *args, **kwargs):
            asked.append(args)
            return real(root, *args, **kwargs)
        with patch.object(figure_days, "git", git):
            rows = figure_days.committed(self.root, [], 10)[0]
        log, = [args for args in asked if args[0] == "log"]
        self.assertTrue("-c" in log and "-m" not in log)        # -m needs 1.5 GB for a large fork
        self.assertEqual(({row[1] for row in rows}, len(rows)), ({"a.png"}, 4))

    def test_the_same_bytes_long_after_keep_their_day(self):
        self.look()
        for shade, hour in ((1, 0), (2, 60)):
            os.utime(self.draw("a.png", shade), (noon(8) + hour,) * 2)
            self.look(noon(8) + hour)
        figure_days.collect(self.root, self.store, NOW)
        self.assertEqual(self.rows_of_seen(), 1)
        self.draw("a.png", 1)
        self.assertEqual(self.paths(), [])
        self.assertEqual([item["path"] for item in self.look(noon(1))[day(8)]], ["a.png"])     # as the page was yesterday

    def rows_of_seen(self):
        with closing(sqlite3.connect(self.store / "figures.sqlite")) as db:
            return db.execute("SELECT COUNT(*) FROM seen").fetchone()[0]

    def test_a_figure_drawn_again_just_before_save(self):
        self.look()
        self.draw("a.png", 1)
        keep, drop = self.ticks(0, "a.png")
        self.draw("a.png", 2)
        self.assertEqual(figure_days.save(self.root, self.store, TODAY, keep, drop), "1 saved")
        self.assertEqual(self.selected(), {"a.png": png(shade=1)})

    def test_each_writer_has_its_own_part_and_old_ones_go(self):
        self.look()
        self.draw("a.png", 1)
        parts = []

        def copy(source, target):
            parts.append(target.name)
            shutil.copyfile(source, target)
            return True
        with patch.object(figure_days, "clone", copy):
            self.look()
        self.assertEqual(parts, [f"part-{os.getpid()}-{threading.get_ident()}"])
        left = self.store / "copies" / "part-1-2"
        left.write_bytes(b"cut off")
        self.look()
        self.assertTrue(left.exists())              # it may be written just now
        with patch.object(figure_days.time, "time", return_value=time.time() + 7200):
            self.look()
        self.assertFalse(left.exists())

    @unittest.skipUnless(hasattr(os, "chflags"), "a flag stands in for iCloud")
    def test_a_cloud_copy_of_another_version_of_the_same_size(self):
        old, new = png(shade=1), png(shade=1)[:-1] + b"x"
        self.draw("a.png", data=old)
        self.save(0, "a.png")
        folder = self.root / "selected_figures" / TODAY
        with patch.object(figures, "DATALESS", stat.UF_HIDDEN):
            os.chflags(folder / "a.png", stat.UF_HIDDEN)
            self.draw("a.png", data=new)
            self.assertEqual(self.save(0, "a.png"), "2 saved")
            self.assertEqual((folder / "a-2.png").read_bytes(), new)
            self.assertEqual([word for _, _, word in self.page()], ["Saved", "Saved"])

    def test_renamed_only_in_case_and_drawn_again(self):
        """The owner sees the saved drawing and the new one, and both can be kept."""
        self.draw("loss.png", 1)
        self.save(0, "loss.png")
        (self.root / "loss.png").rename(self.root / "Loss.png")
        self.draw("Loss.png", 2)
        self.assertEqual([(shade, word == "Saved") for _, shade, word in self.page()], [(1, True), (2, False)])
        self.assertEqual(self.save(0, "loss.png", "Loss.png"), "2 saved")
        self.assertEqual(self.selected(), {"loss.png": png(shade=1), "Loss-2.png": png(shade=2)})
        self.assertEqual(self.save(0), "None saved")
        self.assertIsNone(self.selected())

    def test_an_older_day_can_be_unticked_after_a_rename_in_case(self):
        self.look()
        self.draw("loss.png", 1, ago=2)
        self.save(2, "loss.png")
        (self.root / "loss.png").rename(self.root / "Loss.png")
        self.draw("Loss.png", 2)
        self.assertEqual(self.save(2), "None saved")
        self.assertIsNone(self.selected(2))

    @unittest.skipIf(os.name == "nt", "modes")
    def test_a_disk_that_refuses_chmod(self):
        self.look()
        self.draw("a.png", 1, ago=2)
        item = self.look()[day(2)][0]
        self.draw("a.png", 2)
        with patch.object(figure_days, "UMASK", 0o022), \
                patch.object(figure_days.os, "chmod", side_effect=PermissionError("refused")):
            self.assertEqual(self.save(0, "a.png"), "1 saved")
            self.assertIsNotNone(figure_days.path_of(self.root, self.store, day(2), item["id"]))


class Repair(Base):
    """What the review of version 24 found. Each test says what the owner sees."""

    def move(self, old, new):
        (self.root / new).parent.mkdir(parents=True, exist_ok=True)
        os.replace(self.root / old, self.root / new)

    def check(self, at=None):
        """The five-minute check, on another day with the clock of that day."""
        figure_days.collect(self.root, self.store, at or time.time())

    def at(self, moment):
        """The clock of the app stands at this moment."""
        return patch.object(figure_days.time, "time", lambda: moment)

    # --- 1. a saved picture is never lost ---

    def test_no_click_on_save_loses_the_saved_drawing_of_a_file_that_was_drawn_again(self):
        """The owner saved loss.png, a script draws it again. The first drawing stays, whatever is ticked, until its own
        tick is taken away."""
        self.draw("other.png", 3)
        self.draw("loss.png", 1)
        self.save(0, "loss.png")
        self.draw("loss.png", 2)
        page = [("other.png", 3, ""), ("loss.png", 1, "Saved"), ("loss.png", 2, "New drawing")]
        self.assertEqual(self.page(), page)
        self.assertEqual(self.save(0, ("loss.png", 1)), "1 saved")                  # nothing was changed
        self.assertEqual(self.selected(), {"loss.png": png(shade=1)})
        self.assertEqual(self.save(0, ("loss.png", 1), "other.png"), "2 saved")     # another one is ticked
        self.assertEqual(self.selected(), {"loss.png": png(shade=1), "other.png": png(shade=3)})
        self.assertEqual(self.save(0, ("loss.png", 2)), "1 saved")                  # the new one instead of the first
        self.assertEqual(self.selected(), {"loss.png": png(shade=2)})

    def test_a_saved_file_that_was_renamed_and_drawn_again(self):
        """plot.png is saved and renamed to plot_good.png, and plot.png is drawn again. The tick is at plot_good.png."""
        self.draw("plot.png", 1)
        self.save(0, "plot.png")
        self.move("plot.png", "plot_good.png")
        self.draw("plot.png", 2)
        self.draw("third.png", 3)
        self.assertEqual(self.page(), [("plot_good.png", 1, "Saved"), ("plot.png", 2, ""), ("third.png", 3, "")])
        self.assertEqual(self.save(0, "plot_good.png", "third.png"), "2 saved")
        self.assertEqual(self.selected(), {"plot.png": png(shade=1), "third.png": png(shade=3)})
        self.assertEqual(self.save(0, "plot_good.png", "plot.png"), "2 saved")
        self.assertEqual(self.selected(), {"plot.png": png(shade=1), "plot-2.png": png(shade=2)})

    def test_a_saved_file_that_was_moved_over_another_saved_one(self):
        """Both stay on the page with a tick, both as x.png. Taking one tick away takes out that one."""
        self.draw("x.png", 1)
        self.draw("y.png", 2)
        self.save(0, "x.png", "y.png")
        self.move("y.png", "x.png")
        self.assertEqual(self.page(), [("x.png", 1, "Saved"), ("x.png", 2, "Saved")])
        self.draw("z.png", 3)
        self.assertEqual(self.save(0, "x.png", "z.png"), "3 saved")
        self.assertEqual(self.selected(), {"x.png": png(shade=1), "y.png": png(shade=2), "z.png": png(shade=3)})
        self.assertEqual(self.save(0, ("x.png", 1), "z.png"), "2 saved")
        self.assertEqual(self.selected(), {"x.png": png(shade=1), "z.png": png(shade=3)})

    def test_a_script_that_keeps_the_drawing_before(self):
        """Each run moves plot.png to plot_prev.png. The one that was saved in between is there after a month."""
        for shade in range(1, 6):
            if shade > 1:
                self.move("plot.png", "plot_prev.png")
            self.draw("plot.png", shade)
            self.page()
            if shade == 2:
                self.save(0, "plot.png")
        self.assertEqual(self.page(), [("plot.png", 2, "Saved"), ("plot_prev.png", 4, ""), ("plot.png", 5, "New drawing")])
        self.check(noon(-20))
        with self.at(noon(-20)):
            self.assertEqual(self.page(), [("plot.png", 2, "Saved")])
        self.assertEqual(self.selected(), {"plot.png": png(shade=2)})

    def test_a_file_that_was_renamed_after_the_page_was_read(self):
        """The page still shows the old name. Its tick, and the tick that is taken away, mean the same picture."""
        self.draw("a.png", 1)
        self.draw("b.png", 2)
        self.save(0, "a.png")
        keep, drop = self.ticks(0, "b.png")
        self.move("a.png", "one.png")
        self.move("b.png", "two.png")
        shutil.rmtree(self.store / "copies")                # the moved file is the only place that has it
        self.assertEqual(figure_days.save(self.root, self.store, TODAY, keep, drop), "1 saved")
        self.assertEqual(self.selected(), {"two.png": png(shade=2)})
        self.assertEqual(self.page(), [("one.png", 1, ""), ("two.png", 2, "Saved")])

    def test_two_saved_files_with_one_content(self):
        """The installed version saved each file. The owner sees every copy, and can take out each by itself."""
        for path in ("a.png", "copy/a.png"):
            self.draw(path, 1)
        self.save(0, "a.png")
        with closing(sqlite3.connect(self.store / "figures.sqlite")) as db, db:
            db.execute("INSERT INTO saved VALUES (?,?,?,?)", (TODAY, "copy--a.png", "copy/a.png", figure_days.blob(png(shade=1))))
        folder = self.root / "selected_figures" / TODAY
        (folder / "copy--a.png").write_bytes(png(shade=1))
        self.assertEqual(self.page(), [("a.png", 1, "Saved"), ("copy/a.png", 1, "Saved")])
        self.assertEqual(self.save(0, "a.png"), "1 saved")
        self.assertEqual(sorted(self.selected()), ["a.png"])
        (self.root / "a.png").unlink()
        self.assertEqual(self.page(), [("copy/a.png", 1, "Saved")])         # the tick goes where the picture is

    def test_a_list_of_the_installed_version(self):
        """The installed one noted its last check only as "yes", and a list of figures that were left out. What was
        saved with it is shown as saved, also when it was drawn again."""
        first, second, third = (figure_days.blob(png(shade=shade)) for shade in (1, 2, 3))
        for name, shade in (("a.png", 1), ("b.png", 2)):
            self.draw(name, shade, ago=2)
            self.draw(f"selected_figures/{day(2)}/{name}", shade)
        self.draw("c.png", 3, ago=1)
        self.store.mkdir()
        with closing(sqlite3.connect(self.store / "figures.sqlite")) as db, db:
            for table in ("files(path TEXT PRIMARY KEY, size INTEGER, mtime INTEGER, oid TEXT)",
                          "seen(oid TEXT, path TEXT, at REAL, uncommitted INTEGER, PRIMARY KEY(oid, path))",
                          "history(oid TEXT, path TEXT, at REAL, local INTEGER, PRIMARY KEY(oid, path))",
                          "saved(day TEXT, name TEXT, path TEXT, oid TEXT, PRIMARY KEY(day, name, oid, path))",
                          "left_out(day TEXT, path TEXT, PRIMARY KEY(day, path))",
                          "meta(key TEXT PRIMARY KEY, value TEXT)", "born(oid TEXT PRIMARY KEY, at REAL) WITHOUT ROWID"):
                db.execute("CREATE TABLE " + table)
            for path, oid, ago in (("a.png", first, 2), ("b.png", second, 2), ("c.png", third, 1)):
                info = (self.root / path).stat()
                db.execute("INSERT INTO files VALUES (?,?,?,?)", (path, info.st_size, info.st_mtime_ns, oid))
                db.execute("INSERT INTO seen VALUES (?,?,?,1)", (oid, path, noon(ago)))
            db.executemany("INSERT INTO saved VALUES (?,?,?,?)", [(day(2), "a.png", "a.png", first), (day(2), "b.png", "b.png", second)])
            db.execute("INSERT INTO left_out VALUES (?,?)", (day(1), "c.png"))
            db.executemany("INSERT INTO meta VALUES (?,?)", [("checked", "yes"), (f"made/selected_figures/{day(2)}", "yes")])
        self.draw("b.png", 4)
        self.assertEqual(self.page(2), [("a.png", 1, "Saved"), ("b.png", 2, "Saved")])
        self.assertEqual((self.page(1), self.page()), ([("c.png", 3, "")], [("b.png", 4, "")]))
        self.assertEqual(self.save(2, "a.png"), "1 saved")
        self.assertEqual(self.selected(2), {"a.png": png(shade=1)})

    # --- 2 and 11. a list that is busy ---

    def test_a_busy_list_is_neither_an_empty_page_nor_one_without_ticks(self):
        """The owner sees "Busy, try again" over the page as it was. Save answers the same and changes nothing."""
        self.draw("a.png", 1)
        self.draw("b.png", 2)
        self.save(0, "a.png")
        keep, drop = self.ticks(0, "b.png")
        connect = sqlite3.connect
        with closing(connect(self.store / "figures.sqlite")) as other, \
                patch.object(figure_days.sqlite3, "connect", lambda path, timeout: connect(path, timeout=.01)):
            other.execute("BEGIN EXCLUSIVE")
            for ask in (lambda: figure_days.look(self.root, self.store), self.page,
                        lambda: figure_days.path_of(self.root, self.store, TODAY, keep[0])):
                with self.assertRaisesRegex(figure_days.Busy, "^Busy, try again$"):
                    ask()
            self.assertEqual(figure_days.save(self.root, self.store, TODAY, keep, drop), "Busy, try again")
            other.rollback()
        self.assertEqual(self.selected(), {"a.png": png(shade=1)})
        self.assertEqual(self.page(), [("a.png", 1, "Saved"), ("b.png", 2, "")])

    # --- 3. a picture that was deleted, and the PDF beside it ---

    def test_a_deleted_picture_does_not_hide_the_pdf_beside_it(self):
        """loss.png is deleted, loss.pdf is there. The owner sees the PDF."""
        self.draw("out/loss.png", 1)
        self.draw("out/loss.pdf", data=pdf())
        self.assertEqual(self.paths(), ["out/loss.png"])
        self.check()
        (self.root / "out/loss.png").unlink()
        self.assertIn("out/loss.pdf", self.paths())
        self.draw("out/loss.png", 2)
        self.assertEqual(self.paths(), ["out/loss.png"])

    # --- 4. a saved picture opens from its copy ---

    def test_a_saved_picture_opens_and_has_its_small_picture_after_a_month(self):
        """The original was drawn again, Git does not know it. A click opens the saved drawing, from a file of its own."""
        self.check()
        self.draw("a.png", 1)
        self.save(0, "a.png")
        self.draw("a.png", 2)
        figure_days.wait_pictures()
        self.check(noon(-20))
        self.assertEqual([file.stem for file in (self.store / "copies").iterdir()], [])
        with self.at(noon(-20)), patch.object(figure_days, "shrink", shutil.copyfile):
            item = self.one()
            opened = Path(figure_days.path_of(self.root, self.store, TODAY, item["id"]))
            self.assertEqual(opened.read_bytes(), png(shade=1))
            self.assertNotIn(self.root, opened.parents)     # what a program writes there does not change what was saved
            found, = self.look(noon(-20))[TODAY]
            small = self.tmp / "small.png"
            figure_days.make_picture(self.root, self.store, found, small)
            self.assertEqual(small.read_bytes(), png(shade=1))

    def test_a_small_picture_shows_the_drawing_of_its_tile(self):
        """A script draws a.png again in the moment in which its small picture is made. The owner never sees the new
        drawing on the tile of the saved one."""
        self.check()
        self.draw("a.png", 1)
        self.save(0, "a.png")
        figure_days.wait_pictures()
        for file in (self.store / "pictures").glob("*.png"):
            file.unlink()

        def shrink(source, target):
            if source == self.root / "a.png":
                self.draw("a.png", 2)
            shutil.copyfile(source, target)
        with patch.object(figure_days.sys, "platform", "darwin"), patch.object(figure_days, "shrink", shrink), \
                patch.object(figure_days, "clone", lambda *_: False):       # only macOS itself has this call
            for expected in ({}, {1: 1, 2: 2}):
                self.page()
                figure_days.wait_pictures()
                pictures = {self.shade(item): item["picture"] for item in figure_days.of_day(self.root, self.store, TODAY)}
                figure_days.wait_pictures()
                self.assertEqual({shade: next(n for n in (1, 2) if Path(file).read_bytes() == png(shade=n))
                                  for shade, file in pictures.items() if file}, expected)

    def test_what_was_ticked_is_saved_although_another_file_took_its_place(self):
        """A script moves plot.png to plot_prev.png while the owner picks. The drawing that they ticked is saved, also when
        the check came in between. Then the page shows both."""
        self.check(noon(1) - 7200)
        for path, shade, at in (("plot_prev.png", 1, -3600), ("plot.png", 2, -1800)):
            os.utime(self.draw(path, shade), (noon(1) + at,) * 2)
        with self.at(noon(1)):
            self.check(noon(1))
            ticked = self.ticks(1, "plot_prev.png")
        self.move("plot.png", "plot_prev.png")
        self.check(noon(1) + 60)
        with self.at(noon(1) + 120):
            self.assertEqual(figure_days.save(self.root, self.store, day(1), *ticked), "1 saved")
            self.assertEqual(self.page(1), [("plot_prev.png", 1, "Saved"), ("plot_prev.png", 2, "New drawing")])
        self.assertEqual(self.selected(1), {"plot_prev.png": png(shade=1)})

    # --- 5. what comes to a path on a later day ---

    def test_a_drawing_of_yesterday_moved_over_another_of_yesterday(self):
        """Today run2/loss.png is moved over loss.png, and run2/err.png over err.png. The page of yesterday shows all
        four, and each can be saved all week."""
        with self.at(noon(1) + 60):
            self.check()
            for path, shade, second in (("run2/loss.png", 4, 0), ("loss.png", 5, 30), ("err.png", 6, 0), ("run2/err.png", 7, 30)):
                os.utime(self.draw(path, shade), (noon(1) + second,) * 2)
            self.check(noon(1) + 60)
        for path in ("loss.png", "err.png"):
            self.move("run2/" + path, path)
        for moment in (NOW, NOW + 3600, noon(-5), noon(-6) + 11 * 3600):      # until the evening of the last day
            self.check(moment)
            with self.at(moment):
                self.assertEqual(self.page(1), [("err.png", 6, ""), ("loss.png", 4, ""), ("err.png", 7, ""), ("loss.png", 5, "")])
        self.assertEqual(self.save(1, ("loss.png", 5)), "1 saved")
        self.assertEqual(self.selected(1), {"loss.png": png(shade=5)})
        self.assertIn(("loss.png", 4, "New drawing"), self.page(1))         # it came to that place later
        self.save(1, ("loss.png", 4))
        self.assertIn(("loss.png", 5, ""), self.page(1))                    # the earlier one is not new
        self.assertEqual(self.page(), [])
        self.check(noon(-7))
        self.assertEqual(self.table("stood"), [])

    def test_a_file_of_yesterday_that_comes_from_elsewhere(self):
        """As the test before, with a file that the app never saw, for example from a computer that calculates."""
        with self.at(noon(1) + 60):
            self.check()
            self.draw("loss.png", 5, ago=1)
            self.check(noon(1) + 60)
            self.check(noon(1) + 7200)
        os.utime(self.draw("loss.png", 6), (noon(1) + 3600,) * 2)
        self.assertEqual(self.page(1), [("loss.png", 5, ""), ("loss.png", 6, "")])
        self.draw("loss.png", 7)                            # both are replaced
        self.assertEqual(self.page(1), [("loss.png", 5, ""), ("loss.png", 6, "")])
        self.assertEqual(self.page(), [("loss.png", 7, "")])

    def test_the_last_drawing_before_midnight_is_the_one_of_the_day(self):
        """A figure drawn again just before midnight is seen just after it. Yesterday has one entry, the last one."""
        midnight = figures.midnight(TODAY)
        self.check(midnight - 1200)
        for shade, drawn, seen in ((1, -900, -600), (2, -120, 180)):
            os.utime(self.draw("loss.png", shade), (midnight + drawn,) * 2)
            self.check(midnight + seen)
        self.assertEqual(self.page(1), [("loss.png", 2, "")])
        self.draw("loss.png", 3)
        self.assertEqual((self.page(1), self.page()), ([("loss.png", 2, "")], [("loss.png", 3, "")]))

    def test_a_script_that_goes_back_to_an_earlier_drawing(self):
        """Yesterday 1, 2 and again 1. Today it is drawn anew. The page of yesterday shows 1, what was there at night."""
        with self.at(noon(1)):
            self.check()
        for hour, shade in enumerate((1, 2, 1)):
            os.utime(self.draw("plot.png", shade), (noon(1) + 3600 * hour,) * 2)
            self.check(noon(1) + 3600 * hour + 60)
        self.draw("plot.png", 3)
        self.assertEqual((self.page(1), self.page()), ([("plot.png", 1, "")], [("plot.png", 3, "")]))
        self.check(NOW + 3600)
        self.assertEqual(self.page(1), [("plot.png", 1, "")])           # its private copy is there too

    def table(self, name):
        with closing(sqlite3.connect(self.store / "figures.sqlite")) as db:
            return db.execute("SELECT * FROM " + name).fetchall()

    # --- 8 and 9. what is only in the cloud ---

    @contextmanager
    def cloud(self):
        """A flag stands for "only in the cloud". Gives the files that were read and the folders that were looked into
        all the same: there the real app waits for the network."""
        waited, lstat, whole = [], os.lstat, Path.read_bytes

        def far(path):
            try:
                return bool(lstat(path).st_flags & stat.UF_HIDDEN)
            except OSError:
                return False

        def look_at(path, *args, **kwargs):
            waited.extend(folder.name for folder in Path(path).parents if self.root in folder.parents and far(folder))
            return lstat(path, *args, **kwargs)

        def read_bytes(path):
            if far(path):
                waited.append(path.name)
                os.chflags(path, 0)                 # it comes back
            return whole(path)
        with patch.object(figures, "DATALESS", stat.UF_HIDDEN), patch.object(os, "lstat", look_at), \
                patch.object(Path, "read_bytes", read_bytes):
            yield waited

    @unittest.skipUnless(hasattr(os, "chflags"), "a flag stands in for the cloud")
    def test_neither_the_page_nor_its_small_pictures_wait_for_the_cloud(self):
        """The owner sees every figure at once, without a small picture where only the cloud has it. Removing the
        project waits for a small picture that is being made, so that must not wait either."""
        self.draw("gone.png", 1, ago=3)
        self.draw("results/run/b.png", 2)
        self.draw("a.png", 3)
        self.save(3, "gone.png")
        (self.root / "gone.png").unlink()
        self.commit()                               # Git has them, and is not in the cloud
        self.draw("new.png", 4)
        self.look()
        shutil.rmtree(self.store / "copies")
        for path in ("a.png", "new.png", "results", f"selected_figures/{day(3)}"):
            os.chflags(self.root / path, stat.UF_HIDDEN)
        today = [("a.png", 3, ""), ("results/run/b.png", 2, ""), ("new.png", 4, "")]
        with self.cloud() as waited, patch.object(figure_days, "shrink", shutil.copyfile):
            for system in ("linux", "darwin"):
                with patch.object(figure_days.sys, "platform", system):
                    self.assertEqual((self.page(3), self.page()), ([("gone.png", 1, "Saved")], today))
                    figure_days.wait_pictures()
                    small = {item["path"]: item["picture"] for item in figure_days.of_day(self.root, self.store, TODAY)}
                    self.assertEqual([path for path in small if small[path]], ["a.png", "results/run/b.png"])
            self.assertEqual(waited, [])
            # Only what the owner asks for brings a file back: here one click on Save. Then it has its picture too.
            self.assertEqual(self.save(0, "new.png"), "1 saved")
            self.assertEqual(waited, ["new.png"])
            self.page()
            figure_days.wait_pictures()
            self.assertEqual(Path(self.one(path="new.png")["picture"]).read_bytes(), png(shade=4))

    @unittest.skipUnless(hasattr(os, "chflags"), "a flag stands in for the cloud")
    def test_a_file_that_comes_from_the_cloud_is_compared(self):
        """Another computer drew a.png again, and only the cloud has it. Save writes the drawing that the owner ticked."""
        self.draw("a.png", 1)
        self.commit()
        keep, drop = self.ticks(0, "a.png")
        os.chflags(self.draw("a.png", 2), stat.UF_HIDDEN)
        with self.cloud() as waited:
            self.assertEqual(figure_days.save(self.root, self.store, TODAY, keep, drop), "1 saved")
            self.assertEqual(waited, ["a.png"])
        self.assertEqual(self.selected(), {"a.png": png(shade=1)})

    @unittest.skipUnless(hasattr(os, "chflags"), "a flag stands in for the cloud")
    def test_saved_pictures_of_an_old_day_that_are_only_in_the_cloud(self):
        """After a month the owner still sees them as saved. Save says "2 saved", for nothing that was asked failed."""
        for shade, path in enumerate(("a.png", "b.png", "c.png"), 1):
            self.draw(path, shade)
        self.save(0, "a.png", "b.png", "c.png")
        for shade, path in enumerate(("a.png", "b.png", "c.png"), 4):
            self.draw(path, shade)
        folder = self.root / "selected_figures" / TODAY
        for path in ("a.png", "b.png"):
            os.chflags(folder / path, stat.UF_HIDDEN)
        self.check(noon(-20))
        with self.cloud() as waited, self.at(noon(-20)):
            self.assertEqual(self.page(), [("a.png", 1, "Saved"), ("b.png", 2, "Saved"), ("c.png", 3, "Saved")])
            self.assertEqual(self.save(0, "a.png", "b.png"), "2 saved")
            self.assertEqual(self.save(0, "a.png"), "1 saved, 1 failed")      # b.png cannot be compared now, and stays
            self.assertEqual(waited, [])
            self.assertEqual(self.page(), [("a.png", 1, "Saved"), ("b.png", 2, "Saved")])
        self.assertEqual(sorted(self.selected()), ["a.png", "b.png"])

    # --- 13. a file that is there already ---

    def test_a_picture_that_is_in_the_folder_already_shows_as_saved_after_save(self):
        """After a lost list, or when the owner put it there by hand. It is not written twice, and as the app cannot
        tell whose file it is, it only loses its tick when that is taken away."""
        self.draw("a.png", 1)
        self.save(0, "a.png")
        self.lose_store()
        self.assertEqual(self.page(), [("a.png", 1, "")])
        self.assertEqual(self.save(0, "a.png"), "1 saved")
        self.assertEqual((self.page(), self.selected()), ([("a.png", 1, "Saved")], {"a.png": png(shade=1)}))
        self.assertEqual(self.save(0), "None saved")
        self.assertEqual((self.page(), self.selected()), ([("a.png", 1, "")], {"a.png": png(shade=1)}))
        (self.root / "selected_figures" / TODAY / "a.png").unlink()
        self.save(0, "a.png")
        self.save(0)                                        # this one the app wrote itself
        self.assertEqual(self.selected(), {})

    # --- 14. a saved copy that the owner changed ---

    def test_a_saved_picture_of_an_old_day_that_the_owner_drew_on(self):
        """It is the owner's file now. The page of the old day does not offer the drawing again, the week is over. If it
        was saved once more in the week, its tick stands for that copy only."""
        self.draw("a.png", 1)
        self.draw("b.png", 2)
        self.save(0, "a.png", "b.png")
        copy = self.root / "selected_figures" / TODAY / "a.png"
        copy.write_bytes(b"with an arrow")
        self.assertEqual(self.page(), [("a.png", 1, ""), ("b.png", 2, "Saved")])
        with self.at(noon(-20)):
            self.assertEqual(self.page(), [("b.png", 2, "Saved")])
        self.save(0, "a.png", "b.png")
        self.assertEqual(sorted(self.selected()), ["a-2.png", "a.png", "b.png"])
        with self.at(noon(-20)):
            self.assertEqual(self.page(), [("a.png", 1, "Saved"), ("b.png", 2, "Saved")])
            self.assertEqual(self.save(0), "None saved")
        self.assertEqual(self.selected(), {"a.png": b"with an arrow"})

    def test_a_drawing_whose_saved_copy_was_changed_is_shown_once(self):
        """The same picture lies at two places. The owner saves it, draws on the copy, and saves it again."""
        self.draw("a.png", 1)
        self.save(0, "a.png")
        self.move("a.png", "old/a.png")
        self.draw("old/b.png", 1)
        (self.root / "selected_figures" / TODAY / "a.png").write_bytes(b"with an arrow")
        self.assertEqual(self.page(), [("old/a.png", 1, "")])
        self.assertEqual(self.save(0, "old/a.png"), "1 saved")
        self.assertEqual(self.page(), [("old/a.png", 1, "Saved")])
        self.assertEqual(self.selected(), {"a.png": b"with an arrow", "a-2.png": png(shade=1)})

    # --- 18. rules that no test held ---

    def test_legal_and_a3_pages_are_documents(self):
        for name, sheet in dict(legal=(612, 1008), legal_wide=(1008, 612), a3=(841.89, 1190.55), a3_wide=(1190.55, 841.89)).items():
            self.draw(f"out/{name}.pdf", data=pdf(*sheet))
        self.draw("out/plot.pdf", data=pdf(612, 1000))
        self.assertEqual(self.paths(), ["out/plot.pdf"])

    def test_a_document_is_read_once(self):
        """A paper of many pages is not read at each check."""
        self.draw("out/paper.pdf", data=pdf(pages=9))
        self.check()
        with patch.object(figure_days, "drawing", side_effect=AssertionError("read again")):
            for _ in range(3):
                self.check()
                self.assertEqual(self.known(), ["out/paper.pdf"])

    @unittest.skipUnless(hasattr(os, "chflags"), "a flag stands in for iCloud")
    def test_a_check_brings_back_300_mb_at_most(self):
        """The small ones first, and none that would be too much."""
        for size, name in ((100, "a.png"), (300, "c.png"), (200, "b.png")):
            os.chflags(self.draw(name, data=bytes(size)), stat.UF_HIDDEN)
        asked = []
        with patch.object(figures, "DATALESS", stat.UF_HIDDEN), patch.object(figure_days, "COPY_PROJECT", 599):
            figure_days.collect(self.root, self.store, NOW, asked.extend)
        self.assertEqual([Path(file).name for command in asked for file in command[1:]], ["a.png", "b.png"])

    # --- 6, 7 and 15. very many files, and a folder that was skipped ---

    def test_what_git_holds_in_prior_gets_its_own_day_after_the_update(self):
        """The installed version skipped these folders. After the update the owner finds a plot of two days ago on that
        day, and not among the new ones of today, although the file came today."""
        path = ".research/previews/topic/prior/grid.png"
        self.draw(path, 1)
        self.commit(ago=2)
        with patch.object(figures, "WORKING", figures.WORKING | {"prior"}), patch.object(figure_days, "RULE", "2"):
            self.assertEqual(self.look(), {})
        self.assertEqual((self.page(2), self.page()), ([(path, 1, "")], []))

    def test_a_very_large_folder_still_shows_the_new_figures(self):
        """The walk alone takes longer than the time for reading. The newest come first, the rest at the next check."""
        clock, walk, look_at = [0], figures.files, figure_days.plain

        def files(*args):
            clock[0] += 60
            yield from walk(*args)

        def plain(path):
            clock[0] += .3
            return look_at(path)
        for number in range(5):
            os.utime(self.draw(f"plot{number}.png", number), (NOW - 100 + number,) * 2)
        with patch.object(figures, "files", files), patch.object(figure_days, "plain", plain), \
                patch.object(figure_days.time, "monotonic", lambda: clock[0]):
            figure_days.collect(self.root, self.store, NOW)
            self.assertEqual(self.known(), ["plot2.png", "plot3.png", "plot4.png"])
            figure_days.collect(self.root, self.store, NOW)
        self.assertEqual(self.known(), [f"plot{number}.png" for number in range(5)])

    def known(self):
        with closing(sqlite3.connect(self.store / "figures.sqlite")) as db:
            return [path for path, in db.execute("SELECT path FROM files ORDER BY path")]

    @unittest.skipUnless(hasattr(os, "chflags"), "a flag stands in for iCloud")
    def test_a_check_asks_for_some_of_very_many_files_in_icloud(self):
        """With 45 000 names no program starts, and the clean-up of the check was skipped."""
        for number in range(5):
            os.chflags(self.draw(f"plot{number}.png", number), stat.UF_HIDDEN)
        asked = []

        def fetch(commands):
            asked.append([file for command in commands for file in command[1:]])
            for file in asked[-1]:
                os.chflags(file, 0)
        with patch.object(figures, "DATALESS", stat.UF_HIDDEN), patch.object(figure_days, "FETCH_FILES", 3):
            for _ in range(3):
                figure_days.collect(self.root, self.store, NOW, fetch)
        self.assertEqual([len(files) for files in asked], [3, 2])
        self.assertEqual(self.paths(), [f"plot{number}.png" for number in range(5)])


class Pictures(Base):
    @unittest.skipUnless(sys.platform == "darwin", "sips")
    def test_small_pictures_on_macos(self):
        self.draw("wide.png", data=png(900, 600))
        self.draw("broken.png", data=b"not a picture")
        first = {item["name"]: item["picture"] for item in figure_days.of_day(self.root, self.store, TODAY)}
        self.assertEqual(first, {"wide.png": None, "broken.png": None})
        figure_days.wait_pictures()
        found = {item["name"]: item["picture"] for item in figure_days.of_day(self.root, self.store, TODAY)}
        self.assertEqual(figure_days.size_of(found["wide.png"]), (320, 213))
        self.assertIsNone(found["broken.png"])

    @unittest.skipUnless(sys.platform == "darwin", "sips")
    def test_the_newest_figure_has_its_picture_at_once(self):
        target = self.draw("new.png", 9)
        made = figure_days.newest_picture(self.root, self.store, target, NOW)
        self.assertTrue(Path(made).is_file() and self.store in Path(made).parents)
        with patch.object(figure_days, "shrink", side_effect=AssertionError("made twice")):
            self.assertEqual(figure_days.newest_picture(self.root, self.store, target, NOW), made)
        self.assertIsNone(figure_days.newest_picture(self.root, self.store, self.draw("bad.png", data=b"no"), NOW))
        self.assertIsNone(figure_days.newest_picture(self.root, self.store, self.root / "missing.png", NOW))

    def test_elsewhere_only_small_png_and_gif(self):
        self.draw("small.png", 1)
        self.draw("big.png", data=png(3000, 2000))
        with patch.object(figure_days.sys, "platform", "linux"):
            found = {item["name"]: item["picture"] for item in figure_days.of_day(self.root, self.store, TODAY)}
            newest = figure_days.newest_picture(self.root, self.store, self.root / "small.png", NOW)
        self.assertEqual(found, {"small.png": str(self.root / "small.png"), "big.png": None})
        self.assertEqual(newest, str(self.root / "small.png"))      # the one of the Live Monitor


if __name__ == "__main__":
    unittest.main()
