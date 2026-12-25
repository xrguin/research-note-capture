"""Antigravity: its file of hooks, its events and the words in its transcript.

RECORDED is a chat with the app 2.43.0 on macOS, with other ids and paths. Everything else is made up.
"""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agy_hooks as agy
import conversation_hooks as hooks
import daily_line
import github_sender as sender
import gui_actions as gui
from install_capture import replace_checked
import relay_sender as relay
import test_dual_capture as base
from test_dual_capture import CHAT, asked, said, step

OTHER = "00000000-0000-4000-8000-000000000002"
OURS = "/usr/bin/python3 -I -B /Users/example/runtime/install_capture.py --receive-hook antigravity " + "a" * 64
LATER = OURS.replace("/usr/bin/python3", "'/opt/new python/bin/python3'")
# Files of others, as people and editors write them.
LAYOUTS = (b'{\n  "lint": {\n    "Stop": [{"type": "command", "command": "./lint.sh"}]\n  }\n}\n', b"{}", b" { }\n",
           b'{"lint":{"enabled":false},"b":{}}', b'{\n\t"lint": {}\n}', b'{\r\n  "lint": {}\r\n}\r\n',
           b'\xef\xbb\xbf{"lint": {}}', '{"摆": {"a": "\\u6446 \\/", "n": 1.50, "m": 1e3}}'.encode())
RECORDED = [json.loads(line) for line in r'''
{"step_index":0,"source":"USER_EXPLICIT","type":"USER_INPUT","status":"DONE","created_at":"2026-12-23T21:07:56Z","content":"<USER_REQUEST>\nRun python3 show.py\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nThe current local time is: 2026-12-23T16:07:56-05:00.\n</ADDITIONAL_METADATA>\n<USER_SETTINGS_CHANGE>\nThe user changed setting `Model Selection` from None to Gemini Neon (High). No need to comment on this change if the user doesn't ask about it. If reporting what model you are, please use a human readable name instead of the exact string.\n</USER_SETTINGS_CHANGE>"}
{"step_index":1,"source":"MODEL","type":"PLANNER_RESPONSE","status":"DONE","created_at":"2026-12-23T21:08:01Z","model":"gemini-4-neon-high","input_tokens":17095,"cache_read_tokens":0,"output_tokens":231,"thinking":"Target script execution poses a risk of modifying files contrary to directory constraints. Inspecting the source code directly without execution avoids unwanted modifications.\n\n","tool_calls":[{"name":"read_file","args":{"Path":"/Users/example/pendulum-demo/show.py"}}]}
{"step_index":2,"source":"MODEL","type":"GENERIC","status":"DONE","created_at":"2026-12-23T21:08:04Z","content":"Created At: 2026-12-23T16:08:04-05:00\nCompleted At: 2026-12-23T16:08:05-05:00\nShowing lines 1-9 of 9\n\"\"\"The agent runs this. It keeps the names of environment variables and the id of this test chat, no other value.\"\"\"\nimport json, os, time\nfrom pathlib import Path\nnames = sorted(n for n in os.environ if any(k in n.upper() for k in (\"ANTIGRAVITY\", \"GEMINI\", \"CONVERSATION\", \"SESSION\", \"AGY\", \"AGENT\", \"TRAJECTORY\")))\nids = {n: os.environ.get(n, \"\") for n in (\"ANTIGRAVITY_CONVERSATION_ID\", \"ANTIGRAVITY_ROOT_CONVERSATION_ID\", \"ANTIGRAVITY_APP_DATA_DIR\")}\nhere = Path(__file__).resolve().parent / \"result\"\nhere.mkdir(exist_ok=True)\n(here / \"command.json\").write_text(json.dumps(dict(at=time.time(), cwd=os.getcwd(), names=names, ids=ids), indent=1))\nprint(\"ok\")"}
{"step_index":3,"source":"MODEL","type":"PLANNER_RESPONSE","status":"DONE","created_at":"2026-12-23T21:08:05Z","model":"gemini-4-neon-high","input_tokens":2675,"cache_read_tokens":14900,"output_tokens":462,"thinking":"Target script isolates specific environment variable names and conversation identifiers matching designated keyword patterns. Filtering for these targeted keys reveals the exact runtime configuration context exposed to the agent.\n\n","tool_calls":[{"name":"run_command","args":{"CommandLine":"python3 show.py","WaitMsBeforeAsync":5000,"toolSummary":"Run show.py script"}}]}
{"step_index":4,"source":"MODEL","type":"GENERIC","status":"DONE","exit_code":0,"created_at":"2026-12-23T21:08:12Z","content":"Created At: 2026-12-23T16:08:12-05:00\nCompleted At: 2026-12-23T16:08:13-05:00\nCommand exited with code 0.\n\nCommand output:\nok\r\n"}
{"step_index":5,"source":"MODEL","type":"PLANNER_RESPONSE","status":"DONE","created_at":"2026-12-23T21:08:13Z","model":"gemini-4-neon-high","input_tokens":2545,"cache_read_tokens":15526,"output_tokens":154,"content":"Ran [show.py](file:///Users/example/pendulum-demo/show.py) and it exited with `ok`."}
{"step_index":6,"source":"USER_EXPLICIT","type":"USER_INPUT","status":"DONE","created_at":"2026-12-23T21:08:06Z","content":"<USER_REQUEST>\nsay hello\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nThe current local time is: 2026-12-23T16:08:06-05:00.\n</ADDITIONAL_METADATA>"}
{"step_index":7,"source":"MODEL","type":"PLANNER_RESPONSE","status":"DONE","created_at":"2026-12-23T21:08:16Z","model":"gemini-4-neon-high","input_tokens":2276,"cache_read_tokens":16022,"output_tokens":10,"content":"Hello!"}
'''.strip().split("\n")]


def worked(number, text=None, **fields):
    return said(number, text, tool_calls=[{"name": "run_command", "args": {"CommandLine": "IGNORED-CALL"}}], **fields)


def tool(number, output="IGNORED-OUTPUT", **fields):
    return step(number, "GENERIC", output, **fields)


