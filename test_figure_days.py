"""Figures by day on fictional repositories: the cases that move a file time without drawing anything."""
from contextlib import closing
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

    def selected(self, ago=0):
        folder = self.root / "selected_figures" / day(ago)
        return {path.name: path.read_bytes() for path in folder.iterdir()} if folder.is_dir() else None

    def save(self, ago, *paths):
        keep, drop = self.ticks(ago, *paths)
        return figure_days.save(self.root, self.store, day(ago), keep, drop)

    def ticks(self, ago, *paths):
        """What the page sends: the ids it listed, ticked and unticked."""
        items = figure_days.of_day(self.root, self.store, day(ago))
        return ([item["id"] for item in items if item["path"] in paths],
                [item["id"] for item in items if item["path"] not in paths])


class Days(Base):
    def setUp(self):
        super().setUp()
        self.draw("a.png", 1, ago=9)
        self.draw("b.png", 2, ago=9)
        self.commit(ago=9)

    def test_fresh_clone_keeps_the_days_of_git(self):
        self.clone()
        self.assertEqual(self.paths(), [])
        self.assertEqual(self.paths(9), ["a.png", "b.png"])
        self.assertEqual(self.one(9)["origin"], "git")

    def test_a_commit_made_here_is_from_here_also_unseen(self):
        self.assertEqual(self.one(9)["origin"], "here")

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
        for path in ("out/i.png", ".research/runs/r/x.png", ".research/previews/page.png", "previews/p.png",
                     ".hidden/h.png", "paper/main.pdf", "figures/f.pdf"):
            self.draw(path, len(path), data=path.encode() if path.endswith(".pdf") else None)
        self.assertEqual(self.paths(), [".research/runs/r/x.png", "figures/f.pdf", "out/i.png"])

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
        shutil.rmtree(self.store)
        figure_days.collect(self.root, self.store, NOW)
        self.draw("big.png", 33)
        with patch.object(figure_days, "COPY_FILE", 10):
            figure_days.collect(self.root, self.store, NOW)
        self.assertEqual(list((self.store / "copies").iterdir()), [])

    def test_svg_of_a_windows_checkout(self):
        self.draw("s.svg", data=b"<svg>\n</svg>\n", ago=9)
        self.commit(ago=9)
        self.draw("s.svg", data=b"<svg>\r\n</svg>\r\n")
        self.assertEqual(self.paths(), [])
        self.assertIn("s.svg", self.paths(9))
        self.save(9, "s.svg")
        self.assertEqual(self.selected(9), {"s.svg": b"<svg>\r\n</svg>\r\n"})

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
        self.assertEqual(found.get("cloud.png", ""), "")    # waiting in iCloud is not deleted


class Failures(Base):
    def setUp(self):
        super().setUp()
        self.draw("a.png", 1, ago=9)
        self.commit(ago=9)

    def test_damaged_list_locked_repository_missing_git_full_disk(self):
        figure_days.collect(self.root, self.store, NOW)
        (self.store / "figures.sqlite").write_bytes(b"not a database" * 100)
        self.assertEqual(self.paths(9), ["a.png"])
        (self.root / ".git" / "index.lock").write_bytes(b"")
        self.assertEqual(self.paths(9), ["a.png"])
        self.draw("d.png", 2)
        with patch.object(figure_days.shutil, "copyfile", side_effect=OSError(28, "full")), \
                patch.object(figure_days.sys, "platform", "linux"):
            self.assertEqual(figure_days.collect(self.root, self.store, NOW), 1)
        with patch.object(figure_days, "database", side_effect=sqlite3.OperationalError("locked")):
            self.assertEqual(figure_days.collect(self.root, self.store, NOW), 0)
        shutil.rmtree(self.store)
        with patch.object(desktop, "git_command", side_effect=ValueError("Install Git")):
            self.assertEqual(figure_days.collect(self.root, self.store, NOW), 0)
            self.assertEqual(self.look(), {})   # an old figure must not pass as new

    def test_a_folder_without_git_uses_the_file_times(self):
        shutil.rmtree(self.root / ".git")
        self.assertEqual(self.paths(9), ["a.png"])

    def test_git_only_answers(self):
        index = (self.root / ".git" / "index").stat().st_mtime_ns
        head = self.git(self.root, "for-each-ref")
        self.draw("a.png", 1)
        self.look()
        self.save(9, "a.png")
        self.assertEqual((self.root / ".git" / "index").stat().st_mtime_ns, index)
        self.assertEqual(self.git(self.root, "for-each-ref"), head)


