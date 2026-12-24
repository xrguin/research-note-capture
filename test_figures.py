"""The newest figure of a day in fictional folders and repositories. No network."""
from datetime import datetime, timedelta
import os
import stat
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import desktop_support as desktop
import figures

NOW = time.time()
TODAY = figures.day_of(NOW)
EARLIER = (datetime.fromtimestamp(NOW, figures.ZONE) - timedelta(days=3)).isoformat()


class Figures(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pm-figures-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / "study"
        self.root.mkdir()

    def put(self, name, text="data", root=None, age=0):
        path = (root or self.root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        os.utime(path, (NOW - age, NOW - age))
        return path

    def git(self, *args, root=None, date=None):
        command, env = desktop.git_command()
        env = dict(env, GIT_ALLOW_PROTOCOL="file")
        if date:
            env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        subprocess.run([*command, "-c", "user.name=Fiction", "-c", "user.email=f@invalid", "-c",
                        "init.templateDir=", "-c", "protocol.file.allow=always", *args], cwd=root or self.root,
                       env=env, check=True, capture_output=True)

    def commit(self, date=None, root=None):
        self.git("add", "-A", root=root)
        self.git("commit", "-qm", "work", date=date, root=root)

    def newest(self, root=None):
        found = figures.newest(root or self.root, TODAY)
        return found and Path(found["path"]).relative_to((root or self.root).resolve()).as_posix()

    def test_a_onedrive_file_that_is_here_is_an_ordinary_file(self):
        def info(attributes, tag, mode=stat.S_IFREG):
            return SimpleNamespace(st_mode=mode, st_file_attributes=attributes, st_reparse_tag=tag)
        cloud = 0x9000001A
        self.assertTrue(figures.present(info(0x420, cloud)))        # a reparse point whose data is here
        for attributes, tag in ((0x420 | 0x400000, cloud), (0x420 | 0x40000, cloud), (0x1420, cloud),
                                (0x400, 0xA000000C), (0x400, 0xA0000003)):
            self.assertFalse(figures.present(info(attributes, tag)), (attributes, tag))
        self.assertTrue(figures.present(info(0x400410, cloud, stat.S_IFDIR)))
        self.assertFalse(figures.present(info(0x410, 0xA0000003, stat.S_IFDIR)))

    def test_which_files_are_figures(self):
        self.assertIsNone(self.newest())
        for name in ("paper.pdf", "notes.txt", ".hidden/a.png", ".research/a.png", ".research/previews/x/render/a.png",
                     "previews/tmp/a.png",
                     "selected_figures/a.png", "node_modules/a.png", "venv/a.png", "env3/a.png", ".dot.png",
                     ".research/health/figs/a.png"):
            self.put(name)
        self.put("env3/pyvenv.cfg")
        outside = self.put("real.png", root=self.base)
        os.symlink(outside, self.root / "link.png")
        os.symlink(self.base, self.root / "linked")
        self.assertIsNone(self.newest())
        for age, name in enumerate(("a.mp4", "a.gif", "a.svg", "a.jpeg", "a.JPG", "out/a.png",
                                    "figures/deep/paper.pdf", ".research/previews/x/a.png", "render/a.png",
                                    ".research/runs/r1/loss.png")):
            with self.subTest(name=name):
                self.put(name, age=100 - age)
                self.assertEqual(self.newest(), name)
        self.assertEqual(figures.newest(self.root, TODAY)["name"], "loss.png")

    def test_only_this_day_and_never_a_file_that_is_only_in_the_cloud(self):
        self.put("old.png", age=3 * 86400)
        self.assertIsNone(self.newest())
        self.put("new.png")
        self.assertEqual(self.newest(), "new.png")
        real = figures.present
        with patch.object(figures, "present", lambda info: info.st_size != 4 and real(info)):
            self.assertIsNone(self.newest())
        self.assertFalse(real(SimpleNamespace(st_mode=0o100600, st_flags=figures.DATALESS)))
        self.assertTrue(real(SimpleNamespace(st_mode=0o100600, st_flags=0)))

    def test_git_knows_old_figures_after_a_clone_a_pull_a_switch_and_a_rewrite(self):
        self.git("init", "-q", "-b", "main")
        self.put("plot.png", "first")
        self.put("figures/sub dir/münze [1].pdf", "pdf")
        self.commit(EARLIER)
        clone = self.base / "clone"
        self.git("clone", "-q", str(self.root), str(clone), root=self.base)
        self.assertIsNone(self.newest(clone))                   # a clone gives every file a new time
        self.put("pulled.png", "drawn elsewhere")
        self.commit(EARLIER)
        self.git("pull", "-q", "--ff-only", root=clone)
        self.assertIsNone(self.newest(clone))
        self.git("switch", "-qc", "other", date=EARLIER)
        self.put("plot.png", "branch version")
        self.commit(EARLIER)
        self.git("switch", "-q", "main")
        self.assertIsNone(self.newest())
        self.git("switch", "-q", "other")
        self.assertIsNone(self.newest())
        self.put("plot.png", "branch version")                  # a script writes the same bytes again
        self.assertIsNone(self.newest())
        self.put("plot.png", "redrawn")
        self.assertEqual(self.newest(), "plot.png")             # changed
        self.commit()
        self.assertEqual(self.newest(), "plot.png")             # committed today
        self.put("untracked.png", "new", age=-1)
        self.assertEqual(self.newest(), "untracked.png")
        self.put(".gitignore", "out/\n")
        self.put("out/ignored.png", "new", age=-2)
        self.assertEqual(self.newest(), "out/ignored.png")

    def test_a_rebased_old_figure_stays_old_and_an_empty_repository_works(self):
        self.git("init", "-q", "-b", "main")
        self.put("plot.png")
        self.assertEqual(self.newest(), "plot.png")             # no commit yet
        self.commit(EARLIER)
        self.git("commit", "-q", "--amend", "--no-edit")        # a new commit time, the old author time
        self.assertIsNone(self.newest())

    def test_without_an_answer_from_git_no_figure_is_shown(self):
        self.git("init", "-q")
        self.put("plot.png")
        with patch.object(figures, "git", side_effect=ValueError):
            self.assertIsNone(self.newest())


if __name__ == "__main__":
    unittest.main()