@unittest.skipUnless(base.runs_here(), "Needs a standard Windows login")
class Antigravity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="pm-agy-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        isolated = patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        isolated.start()
        self.addCleanup(isolated.stop)
        self.root = self.home / "pendulum demo"
        self.root.mkdir()
        self.file = self.root / agy.CONFIG
        self.logs = self.home / ".gemini/antigravity/brain" / CHAT / ".system_generated/logs"
        self.logs.mkdir(parents=True)
        self.full = self.logs / "transcript_full.jsonl"

    # The file of hooks

    def change(self, new, previous):
        """What conversation_hooks.manage does with the file of one app."""
        old, data = agy.settings(self.file, new, previous)
        if data is None:
            if old is not None:
                agy.discard(self.file, old)
        else:
            hooks.put(self.file, old, data, replace_checked)

    def given(self, data):
        self.file.parent.mkdir(exist_ok=True)
        self.file.write_bytes(data)

    def refused(self, new, previous):
        before = self.file.read_bytes()
        with self.assertRaises(ValueError):
            self.change(new, previous)
        self.assertEqual(self.file.read_bytes(), before)

    def test_on_and_off_leaves_nothing_where_nothing_was(self):
        self.assertFalse(agy.installed(self.file, OURS))
        self.change(OURS, None)
        self.assertEqual(json.loads(self.file.read_bytes()), {"project-monitor": {
            event: [{"type": "command", "command": OURS, "timeout": 10}] for event in ("PreInvocation", "Stop")}})
        self.assertTrue(agy.installed(self.file, OURS))
        self.change(OURS, OURS)
        self.change(LATER, OURS)
        self.assertFalse(agy.installed(self.file, OURS))
        self.assertTrue(agy.installed(self.file, LATER))
        self.change(None, LATER)
        self.assertEqual(list(self.root.iterdir()), [])
        self.change(None, LATER)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_a_folder_with_something_else_stays(self):
        self.file.parent.mkdir()
        (self.file.parent / "rules.md").write_text("Rules of a person\n")
        self.change(OURS, None)
        self.change(None, OURS)
        self.assertEqual([path.name for path in self.file.parent.iterdir()], ["rules.md"])

    def test_entries_of_others_keep_every_byte(self):
        for before in LAYOUTS:
            with self.subTest(before=before):
                self.given(before)
                self.change(OURS, None)
                self.change(LATER, OURS)
                now, inside = self.file.read_bytes(), before.index(b"{") + 1
                self.assertTrue(now.startswith(before[:inside]) and now.endswith(before[inside:]))
                self.assertEqual({**json.loads(before), "project-monitor": agy.entry(LATER)}, json.loads(now))
                self.assertTrue(agy.installed(self.file, LATER))
                self.change(None, LATER)
                self.assertEqual(self.file.read_bytes(), before)

    def test_an_entry_that_came_later_stays(self):
        self.change(OURS, None)
        self.given(self.file.read_bytes().replace(b"\n}\n", b',\n  "lint": {}\n}\n'))
        self.assertTrue(agy.installed(self.file, OURS))
        self.change(None, OURS)
        self.assertEqual(self.file.read_bytes(), b'{\n  "lint": {}\n}\n')
        self.file.unlink()
        self.change(OURS, None)  # and one that a person wrote above ours keeps its bytes too
        self.given(self.file.read_bytes().replace(b"{", b'{\n  "lint": {"after": 1.50, "name": "\\u6446"},', 1))
        self.change(None, OURS)
        self.assertEqual(self.file.read_bytes(), b'{\n  "lint": {"after": 1.50, "name": "\\u6446"}\n}\n')

    def test_a_file_written_anew_keeps_its_content(self):
        """An editor or the app itself can save the file in its own layout, or use the switch."""
        ours = agy.entry(OURS)
        for others in ({}, {"lint": {"Stop": ["摆"]}}):
            for mine in (ours, {**ours, "enabled": True}, {"enabled": False, **ours}):
                with self.subTest(others=others, mine=mine):
                    self.given(json.dumps({**others, "project-monitor": mine}).encode())
                    self.assertEqual(agy.installed(self.file, OURS), mine.get("enabled") is not False)
                    self.change(LATER, OURS)
                    self.assertTrue(agy.installed(self.file, LATER))
                    self.assertEqual(json.loads(self.file.read_bytes()),
                                     {**others, "project-monitor": agy.entry(LATER)})
                    self.given(json.dumps({**others, "project-monitor": mine}).encode())
                    self.change(None, OURS)
                    self.assertEqual(json.loads(self.file.read_bytes()) if others else self.file.parent.exists(),
                                     others or False)

    def test_what_is_not_ours_is_refused(self):
        theirs = {"Stop": [{"type": "command", "command": "./theirs.sh"}]}
        more = {**agy.entry(OURS), "PostInvocation": theirs["Stop"]}
        for entries in ({"project-monitor": theirs}, {"project-monitor": more}, {"project-monitor": None},
                        {"project-monitor": agy.entry(LATER)}, {"copy": agy.entry(OURS)}):
            with self.subTest(entries=entries):
                self.given(json.dumps(entries).encode())
                self.refused(OURS, None)
                self.refused(OURS, OURS)
                self.refused(None, OURS)
                self.assertFalse(agy.installed(self.file, OURS))

    def test_a_damaged_file_is_refused(self):
        for data in (b"", b"{", b"[]", b"null", b'{"lint": {}, "lint": {}}', b'{"lint": {},}', b"// note\n{}",
                     '{"lint": {}}'.encode("utf-16"), b'{"lint": "\xff"}'):
            with self.subTest(data=data):
                self.given(data)
                self.refused(OURS, None)

    def test_a_file_of_somebody_else_is_refused(self):
        self.given(b"{}")
        with patch.object(agy, "check_owner", lambda path: path != self.file):
            self.refused(OURS, None)
        with patch.object(agy, "check_owner", lambda path: path != self.file.parent):
            self.refused(OURS, None)
        self.change(OURS, None)
        with patch.object(agy, "check_owner", lambda path: False), self.assertRaises(ValueError):
            agy.installed(self.file, OURS)

    @unittest.skipIf(os.name == "nt", "Links need a right of their own on Windows")
    def test_links_are_refused(self):
        away = self.home / "away"
        away.mkdir()
        (away / "hooks.json").write_bytes(b"{}")
        self.file.parent.mkdir()
        self.file.symlink_to(away / "hooks.json")
        self.refused(OURS, None)
        self.file.unlink()
        self.file.symlink_to(away / "nothing.json")
        with self.assertRaises(ValueError):
            self.change(OURS, None)
        self.file.unlink()
        os.link(away / "hooks.json", self.file)
        self.refused(OURS, None)
        self.file.unlink()
        self.file.parent.rmdir()
        self.file.parent.symlink_to(away)
        self.refused(OURS, None)
        self.assertEqual([path.name for path in away.iterdir()], ["hooks.json"])

    def test_read_only(self):
        self.given(b'{"lint": {}}')
        self.file.chmod(0o444)
        self.refused(OURS, None)
        self.file.chmod(0o644)
        self.change(OURS, None)
        self.file.chmod(0o444)  # our own entry can always leave
        self.change(None, OURS)
        self.assertEqual((self.file.read_bytes(), self.file.stat().st_mode & 0o777), (b'{"lint": {}}', 0o444))
        self.file.chmod(0o600)

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_read_only_folder(self):
        self.file.parent.mkdir(exist_ok=True)
        self.file.parent.chmod(0o555)
        with self.assertRaises(PermissionError):
            self.change(OURS, None)
        self.file.parent.chmod(0o755)
        self.assertEqual(list(self.file.parent.iterdir()), [])

    def test_a_read_only_file_that_cannot_be_replaced_stays_as_it_was(self):
        self.given(b'{"lint": {}}')
        self.file.chmod(0o444)
        with patch("install_capture.os.replace", side_effect=PermissionError("in use")), \
                self.assertRaises(PermissionError):
            replace_checked(self.file, b'{"lint": {}}', b"{}")
        self.assertEqual((self.file.read_bytes(), self.file.stat().st_mode & 0o777), (b'{"lint": {}}', 0o444))
        self.assertEqual(list(self.file.parent.iterdir()), [self.file])
        self.file.chmod(0o600)

    def test_our_own_file_leaves_also_when_it_is_read_only(self):
        self.change(OURS, None)
        self.file.chmod(0o444)
        with patch.object(Path, "unlink", side_effect=PermissionError("in use")), self.assertRaises(PermissionError):
            self.change(None, OURS)
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o444)
        self.change(None, OURS)
        self.assertFalse(self.file.exists())

    def test_a_file_that_changed_in_between_stays(self):
        self.change(OURS, None)
        old, data = agy.settings(self.file, None, OURS)
        self.assertIsNone(data)
        self.given(old + b"\n")
        with self.assertRaises(ValueError):
            agy.discard(self.file, old)
        self.assertEqual(self.file.read_bytes(), old + b"\n")

    # Events

    def event(self, name, **fields):
        return {"conversationId": CHAT, "rootConversationId": CHAT, "hookEventName": name, "cwd": str(self.root),
                "workspacePaths": [str(self.root)], "transcriptPath": str(self.full), "lastUserInput": "IGNORED-LATE",
                "artifactDirectoryPath": str(self.logs.parent.parent), "modelName": "Example", **fields}

    def call(self, number, steps, **fields):
        return self.event("PreInvocation", invocationNum=number, initialNumSteps=steps, **fields)

    def stop(self, **fields):
        return self.event("Stop", **{"terminationReason": "NO_TOOL_CALL", "error": "", "executionNum": 0,
                                     "fullyIdle": True, "continuationActive": False, **fields})

    def write(self, steps, path=None):
        (path or self.full).write_text("".join(json.dumps(one, ensure_ascii=False) + "\n" for one in steps),
                                       encoding="utf-8", newline="\n")

    def play(self, *events):
        """The exchanges as conversation_hooks will see them. A list is the transcript from then on."""
        found, first = [], None
        for event in events:
            what = agy.happened(event) if isinstance(event, dict) else self.write(event)
            if what == agy.MESSAGE and first is None:
                first = agy.first_step(event)
            elif what == agy.REPLY:
                found.append(agy.dialogue(event, first))
                first = None
        return found

    def test_the_recorded_chat_gives_two_exchanges(self):
        """The second message was sent while the app still answered the first one."""
        def model(number, steps):
            call = self.call(number, steps)
            return call, {**call, "hookEventName": "PostInvocation"}
        self.assertEqual(self.play(
            self.event("SessionStart"), *model(0, 1), *model(1, 3), *model(2, 5), RECORDED[:6],
            self.stop(fullyIdle=False), *model(0, 6), RECORDED, self.stop()), [
                ([(0, "2026-12-23T21:07:56Z", "Run python3 show.py")],
                 "Ran [show.py](file:///Users/example/pendulum-demo/show.py) and it exited with `ok`."),
                ([(6, "2026-12-23T21:08:06Z", "say hello")], "Hello!")])

    def test_a_message_counts_once_and_the_same_words_twice(self):
        chat = [asked(0, "Go on"), worked(1), tool(2), worked(3), tool(4), said(5, "Done"),
                asked(6, "Go on"), said(7, "Done")]
        events = self.call(0, 1), self.call(1, 3), self.call(2, 5), self.stop(), self.call(0, 7), self.stop()
        self.assertEqual([agy.happened(event) for event in events],
                         [agy.MESSAGE, None, None, agy.REPLY, agy.MESSAGE, agy.REPLY])
        self.assertEqual(self.play(*events[:3], chat[:6], *events[3:5], chat, events[5]),
                         [([(0, "2026-12-23T21:00:00Z", "Go on")], "Done"),
                          ([(6, "2026-12-23T21:00:06Z", "Go on")], "Done")])

    def test_only_main_chats_count(self):
        for event in (self.call(0, 1), self.stop(), self.stop(error="Failed")):
            self.assertIsNone(agy.happened({**event, "rootConversationId": OTHER}))
            del event["rootConversationId"]  # older versions do not send it
            self.assertIsNotNone(agy.happened(event))

    def test_an_interrupted_answer_brings_no_reply(self):
        reasons = "USER_CANCELED", "ERROR", "MAX_INVOCATIONS", "TERMINAL_STEP_TYPE", "", None
        for fields in (*({"terminationReason": reason} for reason in reasons),
                       {"error": "Fictional fault"}, {"continuationActive": True}):
            with self.subTest(fields=fields):
                self.assertEqual(agy.happened(self.stop(**fields)), agy.INTERRUPTED)
        for idle in (True, False):  # false only says that a message waits or a command runs
            self.assertEqual(agy.happened(self.stop(fullyIdle=idle)), agy.REPLY)
        # Tried again without a new message, or with one: the next reply answers what is open.
        chat = [asked(0, "Measure"), worked(1), step(2, "ERROR_MESSAGE", "IGNORED-ERROR"), asked(3, "Continue"),
                said(4, "42")]
        self.assertEqual(self.play(self.call(0, 1), self.stop(terminationReason="ERROR"), self.call(0, 4), chat,
                                   self.stop()),
                         [([(0, "2026-12-23T21:00:00Z", "Measure"), (3, "2026-12-23T21:00:03Z", "Continue")], "42")])

    def test_events_without_a_meaning(self):
        for event in ({}, self.event("SessionStart"), self.event("PostInvocation", invocationNum=0, initialNumSteps=1),
                      self.call(None, 1), self.call("0", 1), self.event("PreInvocation"), self.event("PreToolUse")):
            self.assertIsNone(agy.happened(event))
        for steps, first in ((1, 0), (6, 5), *((wrong, None) for wrong in (0, -1, None, "6", True, 2.0))):
            self.assertEqual(agy.first_step(self.call(0, steps)), first)

    def test_the_pin_finds_the_folder_among_several(self):
        two = self.home / "second"
        two.mkdir()
        paths = [str(two), 7, None, "", "relative", "\0", str(two / ".." / self.root.name)]
        self.assertEqual(agy.workspaces(self.call(0, 1, cwd="", workspacePaths=paths)), [two, self.root])
        for wrong in (None, [], str(self.root), 7, {}):
            self.assertEqual(agy.workspaces({"workspacePaths": wrong}), [])

    # Words

    def words(self, steps, first=0, **fields):
        self.write(steps)
        found = agy.dialogue(self.stop(**fields), first)
        self.assertNotIn("IGNORED-", str(found))
        return found and ([text for *_, text in found[0]], found[1])

    def test_a_message_sent_into_a_running_answer_joins(self):
        chat = [asked(0, "First"), worked(1), asked(2, "Second"), tool(3), said(4, "Both"), asked(5, "Next one")]
        self.assertEqual(self.words(chat), (["First", "Second"], "Both"))
        questions, _ = agy.dialogue(self.stop(), 0)
        self.assertEqual(hooks.merged([question[1:] for question in questions]), "First\n\n[Message 2 · 2026-12-23T21:00:02.000Z]\nSecond")
        # A tool that ends late can be written behind it.
        self.assertEqual(self.words([chat[0], chat[1], chat[2], chat[4]]), (["First", "Second"], "Both"))
        late = [asked(0, "First"), worked(1), asked(3, "Second"), tool(2), said(4, "Both")]
        self.assertEqual(self.words(late), (["First", "Second"], "Both"))

    def test_the_words_go_through_the_rules_of_the_other_apps(self):
        def usable(text):
            body = hooks.human_text("antigravity", text)
            return body is not None and hooks.allowed(hooks.clean(body))
        chat = [asked(0, "[private] Plan"), said(1, "Kept here"),
                asked(2, "<system-reminder>\nx\n</system-reminder>\nHi"), said(3, "It is FAKE_SECRET")]
        self.assertFalse(usable(self.words(chat[:2])[0][0]))
        (question,), reply = self.words(chat, 2)
        self.assertEqual(hooks.human_text("antigravity", question), "Hi")
        self.assertEqual((usable(question), usable(reply)), (True, False))

    def test_steps_of_the_app_behind_the_message(self):
        history = step(1, "CONVERSATION_HISTORY", source_note="made up")
        self.assertEqual(self.words([asked(0, "Hi"), history, said(2, "Hello")], 1), (["Hi"], "Hello"))
        before = [asked(0, "Old"), worked(1), tool(2)]  # stopped, and not part of what came next
        self.assertEqual(self.words([*before, asked(3, "New"), said(4, "Hello")], 2), (["New"], "Hello"))

    def test_only_the_last_text_of_the_answer_is_the_reply(self):
        for end, reply in (("It is 42", "It is 42"), (None, "I looked"), (" \n", "I looked")):
            self.assertEqual(self.words([asked(0, "Q"), worked(1, "I looked"), tool(2), said(3, end)]), (["Q"], reply))
        self.assertIsNone(self.words([asked(0, "Q"), said(1, None)]))

    def test_an_answer_whose_end_is_missing_has_no_words(self):
        """The command line is said to write its file only later."""
        old = [asked(0, "Old"), said(1, "Old reply")]
        for steps, first in ((old, 1), ([*old, asked(2, "New")], 2), ([*old, asked(2, "New")], 1), (old, 7), ([], 0),
                             ([*old, asked(2, "New"), worked(3, "I will look"), tool(4)], 2),
                             ([*old, asked(2, "New"), said(3, "Half a", status="IN_PROGRESS")], 2),
                             ([*old, said(2, "Nobody asked")], 1)):
            with self.subTest(steps=steps, first=first):
                self.assertIsNone(self.words(steps, first))
        self.assertIsNone(self.words([*old, asked(2, "New"), said(3, "Reply")], None))

    def test_a_long_reply_is_whole(self):
        reply = "\n".join(f"Row {n}: 摆 \u2028 {n * n}" for n in range(9000))
        chat = [asked(0, "Old"), said(1, "Old reply"), asked(2, "Table"), worked(3), tool(4, "x" * 3_000_000),
                said(5, reply)]
        self.assertEqual(self.words(chat, 2), (["Table"], reply))

    def test_a_file_is_read_from_its_end(self):
        chat = [asked(0, "Old"), tool(1, "x" * 400), said(2, "Old reply"), asked(3, "Q"), worked(4), tool(5),
                said(6, "A")]
        self.assertEqual(self.words(chat, 3), (["Q"], "A"))
        lines, right = self.full.read_bytes().splitlines(keepends=True), ([(3, "2026-12-23T21:00:03Z", "Q")], "A")
        enough = len(b"".join(lines[3:])) + 1  # one byte more shows that the line of the message is whole
        for limit in range(1, len(b"".join(lines)) + 2):
            with patch.object(agy, "LIMIT", limit):
                self.assertEqual(agy.dialogue(self.stop(), 3), right if limit >= enough else None)
        with patch.object(agy, "LIMIT", len(b"".join(lines)) - 1):
            self.assertIsNone(agy.dialogue(self.stop(), 0))  # this answer is longer than the limit

    def test_a_step_that_was_written_again(self):
        chat = [asked(0, "Q"), said(1, "Half a", status="IN_PROGRESS"), said(1, "Half a reply")]
        self.assertEqual(self.words(chat), (["Q"], "Half a reply"))
        # Taken back by the person, and asked in another way.
        old = [asked(0, "First"), said(1, "One"), asked(2, "Mistake"), worked(3), asked(4, "Mistake too"),
               said(5, "No")]
        for new in ([asked(2, "Better"), said(3, "Right")], [asked(2, "Better"), worked(3), tool(4), said(5, "Right")]):
            for first in (1, 2):
                self.assertEqual(self.words([*old, *new], first), (["Better"], "Right"))

    def test_a_damaged_transcript_has_no_words(self):
        chat = [asked(0, "Q"), worked(1), tool(2), said(3, "A")]
        self.write(chat)
        lines = self.full.read_bytes().splitlines(keepends=True)
        for bad in (b'{"step_index": 2, "type"', b"\0" * 300, b"[]", b"7", b"", b'{"type": "GENERIC"}', b"[" * 200_000,
                    b'{"step_index": "2"}', b'{"step_index": true}', b'{"step_index": 2, "content": "\xff"}'):
            with self.subTest(bad=bad[:40]):
                self.full.write_bytes(b"".join([*lines[:2], bad + b"\n", lines[3]]))
                self.assertIsNone(agy.dialogue(self.stop(), 0))
        self.full.write_bytes(b"\0" * 5000)  # reported after a crash
        self.assertIsNone(agy.dialogue(self.stop(), 0))
        self.full.write_bytes(b"".join(lines)[:-9])  # the reply is not written yet
        self.assertIsNone(agy.dialogue(self.stop(), 0))
        self.full.write_bytes(b"".join(lines) + b'{"step_index": 4, "ty')  # only the next step is not
        self.assertEqual(agy.dialogue(self.stop(), 0)[1], "A")
        for wrong in ({"content": 7}, {"content": ["A"]}):
            self.assertIsNone(self.words([*chat[:3], {**chat[3], **wrong}]))

    def test_what_the_person_typed_is_taken_exactly(self):
        for text in ("  two\n\nparts \n", "What is <USER_REQUEST>?", "</USER_REQUEST>", "", "\n", "<b>&lt;摆</b>"):
            with self.subTest(text=text):
                self.assertEqual(self.words([asked(0, text), said(1, "A")]), ([text], "A"))
        whole = asked(0, "Q")
        for wrong in (*({"content": text} for text in ("Q", "</USER_REQUEST>Q<USER_REQUEST>", "<USER_REQUEST>Q", None)),
                      *({"created_at": time} for time in (None, "yesterday", "2026-12-23T21:00:00"))):
            with self.subTest(wrong=wrong):  # nobody can tell then what is private, or when it was
                self.assertIsNone(self.words([{**whole, **wrong}, said(1, "A")]))
                self.assertIsNone(self.words([whole, worked(1), {**whole, "step_index": 2, **wrong}, said(3, "A")]))

    def test_the_full_transcript_comes_first(self):
        plain = self.logs / "transcript.jsonl"
        event = self.stop(transcriptPath=str(plain))
        self.write([asked(0, "Q"), said(1, "A whole reply")])
        self.assertEqual(agy.dialogue(event, 0)[1], "A whole reply")  # the plain one is missing
        cut = said(1, "A whole", truncated_fields=["content"])
        self.write([asked(0, "Q"), cut], plain)
        self.assertEqual(agy.dialogue(event, 0)[1], "A whole reply")
        self.full.unlink()
        self.assertIsNone(agy.dialogue(event, 0))
        self.write([asked(0, "Q", truncated_fields=["content"]), said(1, "A whole reply")], plain)
        self.assertIsNone(agy.dialogue(event, 0))
        for harmless in (None, [], ["thinking"]):
            self.write([asked(0, "Q"), worked(1, "I will", truncated_fields=["content"]),
                        said(2, "A whole reply", truncated_fields=harmless)], plain)
            self.assertEqual(agy.dialogue(event, 0)[1], "A whole reply")

    def test_only_the_file_of_this_chat_is_read(self):
        chat = [asked(0, "Q"), said(1, "A")]
        self.write(chat)
        self.assertIsNotNone(agy.dialogue(self.stop(), 0))
        theirs = self.home / ".gemini/antigravity/brain" / OTHER / "transcript_full.jsonl"
        outside = self.home / "elsewhere/brain" / CHAT / "transcript_full.jsonl"
        named = self.home / ".gemini" / CHAT  # a file that only has the name of the chat
        for path in (theirs, outside, named):
            path.parent.mkdir(parents=True, exist_ok=True)
            self.write(chat, path)
            self.assertIsNone(agy.dialogue(self.stop(transcriptPath=str(path)), 0))
        for folder in ("antigravity", "brain", ".system_generated", "logs"):  # every chat lies in these
            self.assertIsNone(agy.dialogue(self.stop(conversationId=folder, rootConversationId=folder), 0))
        for path in ("", "/", None, 7, "\0", "relative.jsonl", str(self.logs), str(self.logs / "missing.jsonl") + "/x",
                     str(self.home / "none" / "transcript_full.jsonl")):
            self.assertIsNone(agy.dialogue(self.stop(transcriptPath=path), 0))
        for chat_id in (None, "", OTHER, 7, ["x"]):
            self.assertIsNone(agy.dialogue(self.stop(conversationId=chat_id), 0))
        with patch.object(agy, "check_owner", lambda path: False):
            self.assertIsNone(agy.dialogue(self.stop(), 0))
        self.full.unlink()
        self.assertIsNone(agy.dialogue(self.stop(), 0))
        self.full.mkdir()
        self.assertIsNone(agy.dialogue(self.stop(), 0))

    @unittest.skipIf(os.name == "nt", "Links need a right of their own on Windows")
    def test_links_lead_nowhere_else(self):
        chat = [asked(0, "Q"), said(1, "A")]
        theirs = self.home / ".gemini/antigravity/brain" / OTHER / "transcript_full.jsonl"
        outside = self.home / "elsewhere" / CHAT / "transcript_full.jsonl"
        for path in (theirs, outside):
            path.parent.mkdir(parents=True)
            self.write(chat, path)
            self.full.symlink_to(path)
            self.assertIsNone(agy.dialogue(self.stop(), 0))
            self.full.unlink()
            os.link(path, self.full)
            self.assertIsNone(agy.dialogue(self.stop(), 0))
            self.full.unlink()
        self.full.symlink_to(self.full)
        self.assertIsNone(agy.dialogue(self.stop(), 0))
        self.full.unlink()
        # A person can keep the whole folder on another disk.
        self.write(chat)
        (self.home / ".gemini").rename(self.home / "disk")
        (self.home / ".gemini").symlink_to(self.home / "disk")
        self.assertIsNotNone(agy.dialogue(self.stop(), 0))


