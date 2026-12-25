"""What is different in Antigravity: its file of hooks, its events, and words that only its transcript holds.

Seen with the app 2.43.0 on macOS. test_agy_hooks.py holds the recorded chat. The command line app writes its
transcript after the Stop hook. Nobody can tell then what was private, so its chats stay on this computer.
"""
from contextlib import suppress
from datetime import datetime
import json
import os
from pathlib import Path
import stat

from codex_note import _unique
from desktop_support import check_owner

CONFIG, NAME = ".agents/hooks.json", "project-monitor"
NEW = b"{\n}\n"  # a file that we made, without our entry
LIMIT = 32 * 1024 * 1024  # of a transcript, counted from its end
LONGEST = 4096  # characters of a path in an event. Each part of it costs time and memory
MESSAGE, REPLY, INTERRUPTED = "message", "reply", "interrupted"
ASKED, SAID = "USER_INPUT", "PLANNER_RESPONSE"
OPEN, CLOSE = "<USER_REQUEST>", "</USER_REQUEST>"


def require(ok):
    if not ok:
        raise ValueError("Invalid local capture configuration")


def regular(path):
    info = path.lstat()
    require(path.resolve() == path and stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and check_owner(path))
    return path


def entry(command):
    return {event: [{"type": "command", "command": command, "timeout": 10}] for event in ("PreInvocation", "Stop")}


def same(found, command):
    """Is this our entry? The app knows a switch "enabled" for each one."""
    return isinstance(found, dict) and {k: v for k, v in found.items() if k != "enabled"} == entry(command)


def ours(command):
    """Our entry as it stands between the braces of the file."""
    return json.dumps({NAME: entry(command)}, indent=2, ensure_ascii=False)[1:-2].encode()


def unchanged(old, content):
    """Does the file say this already, in bytes that every app can read? Then it also keeps its layout."""
    return old is not None and json.detect_encoding(old) == "utf-8" and json.loads(old) == content


def settings(path, new, previous):
    """The file before and after our entry goes in (new) or out. None stands for no file.

    Everything else keeps its bytes, unless somebody has written the file anew with our entry in
    it. Then the content stays and the layout changes.
    """
    require(not path.parent.is_symlink() and not path.is_symlink())
    if path.parent.exists():
        require(path.parent.is_dir() and check_owner(path.parent))
    old = regular(path).read_bytes() if path.exists() else None
    require(old is None or not new or os.access(path, os.W_OK))
    text = NEW if old is None else old
    hooks = json.loads(text, object_pairs_hook=_unique)
    require(isinstance(hooks, dict))
    found = hooks.pop(NAME, None)
    require("--receive-hook" not in json.dumps(hooks))
    comma = b"," if hooks else b""
    if found is not None:
        require(previous and same(found, previous))
        mine = next((part for part in (ours(previous) + comma, b"," + ours(previous)) if part in text), None)
        if mine:
            text = text.replace(mine, b"", 1)
        else:
            text = (json.dumps(hooks, indent=2, ensure_ascii=False) + "\n").encode() if hooks else NEW
    if new:
        inside = text.index(b"{") + 1
        text = text[:inside] + ours(new) + comma + text[inside:]
        hooks[NAME] = entry(new)
    require(json.loads(text) == hooks)
    if unchanged(old, hooks):
        text = old
    return old, None if text == NEW else text


def discard(path, old):
    """Remove the file that we made, and its folder if nothing else is in it."""
    require(regular(path).read_bytes() == old)
    locked = os.name == "nt" and not path.stat().st_mode & stat.S_IWRITE
    if locked:
        path.chmod(stat.S_IWRITE)       # Windows does not delete a read-only file
    try:
        path.unlink()
    except OSError:
        if locked:
            path.chmod(stat.S_IREAD)
        raise
    with suppress(OSError):
        path.parent.rmdir()


def installed(path, command):
    if not path.exists():
        return False
    hooks = json.loads(regular(path).read_bytes(), object_pairs_hook=_unique)
    require(isinstance(hooks, dict))
    return same(hooks.get(NAME), command) and hooks[NAME].get("enabled") is not False


def happened(event):
    """What a native event means for the chat of a person: MESSAGE, REPLY, INTERRUPTED or None."""
    if event.get("rootConversationId") not in (None, event.get("conversationId")):
        return None  # a subagent
    if event.get("hookEventName") == "PreInvocation" and event.get("invocationNum") == 0:
        return MESSAGE  # one message can take many calls, and each message counts them from 0
    if event.get("hookEventName") != "Stop":
        return None
    finished = event.get("terminationReason") == "NO_TOOL_CALL"
    return REPLY if finished and not event.get("error") and not event.get("continuationActive") else INTERRUPTED


