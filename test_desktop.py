"""Offline adapter checks. No scheduling, website access, real clients or secrets."""
import os
from contextlib import ExitStack
from pathlib import Path
import plistlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import desktop_jobs as jobs
import desktop_support as support
import relay_sender as relay
import onboard


class Desktop(unittest.TestCase):
    def test_isolated_trial(self):
        with patch("builtins.print"):
            onboard.trial()

    def test_windows_paths(self):
        self.assertEqual(support.hook_command([r"C:\Program Files\Python\python.exe", "-I",
                                                r"D:\Work\test.py"], True),
                         '"C:/Program Files/Python/python.exe" -I D:/Work/test.py')
        for path in ("%PATH%", "test&bad", "bad|path", "bad\npath", "bang!"):
            with self.assertRaises(ValueError):
                support.hook_command([path], True)

    def test_os_vault_checks_on_save_and_lookup(self):
        secret = "f" * 64
        key = relay.digest(secret)
        for platform in ("darwin", "win32"):
            with patch.object(sys, "platform", platform), patch.object(support, "vault") as backend:
                store = backend.return_value
                store.get_password.return_value = secret
                args = ("https://monitor.invalid", "fictional", key)
                self.assertEqual(relay.keyring(*args, save=secret), secret)
                store.set_password.assert_called_once()
                with self.assertRaises(relay.DeliveryError):
                    relay.keyring(*args, save="1" * 64)
                store.set_password.assert_called_once()
                store.get_password.return_value = None
                with self.assertRaises(relay.DeliveryError):
                    relay.keyring(*args)
                backend.side_effect = ImportError()
                with self.assertRaises(relay.DeliveryError):
                    relay.keyring(*args)

    def test_mac_tls_fallback_only_for_empty_default_store(self):
        paths = relay.ssl.DefaultVerifyPaths(None, None, "SSL_CERT_FILE", "/missing.pem",
                                            "SSL_CERT_DIR", "/missing-directory")
        for platform, count, capath, overrides, fallback in [
                ("darwin", 0, None, {}, True),
                ("darwin", 1, None, {}, False),
                ("darwin", 0, "/roots", {}, False),
                ("darwin", 0, None, {"SSL_CERT_FILE": "/custom.pem"}, False),
                ("darwin", 0, None, {"SSL_CERT_DIR": "/custom"}, False),
                ("linux", 0, None, {}, False)]:
            with self.subTest(platform=platform, count=count, capath=capath, overrides=overrides), \
                    patch.object(sys, "platform", platform), \
                    patch.dict(os.environ, overrides, clear=True), \
                    patch.object(relay.ssl, "get_default_verify_paths", return_value=paths._replace(capath=capath)), \
                    patch.object(relay.ssl, "SSLContext") as context, \
                    patch.object(relay.http.client, "HTTPSConnection") as connection:
                context.return_value.cert_store_stats.return_value = {"x509_ca": count}
                response = connection.return_value.getresponse.return_value
                response.status = 200
                response.read.return_value = b'{"sender":"fictional"}'
                self.assertEqual(relay.request("https://relay.invalid", "check", "f" * 64, {}),
                                 {"sender": "fictional"})
                if fallback:
                    context.return_value.load_verify_locations.assert_called_once_with(cafile="/etc/ssl/cert.pem")
                else:
                    context.return_value.load_verify_locations.assert_not_called()

    def test_second_folder_does_not_replace_first_sender(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        first = ("https://monitor.invalid", "sender", "Study1", "work1")
        second = (*first[:2], "Study2", "work2")
        with patch.object(relay, "scoped_project", side_effect=lambda db, scope: scope), \
                patch.object(relay, "joined", return_value=True), \
                patch.object(relay, "timer_projects", return_value=[first, second]), \
                patch.object(jobs, "mac_job", side_effect=[False, True]) as schedule:
            for scope in [first, second]:
                jobs.ensure(db, scope, HERE / "project_timer.py", "darwin")
            self.assertEqual(schedule.call_args_list[0], schedule.call_args_list[1])
            self.assertEqual(schedule.call_args.args[0][-4:], list(first))
            with self.assertRaises(relay.DeliveryError):
                jobs.ensure(db, (*first[:2], "Study3", "unknown"), HERE / "project_timer.py", "darwin")

    def test_no_confirmation_in_noninteractive_mode(self):
        with patch.object(sys.stdin, "isatty", return_value=False), patch("builtins.print"):
            with self.assertRaises(ValueError):
                onboard.confirm("RECORD", "test")


@unittest.skipUnless(sys.platform == "darwin", "macOS filesystem test")
class MacLaunchAgent(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        tmp = stack.enter_context(tempfile.TemporaryDirectory(prefix="Fictional App "))
        self.home = Path(tmp).resolve()
        self.path = self.home / "Library/LaunchAgents" / (jobs.MAC_LABEL + ".plist")
        self.domain = f"gui/{os.getuid()}"
        self.destination = f"{self.domain}/{jobs.MAC_LABEL}"
        self.argv = ["/opt/Fictional App/python", "-I", "-B", "/tmp/Fictional App/timer.py",
                     "--tick", "https://monitor.invalid", "sender", "Study1", "work1"]
        self.data = plistlib.dumps(jobs.mac_definition(self.argv))
        stack.enter_context(patch.object(Path, "home", return_value=self.home))
        stack.enter_context(patch("pwd.getpwuid", return_value=Mock(pw_dir=str(self.home))))
        self.control = stack.enter_context(patch.object(jobs, "launchctl"))

    def result(self, code=0, stdout="", stderr=""):
        return subprocess.CompletedProcess(["launchctl"], code, stdout=stdout, stderr=stderr)

    def missing(self):
        return self.result(113, stderr=f'Bad request.\nCould not find service "{jobs.MAC_LABEL}" '
                                       f'in domain for user gui: {os.getuid()}\n')

    def loaded(self, *, path=None, program=None, argv=None, transform=None):
        # The standard service-level launchctl print format has tab-indented sections
        # with raw, unquoted argument lines, including paths with spaces.
        path = str(self.path) if path is None else path
        program = self.argv[0] if program is None else program
        argv = self.argv if argv is None else argv
        lines = [f"{self.destination} = {{",
                 "\tactive count = 0", f"\tpath = {path}", "\ttype = LaunchAgent",
                 "\tstate = not running", "", f"\tprogram = {program}", "\targuments = {",
                 *[f"\t\t{item}" for item in argv], "\t}", "",
                 "\tdefault environment = {", "\t\tPATH => /usr/bin:/bin", "\t}", "",
                 f"\tdomain = {self.domain} [100001]", "\trun interval = 300 seconds", "\tproperties = inferred program", "}"]
        status = "\n".join(lines) + "\n"
        return self.result(stdout=transform(status) if transform else status)

    def write_plist(self, data=None):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path.touch(mode=0o600)
        self.path.write_bytes(self.data if data is None else data)

    def assert_no_bootstrap(self):
        self.assertFalse(any(call.args[0] == "bootstrap" for call in self.control.call_args_list))

    def test_create_reuse_and_refuse_custom_plist(self):
        self.control.side_effect = [self.missing(), self.result(), self.loaded(), self.loaded()]
        self.assertFalse(jobs.mac_job(self.argv))
        job = plistlib.loads(self.path.read_bytes())
        self.assertEqual(job["ProgramArguments"], self.argv)
        self.assertEqual(job["StartInterval"], 300)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertTrue(jobs.mac_job(self.argv))
        self.assertEqual(sum(c.args[0] == "bootstrap" for c in self.control.call_args_list), 1)
        self.path.write_bytes(b"custom")
        with self.assertRaises(relay.DeliveryError):
            jobs.mac_job(self.argv)
        self.assertEqual(self.path.read_bytes(), b"custom")

    def test_stale_loaded_service_and_malformed_status_refused(self):
        self.write_plist()
        cases = {
            "daily": self.loaded(transform=lambda t: t.replace("300 seconds", "86400 seconds")),
            "no interval": self.loaded(transform=lambda t: t.replace("\trun interval = 300 seconds\n", "")),
            "duplicate interval": self.loaded(transform=lambda t: t.replace("300 seconds", "300 seconds\n\trun interval = 300 seconds")),
            "old path": self.loaded(path=str(self.path) + ".old"),
            "old program": self.loaded(program="/old/python"),
            "old executable argument": self.loaded(argv=["/old/python", *self.argv[1:]]),
            "old anchor": self.loaded(argv=[*self.argv[:-1], "work2"]),
            "reordered arguments": self.loaded(argv=[*self.argv[:1], "-B", "-I", *self.argv[3:]]),
            "extra argument": self.loaded(argv=[*self.argv, "--other"]),
            "duplicate path": self.loaded(transform=lambda t: t.replace("\ttype", f"\tpath = {self.path}\n\ttype")),
            "duplicate program": self.loaded(transform=lambda t: t.replace("\targuments", f"\tprogram = {self.argv[0]}\n\targuments")),
            "duplicate arguments": self.loaded(transform=lambda t: t.replace("\tproperties", "\targuments = {\n\t\textra\n\t}\n\tproperties")),
            "nested path only": self.loaded(transform=lambda t: t.replace(f"\tpath = {self.path}\n", f"\tother = {{\n\t\tpath = {self.path}\n\t}}\n")),
            "malformed path": self.loaded(transform=lambda t: t.replace("\tpath =", "\tpath = invalid")),
            "malformed block": self.loaded(transform=lambda t: t.replace("\t}\n", "", 1)),
            "wrong service": self.loaded(transform=lambda t: t.replace(self.destination, self.destination + ".old", 1)),
            "unloaded": self.missing(),
            "permission failure": self.result(1, stderr="Operation not permitted"),
        }
        for description, status in cases.items():
            with self.subTest(description=description):
                self.control.reset_mock()
                self.control.return_value = status
                with self.assertRaises(relay.DeliveryError):
                    jobs.mac_job(self.argv)
                self.assert_no_bootstrap()
                self.assertEqual(self.path.read_bytes(), self.data)

    def test_create_requires_explicit_service_absence(self):
        for status in (self.loaded(), self.result(1), self.result(113, stderr="Permission denied"),
                       self.result(113, stderr=self.missing().stderr.replace(jobs.MAC_LABEL, "other")),
                       self.result(113, stderr=self.missing().stderr.replace(f"gui: {os.getuid()}", "gui: other")),
                       self.result(113, stdout="unexpected", stderr=self.missing().stderr),
                       subprocess.TimeoutExpired("launchctl", 20)):
            with self.subTest(status=status):
                self.control.reset_mock()
                self.control.side_effect = [status]
                with self.assertRaises((relay.DeliveryError, subprocess.TimeoutExpired)):
                    jobs.mac_job(self.argv)
                self.assert_no_bootstrap()
                self.assertFalse(self.path.exists())

    def test_bootstrap_failure_rolls_back_only_when_service_confirmed_missing(self):
        for bootstrap_error in (subprocess.CalledProcessError(5, "launchctl", stderr="Input/output error"),
                                PermissionError("Permission denied")):
            with self.subTest(error=bootstrap_error):
                self.control.side_effect = [self.missing(), bootstrap_error, self.missing()]
                with self.assertRaises(type(bootstrap_error)):
                    jobs.mac_job(self.argv)
                self.assertFalse(self.path.exists())

    def test_ambiguous_bootstrap_preserves_plist(self):
        for status in (self.loaded(), self.loaded(program="/old/python"),
                       self.result(1, stderr="Permission denied"), subprocess.TimeoutExpired("launchctl", 20)):
            with self.subTest(status=status):
                if self.path.exists():
                    self.path.unlink()
                failure = subprocess.CalledProcessError(5, "launchctl")
                self.control.side_effect = [self.missing(), failure, status]
                with self.assertRaises(subprocess.CalledProcessError):
                    jobs.mac_job(self.argv)
                self.assertEqual(self.path.read_bytes(), self.data)

    def test_basic_preflight_only_reads_and_rejects_incompatible_jobs(self):
        basic = [*self.argv[:4], "--tick-basic", *self.argv[5:]]
        self.control.return_value = self.missing()
        jobs.check_mac_job(basic)
        self.assertFalse(self.path.parent.exists())
        self.control.assert_called_once_with("print", self.destination, check=False)
        self.path.parent.mkdir(parents=True)
        self.path.touch(mode=0o600)
        self.path.write_bytes(self.data)
        self.control.return_value = self.loaded()
        with self.assertRaises(relay.DeliveryError):
            jobs.check_mac_job(basic)
        self.assertEqual(self.path.read_bytes(), self.data)
        self.path.write_bytes(plistlib.dumps(jobs.mac_definition(basic)))
        self.control.return_value = self.loaded(argv=basic)
        jobs.check_mac_job(basic)
        self.control.return_value = self.missing()
        with self.assertRaises(relay.DeliveryError):
            jobs.check_mac_job(basic)
        self.assertEqual(self.path.read_bytes(), plistlib.dumps(jobs.mac_definition(basic)))

    def test_timed_out_or_interrupted_bootstrap_preserves_plist(self):
        for failure in (subprocess.TimeoutExpired("launchctl", 20),
                        subprocess.CalledProcessError(-9, "launchctl")):
            with self.subTest(failure=failure):
                if self.path.exists():
                    self.path.unlink()
                self.control.side_effect = [self.missing(), failure, self.missing()]
                with self.assertRaises(type(failure)):
                    jobs.mac_job(self.argv)
                self.assertEqual(self.path.read_bytes(), self.data)

    def test_rollback_preserves_a_changed_plist(self):
        def bootstrap_then_fail(*args, **kwargs):
            if args[0] == "bootstrap":
                self.path.write_bytes(b"user replacement")
                raise PermissionError("Permission denied")
            return self.missing()

        self.control.side_effect = bootstrap_then_fail
        with self.assertRaises(PermissionError):
            jobs.mac_job(self.argv)
        self.assertEqual(self.path.read_bytes(), b"user replacement")

    def test_rollback_preserves_an_identical_replacement_plist(self):
        def bootstrap_then_fail(*args, **kwargs):
            if args[0] == "bootstrap":
                replacement = self.path.with_suffix(".replacement")
                replacement.touch(mode=0o600)
                replacement.write_bytes(self.data)
                replacement.replace(self.path)
                raise PermissionError("Permission denied")
            return self.missing()

        self.control.side_effect = bootstrap_then_fail
        with self.assertRaises(PermissionError):
            jobs.mac_job(self.argv)
        self.assertEqual(self.path.read_bytes(), self.data)

    def test_successful_bootstrap_with_failed_verification_preserves_plist(self):
        self.control.side_effect = [self.missing(), self.result(), self.loaded(argv=[*self.argv[:-1], "other"])]
        with self.assertRaises(relay.DeliveryError):
            jobs.mac_job(self.argv)
        self.assertEqual(self.path.read_bytes(), self.data)


if __name__ == "__main__":
    unittest.main()