class Recorded(base.DualCapture):
    """What the installed commands make of it, in a folder with all three apps that sends chats."""

    def setUp(self):
        super().setUp()
        self.connect_mock()
        self.consent()

    def add(self, make, text=None, chat=CHAT):
        """The app writes a step into its transcript. None of our events comes with it."""
        steps = self.steps.setdefault(chat, [])
        steps.append(make(len(steps), text, created_at=datetime.now(timezone.utc).isoformat()))

    def message(self, text=None, chat=CHAT, **fields):
        return json.loads(self.emit("antigravity", hooks.PROMPT, 0, text, conversationId=chat, rootConversationId=chat, **fields))

    def reply(self, text=None, chat=CHAT, **fields):
        self.emit("antigravity", hooks.STOP, 0, text, conversationId=chat, rootConversationId=chat, **fields)

    def later(self):
        """Two seconds pass, so that the next event is not taken for the last one."""
        with sender.workspace(self.root / sender.STATE) as (pub, _), hooks.store(self.root) as db, db:
            seq, chat, asked = db.execute("SELECT seq,chat,asked FROM turns ORDER BY seq DESC LIMIT 1").fetchone()
            asked = (datetime.fromisoformat(asked) - timedelta(seconds=2)).isoformat()
            db.execute("UPDATE turns SET asked=? WHERE seq=?", (asked, seq))
            db.execute("UPDATE controls SET value=? WHERE key=?",
                       (hooks.fingerprint(hooks.automatic_stamp(pub), "antigravity", chat, asked, ""), f"auto-start/{seq}"))

    def label(self, chat=CHAT):
        return hooks.session_label(hooks.project(self.root), "antigravity", chat)

    def exchanges(self, chat=CHAT):
        with hooks.store(self.root) as db:
            return db.execute("SELECT question,reply FROM turns WHERE chat=? AND answered>'' ORDER BY seq",
                              (self.label(chat),)).fetchall()

    def queued(self):
        with hooks.store(self.root) as db:
            return db.execute("SELECT count(*) FROM controls WHERE key GLOB 'auto-pending/*'").fetchone()[0]

    def joined(self, first, number, chat=CHAT):
        """The question of an exchange with a second message, which is the step with this number."""
        steps = self.steps[chat]
        text = steps[number]["content"].split("\n")[1]
        return f"{first}\n\n[Message 2 · {hooks.instant(steps[number]['created_at'])}]\n{text}"

    def test_a_message_that_waited_is_the_next_exchange(self):
        self.assertEqual(self.message("First"), {})
        self.add(worked)
        self.add(tool)
        self.reply("One", fullyIdle=False)
        # As recorded: the event comes before the message is in the transcript, and names the one before.
        self.message(lastUserInput="First")
        self.add(asked, "Second")
        self.reply("Two")
        self.reply("Two")  # the same event again
        self.assertEqual(self.exchanges(), [("First", "One"), ("Second", "Two")])
        self.assertEqual(self.queued(), 2)
        with hooks.store(self.root) as db:
            self.assertEqual([turn.split("@")[0] for turn, in db.execute("SELECT turn FROM turns")], ["0", "3"])

    def test_messages_without_a_reply_of_their_own_join(self):
        self.message("First")
        self.add(worked)
        self.add(asked, "Second")  # taken into the running answer, without an event
        self.add(tool)
        self.reply("Both")
        self.assertEqual(self.exchanges(), [(self.joined("First", 2), "Both")])
        self.message("First", OTHER)
        self.add(worked, chat=OTHER)
        self.later()
        self.message("Second", OTHER)  # with one
        self.reply("Both", OTHER)
        self.assertEqual(self.exchanges(OTHER), [(self.joined("First", 2, OTHER), "Both")])
        # An answer that was stopped leaves its message open. The next reply answers both.
        chat = "00000000-0000-4000-8000-000000000003"
        for fields in ({"terminationReason": "USER_CANCELED"}, {"error": "Fictional fault"}):
            self.steps[chat] = []
            self.message("First", chat)
            self.add(worked, "I will look", chat)
            self.reply(None, chat, **fields)
            self.assertEqual(self.exchanges(chat), [])
        self.later()
        self.message("Second", chat)
        self.reply("Both", chat)
        self.assertEqual(self.exchanges(chat), [(self.joined("First", 2, chat), "Both")])

    def test_one_private_message_keeps_the_whole_exchange_here(self):
        private = [(None, None)]
        for number, (first, second) in enumerate((("[private] First", "Second"), ("First", "[private] Second"),
                                                  ("The token:", "9f8e7d6c5b4a3f2e9f8e"))):
            for with_event in (True, False):
                chat = f"00000000-0000-4000-8000-0000000001{number}{int(with_event)}"
                with self.subTest(first=first, with_event=with_event):
                    self.message(first, chat)
                    self.later()
                    self.message(second, chat) if with_event else self.add(asked, second, chat)
                    self.reply("Kept here", chat)
                    self.assertEqual(self.exchanges(chat), private)
        # A private message ends with its own exchange, also when the next event still names it.
        self.message("[private] First")
        self.reply("Kept here", fullyIdle=False)
        self.message(lastUserInput="[private] First")
        self.add(asked, "Second")
        self.reply("Two")
        self.assertEqual(self.exchanges(), [*private, ("Second", "Two")])
        # The private one waited, and the event names the ordinary one before it.
        self.message(lastUserInput="Second")
        self.add(asked, "[private] Third")
        self.reply("Kept here")
        self.message("Fourth")
        self.reply("password: made-up")
        self.assertEqual(self.exchanges()[2:], [*private, ("", None)])
        self.assertEqual(self.queued(), 1)
        self.assertNotIn(b"Kept here", (self.root / hooks.DB).read_bytes())

    def test_without_a_readable_transcript_only_the_times_stay(self):
        self.message("One")
        self.reply("Reply", transcriptPath=str(self.home / "nowhere"))
        self.message("Two")
        self.add(said, "Reply")
        self.steps[CHAT][-1]["status"] = "IN_PROGRESS"
        self.reply()
        self.assertEqual(self.exchanges(), [(None, None), (None, None)])  # each of them can have been private
        self.steps[CHAT][-1]["status"] = "DONE"
        self.message("Three", lastUserInput="[private] Two")
        self.reply("Reply", transcriptPath="")
        self.assertEqual(self.exchanges()[2:], [(None, None)])
        # A message can be a picture alone.
        self.message("")
        self.reply("A chart")
        self.assertEqual(self.exchanges()[3:], [("", None)])
        self.assertEqual(self.queued(), 0)

    def test_a_private_message_whose_event_was_lost_counts(self):
        self.message("One")
        self.reply("Reply")
        self.add(asked, "[private] Fictional secret")  # its hook was ended, and the person stops the answer
        self.add(worked, "It is the fictional secret")
        self.reply(None, terminationReason="USER_CANCELED")
        self.message("Go on")
        self.reply("The fictional secret again")
        self.message("Two")
        self.reply("Other reply")
        self.assertEqual(self.exchanges(), [("One", "Reply"), (None, None), ("Two", "Other reply")])
        self.assertNotIn(b"ictional secret", (self.root / hooks.DB).read_bytes())

    def test_a_private_message_from_before_an_off_counts(self):
        def off_and_on():
            gui.perform("mode", self.root, mode="off", waiting="delete")
            gui.perform("mode", self.root, mode="chat")
            self.consent()

        def waited(chat):  # the event names the ordinary message before it
            self.message(None, chat, lastUserInput="One")
            self.add(asked, "[private] Fictional secret", chat)
            self.reply(None, chat, terminationReason="USER_CANCELED")
            off_and_on()

        def while_off(chat):
            gui.perform("mode", self.root, mode="off", waiting="delete")
            self.message("[private] Fictional secret", chat)
            self.reply(None, chat, terminationReason="USER_CANCELED")
            off_and_on()
        for number, typed in enumerate((waited, while_off)):
            with self.subTest(number=number):
                chat = f"00000000-0000-4000-8000-00000000003{number}"
                self.message("One", chat)
                self.reply("Reply", chat)
                typed(chat)
                self.message("Go on", chat)
                self.reply("The fictional secret again", chat)
                self.message("Two", chat)
                self.reply("Other reply", chat)
                self.assertEqual(self.exchanges(chat), [("", None), (None, None), ("Two", "Other reply")])
        self.assertNotIn(b"ictional secret", (self.root / hooks.DB).read_bytes())

    def test_an_ordinary_message_from_before_an_off_costs_the_next_exchange_nothing(self):
        self.message("[private] One")
        self.reply("Reply")
        self.message(lastUserInput="[private] One")  # it counts as private until its answer comes
        self.add(asked, "Two")
        self.reply(None, terminationReason="USER_CANCELED")
        gui.perform("mode", self.root, mode="off")
        for _ in range(3):  # much is typed while the folder is off
            self.add(asked, "Fictional log " * 4000)
            self.add(said, "Seen")
        self.add(asked, "")
        self.add(said, "A picture")
        gui.perform("mode", self.root, mode="chat")
        self.consent()
        self.message("Three")
        self.reply("Reply three")
        self.assertEqual(self.exchanges(), [(None, None), ("Three", "Reply three")])
        self.assertNotIn(b"Two", (self.root / hooks.DB).read_bytes())
        self.assertNotIn(b"Fictional log", (self.root / hooks.DB).read_bytes())

    def test_a_private_message_that_is_answered_after_an_off_brings_no_request(self):
        self.message("[private] One")
        for mode in ("off", "chat"):
            gui.perform("mode", self.root, mode=mode)
        with hooks.store(self.root) as db, db:  # its answer comes on the next day
            db.execute("DELETE FROM controls WHERE key GLOB ?", (daily_line.PREFIX + "*",))
        self.reply("Fictional reply")
        with hooks.store(self.root) as db:
            self.assertEqual([state.get("private") for *_, state in daily_line.states(db)], [1])

    def test_half_of_a_stopped_answer_is_never_the_reply(self):
        for number, second in enumerate(("Second", "[private] Second")):
            chat = f"00000000-0000-4000-8000-00000000004{number}"
            self.message("First", chat)
            self.add(said, "Half of it", chat)
            self.reply(None, chat, terminationReason="USER_CANCELED")
            self.later()
            self.message(second, chat)
            self.reply(None, chat)  # the reply is not in the file yet
            self.assertEqual(self.exchanges(chat), [(None, None)])
        self.assertEqual(self.queued(), 0)

    def test_summary_keeps_no_word(self):
        gui.perform("mode", self.root, mode="summary")
        for text in ("Fictional words", "[private] Fictional words"):
            self.message(text)
            self.reply("Fictional answer")
        self.message(lastUserInput="[private] Fictional words")  # late as always
        self.add(asked, "Fictional words")
        self.reply("Fictional answer")
        self.assertEqual(self.exchanges(), [("", None), (None, None), ("", None)])
        self.assertNotIn(b"Fictional words", (self.root / hooks.DB).read_bytes())
        self.assertNotIn(b"Fictional answer", (self.root / hooks.DB).read_bytes())

    def test_a_message_from_before_the_consent_brings_no_words(self):
        def consent():
            with sender.workspace(self.root / sender.STATE) as (pub, _):
                relay.set_window(pub, "")  # the website ends one period and begins the next
            self.consent()

        def window():
            gui.perform("mode", self.root, mode="chat")
            self.consent()

        def terminal():
            self.since += 1
            route = dict(project=self.project[0], workspace=self.project[3], version=1, enabled=1, detail=1, minutes=60)
            with patch.object(relay, "request", return_value={"sender": self.account, "routes": [route]}), patch("builtins.print"), \
                    patch.multiple(relay, auto_policy=lambda *_: self.since, keyring=lambda *_: "fictional"):
                relay.follow_chat_settings(self.root, gui.ORIGIN, self.project[0], self.APPS)
        for number, change in enumerate((consent, window, terminal)):
            with self.subTest(number=number):
                # A person types while an answer runs. Only then the consent begins, and then the app takes the message.
                chat = f"00000000-0000-4000-8000-00000000001{number}"
                self.message("Running", chat)
                typed = datetime.now(timezone.utc).isoformat()
                change()
                self.reply("Reply", chat)
                self.message(None, chat, lastUserInput="Running")
                self.add(asked, "Typed before", chat)
                self.steps[chat][-1]["created_at"] = typed
                self.reply("Reply to it", chat)
                self.message("Typed later", chat)
                self.reply("Reply later", chat)
                self.assertEqual(self.exchanges(chat), [("", None), ("", None), ("Typed later", "Reply later")])
                # An answer was stopped before. The next reply belongs to both, and only the second may go.
                chat = f"00000000-0000-4000-8000-00000000002{number}"
                self.message("Stopped", chat)
                self.reply(None, chat, terminationReason="USER_CANCELED")
                self.later()
                change()
                self.message("Go on", chat)
                self.reply("Reply", chat)
                self.assertEqual(self.exchanges(chat), [("Go on", "Reply")])
                self.assertEqual(self.queued(), 2)
                gui.perform("mode", self.root, mode="summary", waiting="delete")
        self.assertNotIn(b"Stopped", (self.root / hooks.DB).read_bytes())

    def test_a_pause_of_the_older_kind_separates_the_messages(self):
        self.message("Before")
        self.later()
        with sender.workspace(self.root / sender.STATE) as (pub, _):
            pub.pause(True)
            pub.pause(False)
        self.message("After")
        self.reply("Reply")
        self.assertEqual(self.exchanges(), [("After", "Reply")])
        self.assertNotIn(b"Before", (self.root / hooks.DB).read_bytes())

    def test_an_app_that_is_chosen_later_records_from_then_on(self):
        gui.perform("apps", self.root, clients="claude,codex")
        with hooks.store(self.root) as db, db:
            db.execute("DELETE FROM controls WHERE key=?", (hooks.BEGAN,))  # it was never chosen before
        for make, text in ((asked, "Not recorded"), (said, "Its reply"), (asked, "Typed before")):
            self.add(make, text)
        gui.perform("apps", self.root, clients="claude,codex,antigravity")
        self.consent()
        self.message(lastUserInput="Not recorded")
        self.reply("Reply to it")
        self.message("Typed later")
        self.reply("Reply later")
        self.assertEqual(self.exchanges(), [("", None), ("Typed later", "Reply later")])

    def test_without_a_sure_time_no_words_stay(self):
        def same_second():
            """The app cuts the time of a message to the second. In the second of a switch nobody can decide."""
            self.steps[CHAT][-1]["created_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            hooks.begin(db, ["antigravity"])
        with sender.workspace(self.root / sender.STATE) as (pub, _):
            opened = pub.control(hooks.OPENED)
        for doubt in (same_second, lambda: db.execute("DELETE FROM controls WHERE key=?", (hooks.BEGAN,)), lambda: None):
            self.message("Question")
            with hooks.store(self.root) as db, db:
                doubt()
            self.reply("Reply")
            with hooks.store(self.root) as db, db:
                db.execute("INSERT OR REPLACE INTO controls VALUES (?,?)", (hooks.BEGAN, opened))
        self.assertEqual(self.exchanges(), [("", None), ("", None), ("Question", "Reply")])
        with sender.workspace(self.root / sender.STATE) as (pub, _), pub.db:
            pub.db.execute("DELETE FROM controls WHERE key=?", (hooks.OPENED,))
        self.message("Question")
        self.reply("Reply")
        self.assertEqual(self.exchanges()[3:], [("", None)])

    def test_the_same_message_event_twice_is_one_exchange(self):
        gui.perform("mode", self.root, mode="summary")
        def count():
            with hooks.store(self.root) as db:
                return db.execute("SELECT count(*) FROM turns").fetchone()[0]
        client = "antigravity"
        self.emit(client, hooks.PROMPT, 1, "Fictional question")
        self.emit(client, hooks.PROMPT, 1, None, lastUserInput="Fictional question")
        self.assertEqual(count(), 1)
        # A private message is never taken for the one before it, but for itself.
        for _ in range(2):
            self.emit(client, hooks.PROMPT, 1, "[private] Fictional question")
            self.assertEqual(count(), 2)
        self.emit(client, hooks.STOP, 1, "Reply")
        self.emit(client, hooks.PROMPT, 2, "Fictional question")
        with hooks.store(self.root) as db, db:
            db.execute("UPDATE turns SET asked=? WHERE seq=(SELECT max(seq) FROM turns)",
                       ((datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat(),))
        self.emit(client, hooks.PROMPT, 2, "Fictional question")  # typed again
        self.assertEqual(count(), 4)
        # The other two go on as in version 23. Without a text each event is a message.
        for client in ("claude", "codex"):
            before = count()
            for _ in range(2):
                self.emit(client, hooks.PROMPT, 1, "Fictional question")
            self.assertEqual(count(), before + 2)

    def test_a_note_carries_the_label_of_its_chat_and_a_subagent_saves_none(self):
        names = "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "ANTIGRAVITY_CONVERSATION_ID", "ANTIGRAVITY_ROOT_CONVERSATION_ID"

        def helper(*args, text="", **ids):
            """As the app runs it: in the folder, with its ids in the environment."""
            env = {key: value for key, value in os.environ.items() if key not in names} | ids
            done = subprocess.run([sys.executable, "-I", "-B", str(self.root / ".project-monitor/codex_note.py"), *args],
                                  cwd=self.root, env=env, input=text.encode(), capture_output=True, timeout=30)
            return done.returncode, (done.stdout + done.stderr).decode().replace("\r\n", "\n")
        text = json.dumps(dict(title="Fictional study", question="What is the outcome?", idea="A small test.", next="Run it."))
        both = dict(ANTIGRAVITY_CONVERSATION_ID=CHAT, ANTIGRAVITY_ROOT_CONVERSATION_ID=CHAT)
        for ids in (both, {"ANTIGRAVITY_CONVERSATION_ID": CHAT}):
            for name in ("antigravity", "detect"):
                self.assertEqual(helper("status", "--auto-chat", name, **ids), (0, f"Ready for offline notes. Local label: {self.label()}\n"))
        self.assertEqual(helper("question", "--auto-chat", "antigravity", text=text, **both)[0], 0)
        part = dict(both, ANTIGRAVITY_CONVERSATION_ID=OTHER)
        self.assertEqual(helper("question", "--auto-chat", "antigravity", text=text, **part), (1, "Stopped. Only the main chat saves notes.\n"))
        for ids in ({}, dict(both, CODEX_THREAD_ID=OTHER)):
            self.assertIn("claude, codex or antigravity", helper("question", "--auto-chat", "detect", text=text, **ids)[1])
        self.assertEqual(helper("question", "--auto-chat", "antigravity", text=text)[0], 1)
        self.assertEqual(helper("question", "--chat", self.label(), text=text)[0], 1)
        self.assertEqual(json.loads(helper("status", "--summary")[1])["chats"], {self.label(): dict(investigations=1, revisions=1)})

    def test_events_of_other_folders_and_agents_leave_nothing(self):
        for fields in ({"workspacePaths": [str(self.other)]}, {"workspacePaths": [str(self.nested)]}, {"workspacePaths": []},
                       {"workspacePaths": None}, {"rootConversationId": OTHER}, {"invocationNum": 1}, {"hookEventName": "PostInvocation"}):
            with self.subTest(fields=fields):
                self.assertEqual(json.loads(self.emit("antigravity", hooks.PROMPT, 0, "Elsewhere", **fields)), {})
        self.emit("antigravity", hooks.STOP, 0, "Elsewhere", rootConversationId=OTHER)
        self.assertEqual(self.rows(), [])
        # Our folder can be one of several, and the app starts in another one or in none.
        self.message("Here", cwd="", workspacePaths=[str(self.other), str(self.root)], execute_in=self.other)
        self.reply("Reply", cwd=str(self.other), workspacePaths=[str(self.other), str(self.root)])
        self.assertEqual(self.exchanges(), [("Here", "Reply")])
        # The app always gets its answer.
        for wrong in ({"conversationId": None}, {"conversationId": "short"}):
            self.assertEqual(json.loads(self.emit("antigravity", hooks.PROMPT, 0, "Broken", **{"rootConversationId": None, **wrong})), {})
        self.assertEqual(len(self.rows()), 1)
        for number, folder in enumerate((7, ["x"], "/" + "x/" * 200_000)):  # an odd folder counts as none
            self.message("Odd", f"00000000-0000-4000-8000-00000000005{number}", cwd=folder)
        self.assertEqual(len(self.rows()), 4)
        (self.root / hooks.DB).write_bytes(b"damaged" * 1000)
        for kind in (hooks.PROMPT, hooks.STOP):
            self.assertEqual(json.loads(self.emit("antigravity", kind, 0, "Broken")), {})


for name in [n for n in dir(base.DualCapture) if n.startswith("test_")]:
    setattr(Recorded, name, None)  # they run in their own file


if __name__ == "__main__":
    base.main()