class Saving(Base):
    def setUp(self):
        super().setUp()
        self.draw("a.png", 1)
        self.draw("b.png", 2)
        self.look()

    def test_save_change_and_save_again(self):
        self.assertEqual(self.save(0, "a.png", "b.png"), "2 saved")
        self.assertTrue(self.one()["saved"])
        self.assertEqual(self.save(0, "a.png"), "1 saved")
        self.assertEqual(sorted(self.selected()), ["a.png"])
        self.draw("a.png", 40)
        self.assertFalse(self.one()["saved"])
        self.save(0, "a.png")
        self.assertEqual(self.selected(), {"a.png": png(shade=40)})
        self.assertEqual(self.save(0), "None saved")
        self.assertFalse((self.root / "selected_figures").exists())
        self.assertEqual((self.root / "a.png").read_bytes(), png(shade=40))

    def test_what_was_left_out_stays_left_out(self):
        """Also when it is drawn again. A figure that came after the Save is not left out."""
        def left_out():
            return {item["path"]: item["left_out"] for item in figure_days.of_day(self.root, self.store, TODAY)}
        self.assertEqual(left_out(), {"a.png": False, "b.png": False})
        self.save(0, "a.png")
        self.draw("b.png", 41)
        self.draw("c.png", 3)
        self.assertEqual(left_out(), {"a.png": False, "b.png": True, "c.png": False})
        self.save(0)
        self.assertEqual(left_out(), {"a.png": True, "b.png": True, "c.png": True})
        self.save(0, "a.png", "b.png", "c.png")
        self.assertEqual(set(left_out().values()), {False})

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
        self.save(0, "a.png")
        self.draw("a.png", 41)
        self.one()
        figure_days.wait_pictures()
        with patch.object(figure_days.os, "replace", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.save(0, "a.png")
        self.assertEqual(self.selected()["a.png"], png(shade=1))
        self.save(0, "a.png")
        self.assertEqual(self.selected(), {"a.png": png(shade=41)})
        self.save(0)
        self.assertIsNone(self.selected())

    def test_a_lost_list_makes_no_duplicate(self):
        self.save(0, "a.png")
        shutil.rmtree(self.store)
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
        with sqlite3.connect(self.store / "figures.sqlite") as db:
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
            self.assertEqual(figure_days.save(self.root, self.store, TODAY, keep, drop), "None saved, 1 failed")
        self.assertEqual(self.kept(), {"a.png": png(shade=1)})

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
            body.write_text(f"tree {tree}\nparent {head}\nauthor a <a@b> {when}\ncommitter a <a@b> {when}\n\nx\n")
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

    def test_a_figure_drawn_after_the_page_was_read_is_not_left_out(self):
        self.draw("a.png", 1)
        keep, drop = self.ticks(0)
        self.draw("c.png", 3)
        figure_days.save(self.root, self.store, TODAY, keep, drop)
        self.assertEqual((self.one()["left_out"], self.one(path="c.png")["left_out"]), (True, False))

    def test_a_popped_stash_keeps_its_day(self):
        self.draw("a.png", 1, ago=9)
        self.commit(ago=9)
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
        self.draw("a.png", 1, ago=9)
        self.commit(ago=9)
        self.look()
        (self.root / "a.png").rename(self.root / "b.png")
        self.draw("a.png", 2)
        self.assertEqual(self.paths(9), ["b.png"])
        for old, new in (("b.png", "B.png"), ("B.png", unicodedata.normalize("NFC", "\u00e9.png"))):
            (self.root / old).rename(self.root / new)
            self.assertEqual(self.paths(9), [new])
        (self.root / new).rename(self.root / unicodedata.normalize("NFD", new))
        self.assertEqual(len(self.paths(9)), 1)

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
            os.utime(self.draw("a.png", shade), (noon(9) + hour,) * 2)
            self.look(noon(9) + hour)
        figure_days.collect(self.root, self.store, NOW)
        self.assertEqual(self.rows_of_seen(), 1)
        self.draw("a.png", 1)
        self.assertEqual(self.paths(), [])
        self.assertEqual(self.paths(9), ["a.png"])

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
            self.assertEqual(self.save(0, "a.png"), "1 saved")
            self.assertEqual((folder / "a-2.png").read_bytes(), new)
            self.assertTrue(self.one()["saved"])            # the copy that can be read counts

    def test_renamed_only_in_case_and_drawn_again(self):
        self.draw("loss.png", 1)
        self.save(0, "loss.png")
        (self.root / "loss.png").rename(self.root / "Loss.png")
        self.draw("Loss.png", 2)
        self.assertEqual(self.save(0, "Loss.png"), "1 saved")
        self.assertEqual(list(self.selected().values()), [png(shade=2)])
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

    def test_an_older_day_renamed_in_case_stays_unticked(self):
        self.look()
        self.draw("loss.png", 1, ago=2)
        self.look()
        (self.root / "loss.png").rename(self.root / "Loss.png")
        self.draw("Loss.png", 2)
        self.save(2)
        self.assertTrue(self.one(2, "Loss.png")["left_out"])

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
        self.assertEqual(found, {"small.png": str(self.root / "small.png"), "big.png": None})


if __name__ == "__main__":
    unittest.main()
