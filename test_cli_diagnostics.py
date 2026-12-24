"""Safe CLI phase diagnostics without installation, local records, or network."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gui_actions as gui


class CliDiagnostics(unittest.TestCase):
    ROOT = Path("fictional-private-project-项目")
    SECRET = "fictional-private-path-or-payload"

    def failure(self, args, stderr="", returncode=1):
        with patch.object(gui.subprocess, "run", return_value=subprocess.CompletedProcess(
                [], returncode, stdout=self.SECRET, stderr=stderr)):
            with self.assertRaises(gui.GuiError) as failure:
                gui.cli(self.ROOT, *args)
        message = str(failure.exception)
        self.assertNotIn(self.SECRET, message)
        self.assertNotIn(str(self.ROOT), message)
        return message

    def test_every_gui_phase_reports_a_distinct_stable_code(self):
        phases = {
            ("--project", "Fictional"): "PM-ADD-PREVIEW",
            ("--install", "--project", "Fictional"): "PM-ADD-INSTALL",
            ("--hooks", "preview", "--hook-client", "codex"): "PM-HOOK-PREVIEW",
            ("--hooks", "enable", "--hook-client", "codex"): "PM-HOOK-ENABLE",
            ("--hooks", "disable"): "PM-HOOK-DISABLE",
            ("--preview-update", "--claude"): "PM-HELPER-PREVIEW",
            ("--update", "--claude"): "PM-HELPER-UPDATE",
            ("--register-sender", "Fictional"): "PM-LOCAL-HELPER",
        }
        for args, code in phases.items():
            with self.subTest(code=code):
                message = self.failure(args, self.SECRET)
                self.assertTrue(message.startswith(code + ": "))

    def test_exact_known_error_only_changes_the_fixed_guidance(self):
        args = ("--install", "--project", "Fictional")
        line = "Stopped. Windows private folder permissions could not be verified."
        for suffix in ("", "\n", "\r\n"):
            with self.subTest(suffix=suffix):
                message = self.failure(args, line + suffix)
                self.assertIn("normal Windows login", message)
                self.assertNotIn(line, message)
        default = self.failure(args, self.SECRET)
        for altered in (" " + line, line + " ", line + "\n\n", line + "\u2028",
                        line + self.SECRET, line + "\n" + self.SECRET,
                        self.SECRET + "\n" + line):
            with self.subTest(altered=altered):
                self.assertEqual(self.failure(args, altered), default)

    def test_known_hook_version_error_keeps_the_hook_phase(self):
        message = self.failure(("--hooks", "preview"),
                               "Review --preview-update and update the installed pause guard first.\n")
        self.assertTrue(message.startswith("PM-HOOK-PREVIEW: "))
        self.assertIn("Update the helper", message)

    def test_transport_errors_remain_private_and_stage_specific(self):
        args = ("--hooks", "enable")
        errors = [subprocess.TimeoutExpired([self.SECRET], 120, output=self.SECRET, stderr=self.SECRET),
                  OSError(self.SECRET), UnicodeDecodeError("utf-8", b"\xff", 0, 1, self.SECRET)]
        for error in errors:
            with self.subTest(error=type(error).__name__):
                with patch.object(gui.subprocess, "run", side_effect=error):
                    with self.assertRaises(gui.GuiError) as failure:
                        gui.cli(self.ROOT, *args)
                message = str(failure.exception)
                self.assertTrue(message.startswith("PM-HOOK-ENABLE: "))
                self.assertNotIn(self.SECRET, message)
                self.assertIsNone(failure.exception.__cause__)

    def test_no_command_attaches_a_figure(self):
        with tempfile.TemporaryDirectory(prefix="pm-cli-figure-") as temp:
            for choice in ("latest", "claude", "1"):
                done = subprocess.run([sys.executable, "-I", "-B", str(gui.INSTALLER), "--attach-to-chat", choice],
                                      cwd=temp, capture_output=True, encoding="utf-8", timeout=60)
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertIn("invalid choice", done.stderr)

    def test_trusted_helper_uses_utf8_and_keeps_success_output(self):
        args = ("--project", "Fictional")
        with patch.object(gui.subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 0, stdout="项目", stderr="")) as run:
            self.assertEqual(gui.cli(self.ROOT, *args), "项目")
        run.assert_called_once_with([sys.executable, "-I", "-B", "-X", "utf8", str(gui.INSTALLER), *args],
                                    cwd=self.ROOT, capture_output=True, encoding="utf-8", timeout=120)
        with tempfile.TemporaryDirectory(prefix="pm-cli-utf8-") as temp:
            parent = Path(temp)
            folder = parent / "项目-é"
            folder.mkdir()
            script = parent / "fictional_helper.py"
            script.write_text("import sys\nfrom pathlib import Path\n"
                              "print(Path.cwd().name)\nprint(sys.flags.utf8_mode)\n", encoding="utf-8")
            with patch.object(gui, "INSTALLER", script):
                self.assertEqual(gui.cli(folder, *args).splitlines(), [folder.name, "1"])


if __name__ == "__main__":
    unittest.main()