def first_step(event):
    """Where an exchange begins: its message, or the step before a message that waited."""
    steps = event.get("initialNumSteps")
    return steps - 1 if type(steps) is int and steps > 0 else None


def workspaces(event):
    """The folders of the chat. The pin in the hook command tells which one is meant."""
    names, folders = event.get("workspacePaths"), []
    for name in names[:100] if isinstance(names, list) else []:
        with suppress(ValueError, OSError, RuntimeError):
            if usable(name) and Path(name).is_absolute():
                folders.append(Path(name).resolve())
    return folders


def usable(name):
    return isinstance(name, str) and 0 < len(name) <= LONGEST and "\0" not in name


def dialogue(event, first, latest=None, answered=None, others=None):
    """([(step, time, message), ...], reply) of the answer that ends with this Stop, or None without usable words.

    first is the first_step of the PreInvocation that opened the exchange, latest that of its newest message.
    others gets the messages around the exchange since the reply before it, which came at the time answered.
    Their events were lost, or came while the folder was off. The agent knows them all the same.
    """
    try:
        return read(transcript(event), first, latest, answered, others)
    except (OSError, ValueError, RuntimeError):  # RuntimeError: links in a circle, endless nesting
        return None


def transcript(event):
    """The ordinary file of this chat below ~/.gemini. Only the full one is sure to hold long texts."""
    path = Path(str(event.get("transcriptPath")))
    full = path.with_name("transcript_full.jsonl")
    path = regular((full if full.exists() else path).resolve(strict=True))
    parts = path.relative_to((Path.home() / ".gemini").resolve()).parts[:-1]
    require(("brain", event.get("conversationId")) in zip(parts, parts[1:]))
    return path


def read(path, first, latest=None, answered=None, others=None):
    """Go back from the end to where the exchange began, or for others to the reply before it.

    With one damaged step on the way nothing counts.
    """
    require(type(first) is int)
    with path.open("rb") as file:
        size = file.seek(0, 2)
        file.seek(max(0, size - LIMIT))
        lines = file.read(LIMIT).split(b"\n")[:-1]  # a line without its end is still being written
    steps, begin = {}, None
    for line in reversed(lines if size <= LIMIT else lines[1:]):
        step = json.loads(line)
        require(isinstance(step, dict) and type(step.get("step_index")) is int)
        number, talk = step["step_index"], step.get("type") in (ASKED, SAID)
        steps.setdefault(number, step if talk else {})  # a number that came again: the later line counts
        if begin is None and talk and number <= first:  # not at any step, the app can put its own behind the message
            begin = number
        # Half of an answer that was stopped looks like a whole one. Only the time tells which one was the reply.
        if begin is not None and (others is None or answered and step.get("type") == SAID
                                  and moment(step) <= datetime.fromisoformat(answered)):
            break
    else:
        require(size <= LIMIT)
    begin = first if begin is None else begin
    said = [n for n, step in steps.items() if step.get("type") == SAID and n >= begin]
    # An answer ends with a response that calls no tool. Without it the end is not in the file yet.
    require(said and steps[said[0]].get("status") == "DONE" and not steps[said[0]].get("tool_calls"))
    last = next((n for n in said if words(steps[n]).strip()), None)
    require(last is not None and (latest is None or last > latest))  # else it is half of the answer before
    asked = [(n, *message(steps[n])) for n in sorted(steps) if steps[n].get("type") == ASKED and begin <= n < last]
    require(asked)
    if others is not None:
        behind = list(steps)[:list(steps).index(last)]  # a higher number further up was taken back by the person
        others += [(n, *message(steps[n])) for n in steps if steps[n].get("type") == ASKED and (n < begin or n in behind)]
    return asked, words(steps[last])


def words(step):
    """The text of a step, never its thinking. A text that the app has cut is refused."""
    text = step.get("content") or ""
    require(isinstance(text, str) and "content" not in str(step.get("truncated_fields")).lower())
    return text


def moment(step):
    time = datetime.fromisoformat(str(step.get("created_at")))
    require(time.tzinfo)
    return time


def message(step):
    """The time of a message and what the person typed. The app adds blocks of its own behind it."""
    time, text = str(step.get("created_at")), words(step)
    begin, end = text.find(OPEN), text.rfind(CLOSE)
    require(0 <= begin < end and moment(step))
    return time, text[begin + len(OPEN):end].removeprefix("\n").removesuffix("\n")
