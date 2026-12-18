# Install or update Project Monitor Capture

Use this guide when the user asks to set up note capture in a research project. Reading this file alone does not authorize installation. For work on the helper itself, see [maintenance](README.md#requirements-and-maintenance). Keep research notes out of the helper repository.

Read the [README](README.md) before setup. Identify whether the user is working on a [research computer](README.md#research-computer) or the [host](README.md#host-computer). The steps below apply to research projects only. On the host, use the separate Project Monitor checkout and follow its `HOST_RECEIVER.md`. Do not initialize capture in either software checkout. Neither role requires cloning the inbox or digest repositories.

## 1. Identify the destination and existing tools

Use the research folder the user opened or named. If only the helper repository is open and no research folder was specified, ask for the destination. Read the destination's own project instructions. Check for a prior installation before changing anything. Avoid folders under automatic sync because the notes are plaintext.

From the research root, set `PROJECT="$PWD"` and `HELPER="$HOME/research-note-capture"`. These are separate folders. Keep the shared checkout outside every research repository. Use a different checkout path if the user already has one. The examples use a POSIX shell. Keep these variables set for the following steps. In a Git project, compare the remote names, HEAD if present and staged file list before and after installation. Do not print remote URLs containing credentials.

**Reuse a working Python environment.** Check an existing trusted project interpreter, active virtualenv or Conda environment, then system Python. Examples include `.venv/bin/python`, `venv/bin/python`, `$VIRTUAL_ENV/bin/python`, `$CONDA_PREFIX/bin/python` and `python3`. Check only paths that exist. Do not source activation scripts, scan personal directories or print environment variables. If a candidate fails, try the next one.

Set `PY` to each candidate in turn. Keep the successful interpreter path, including any virtualenv symlink. This example checks the Python on PATH.

```sh
PY="$(command -v python3)"
"$PY" -I -B - <<'PYTHON'
import os, re, shutil, sqlite3, subprocess, sys
from zoneinfo import ZoneInfo
if sys.version_info < (3, 9):
    raise SystemExit("Requires Python 3.9+")
with sqlite3.connect(":memory:") as db:
    db.execute("SELECT 1").fetchone()
zone = ZoneInfo("America/Indiana/Indianapolis")
git = shutil.which("git", path=os.defpath) or shutil.which("git")
if not git:
    raise SystemExit("Missing Git")
version = subprocess.check_output([git, "--version"], text=True, timeout=10).strip()
match = re.search(r"git version (\d+)\.(\d+)", version)
if not match or tuple(map(int, match.groups())) < (2, 28):
    raise SystemExit("Requires Git 2.28+")
print(sys.executable, sys.version.split()[0], "SQLite", sqlite3.sqlite_version, zone, git, version)
PYTHON
```

The helper uses the standard library, SQLite, time zone data and Git. A passing check needs no pip install or new environment. If every candidate fails, report the specific missing component. Check for an existing Python with working time zone data before proposing `tzdata`. Get approval before installing software or changing environments.

## 2. Get the helper source

The helper repository is public. No GitHub sign-in or token is required for installation. If `$HELPER` is absent, clone the public repository once. If it exists, verify its origin and use the existing checkout. Do not replace other directories, modify the research project's remotes, or request a token in chat.

```sh
git clone --branch main https://github.com/xrguin/research-note-capture.git "$HELPER"
```

Check that the checkout belongs to `xrguin/research-note-capture` and is on a clean `main` branch. Read its README and installer. The install script reads a fixed set of source files directly. No ZIP, package build or administrator access is needed.

## 3. Preview, install and verify

For a new mixed Claude Code and Codex installation, include --claude on the preview and install commands to add the project-local rule. For a new installation, run these commands from the research folder. Run each step only if the previous one succeeds. Confirm the preview names the intended project. Replace `Study1` with the user's preferred short local label if supplied.

```sh
cd "$PROJECT"
"$PY" -I -B "$HELPER/install_capture.py"
"$PY" -I -B "$HELPER/install_capture.py" --install --project Study1
"$PY" -I -B .project-monitor/codex_note.py status
```

Expect **Ready for offline notes**. The installer appends a marked block to the project's `AGENTS.md` or existing `AGENTS.override.md`. Preserve the other instructions. In a Git project, confirm `git check-ignore -v -- .project-monitor/.research-notes/publisher.sqlite` succeeds and that `git ls-files -- .project-monitor/` returns no tracked files. Do not stage or commit project files.

If `.project-monitor/` already exists, check status and report it. Never initialize over an existing workspace, resume a pause, remove local changes or move note storage. Test capture only in disposable folders using `"$PY" -I -B "$HELPER/test_capture_install.py" -v`. Do not add a test note to a real research project.

## 4. Update only when requested

Use the same interpreter and verify the shared checkout is clean and on the expected branch. For an approved online update, pull once per machine. Run the preview in each requested project. Check the proposed file list before applying. With an offline ZIP, skip Git and substitute the path to the new ZIP for the installer script. Keep the same project path and registration.

```sh
git -C "$HELPER" pull --ff-only origin main
"$PY" -I -B "$HELPER/install_capture.py" --preview-update
"$PY" -I -B "$HELPER/install_capture.py" --update
"$PY" -I -B .project-monitor/codex_note.py status --summary
```

Only known, intact managed blocks can migrate. Stop on a conflict or edited helper. Keep surrounding project instructions and staged work intact. Compare the offline sender counts and registration before and after for an already registered project. Do not unregister, re-register, resume a pause, pair, sync settings or send. For mixed Claude Code and Codex projects include --claude on both preview and update when requested. It adds .claude/rules/project-monitor.md without changing CLAUDE.md. Existing conversations should reload the rules once. New primary agents should use --auto-chat claude or --auto-chat codex. Do not inspect session IDs. See [the two-chat check](README.md#two-conversations-in-one-project). Use only `--check` for a requested validation in an ongoing project.

### Optional local conversation capture

Use [native hooks](README.md#optional-native-hooks) only on explicit consent for plaintext recording of future questions and final replies in this research project. Approval for structured notes or sharing alone does not cover this. Preview first. Restrict to the selected client with `--hook-client` if appropriate. Preserve unrelated client settings. Leave hook trust to the user in each client. Never authorize a hook for them. Verify with `--hooks status` and report counts only. Do not print `--hooks latest` unless the user has asked to see that private content. Do not import prior conversation histories or share this database. Only the researcher may approve an individual exchange in a private terminal. Never automate an approval or use the review command to read conversation text. See [review one exchange](README.md#review-one-exchange). Use `--hooks disable` to stop local hook capture only.

## 5. Register projects only on request

Capture and updates work offline without a sender. Use one shared checkout per local login. Register only the folders the user identified. Never scan for other projects. Use a distinct, non-sensitive project ID for each folder. The ID will appear in the private inbox path. Avoid real names.

For a new project with explicit registration approval, replace the install line in step 3 with the first command below. For an existing installation use the second command alone from that project's root. For either command, append `--include-discussion` **only if the user has approved including questions and short idea summaries** for that project. This applies to investigations started after registration. Never copy a chat transcript.

```sh
"$PY" -I -B "$HELPER/install_capture.py" --install --register-sender StudyA
"$PY" -I -B "$HELPER/install_capture.py" --register-sender StudyA
```

Verify all local registrations with `"$PY" -I -B "$HELPER/install_capture.py" --sender-status`. Review the project IDs, counts and discussion settings. This performs no delivery. Use `--unregister-sender` only for an explicit request to remove the registration. It leaves local notes and previous remote revisions in place.

### Stop sharing in this folder

When the user says “stop sharing” or “close the broadcast”, run the shared installer with `--stop-sharing` from this exact project root. Verify `--sharing-status` reports the intended project and `sharing_stopped` true. If the helper is busy, retry after the current pass finishes. Never claim success on an error. Keep the registration, notes, pairing, timers and other projects intact. If the user also requests a recording pause, follow [Pause and resume](README.md#pause-and-resume) and check `recording_paused` too.

Resume only on explicit user request. Use `--resume-sharing` alone first. If pending changes require approval, report just their count and keep sharing stopped until the user approves including those changes. Only then use `--resume-sharing --include-pending`. Verify the resulting local switch. No stop or resume request by itself authorizes a manual upload, website change, re-registration or timer change.

Registration does not authorize `--send`. That separate command affects **every registered project** for the login. See [sender scope and limits](README.md#one-sender-for-several-projects). Do not provision an inbox destination, create credentials, schedule tasks, upload notes or change access during setup. Never publish notes or private settings in the public software repository. Test delivery only via `"$PY" -I -B "$HELPER/test_sender.py" -v`, which uses temporary projects and a mock inbox.

## 6. Verify the active agent and hand off

Check the [agent instructions](README.md#which-agents-can-capture-notes) for the active tool. The research project needs a rule in its own context. A README in this shared checkout will not load there on its own. Use one primary agent per investigation. For Claude Code, verify the effective instruction files, especially if a Claude-specific file exists. For Antigravity, open the exact research root and check the workspace rules. For either tool, check for an override-only or older Codex-specific capture block. If the rule is missing, report the specific file and proposed addition from the README. Modify a native instruction file only when the user requests that change. Do not replace other rules, import unrelated instructions without review, change global settings or bypass project restrictions.

If the user requests host enrollment IDs, run the [read-only lookup](README.md#enrollment-ids) for the requested project only, using the selected interpreter. Do not send the IDs or read note text. If already registered, check the ID and discussion setting. Stop on any unexpected mismatch. Never unregister automatically to change modes.

Report the selected interpreter, dependency checks, installation status and changed instruction file. Distinguish CLI readiness from verification in an actual agent session. Ask the user to start a fresh conversation in the research folder. Approved hooks are the primary chat record. Confirm enabled clients with counts only. Ordinary discussion requires no structured note. The agent there should follow the installed `.project-monitor/DRAFTING_RULE.md` at meaningful research milestones. Keep all notes local. Installation does not authorize remote review, host transfer, publishing, messages or scheduling.

## Optional HTTPS pairing

For a relay deployment see [HTTPS delivery](README.md#https-delivery). Use the shared checkout. Keep pairing separate from registration. Only the researcher enters the code at the terminal. Do not request codes or credentials in chat. The settings command contacts the relay. The send command covers all due projects. Each needs separate approval. Never run direct GitHub delivery as a fallback. Web preferences cannot authorize reading chat histories or installing a background job.

Use the [optional desktop timer](README.md#optional-five-minute-desktop-timer) only when the user authorizes ongoing sends for a specific folder. Dashboard Setup can start delivery before the first upload or host import. Check the exact origin and all three enrollment IDs. Never schedule the all-project command. Installing or updating the capture helper alone leaves automation off.

## Dashboard registration and optional automatic conversations

Use the same dashboard **Setup** prompt for new and existing folders. Only when the researcher explicitly authorizes discussion for new investigations including upgrading an existing basic-only registration, append `--setup-future-discussion PROJECT_ID` to `--connect-project HTTPS_ORIGIN`. Verify the exact registered root, ID, paired origin, `--sharing-status` and `--sender-status`. Stop for a mismatch, local pause or sharing stop. This permission applies only to new investigations. Keep existing IDs, pairing, receipts, pending work, intervals and settings. Confirm the changed discussion status before following chat settings. Never infer permission from installation, an older Setup prompt, a website switch or this guide. Never unregister to upgrade.

With that explicit Setup request, no separate terminal approval for discussion is needed. Use the existing [private terminal alternative](README.md#allow-discussion-in-an-existing-basic-only-folder) if the researcher wants discussion permission alone. Never simulate a terminal or enter `ALLOW` for them. If interrupted, resolve the issue and retry the same authorized Setup. Do not request a pairing code or a keyring item in chat.

When asked to connect the current project, follow [connect a project](README.md#connect-a-project-to-the-dashboard). Reuse the exact existing folder registration. For a new folder, confirm a unique non-sensitive ID. When the Setup prompt explicitly grants administrators control of summary detail, use that approval for local discussion permission and ask only for the missing ID. Otherwise obtain explicit approval before including discussion. Confirm the intended HTTPS origin and permission to share registration metadata before using `--connect-project`. If the setup request explicitly authorizes those steps, proceed. Paired computers need no new credentials. On a new login, guide the user through the terminal and **Pair computer** on the site. Never approve pairing for them. Plain registration leaves the timer and upload choices unchanged.

When the user's Setup prompt explicitly authorizes hourly summaries and joining this folder to the existing sender, use `--connect-project HTTPS_ORIGIN --join-timer` in that folder. Share only the named registration and start flag by default. If the Setup prompt explicitly authorizes GitHub matching, append `--match-github` to that same command. Let the helper handle unsupported origins. Never print a remote URL, derive an ID from it, group folders or change permissions based on a match. This enrolls it for future checks without changing timer units. The current dashboard starts a new route with hourly basic summaries and actual chats off. Local discussion permission allows a later change in Projects. A plain connection or timer request keeps any existing local restriction. Existing web choices remain intact. Existing pending changes can be delivered on the next eligible pass, so confirm their inclusion before first joining a folder with pending items. Report the registration and interval separately from whether the timer actually runs from this checkout. Do not change the timer scope of unrelated folders, create a timer, authorize actual chats, or run a manual send on the basis of this option alone.

If requested, guide the researcher through [automatic conversation uploads](README.md#automatic-conversation-uploads). You may check counts with `--auto-archive status`. Only an explicit Setup request consenting to automatic sharing of future prompts and replies with dashboard administrators allows --follow-chat-settings for the named paired origin, exact folder ID and approved clients. Verify status and report whether synchronized. Otherwise leave enablement in a private terminal and the AUTO decision to the researcher. Never simulate a TTY, enter AUTO or SHARE, export history or echo private text. Never send manually as part of Setup. Only the explicit sender installation instruction below permits starting the timer. Preserve the previously active timer when updating a clean helper. Treat a new folder independently.


## Automatic sender during dashboard Setup

When the researcher authorizes installing and enabling the sender through Setup, use the paired system Python from the exact research root. Run the approved connection command with all three options `--join-timer --setup-future-discussion PROJECT_ID --ensure-sender` from the source checkout. Keep `--match-github` only when authorized. This creates or verifies one five-minute Linux user timer. New and already connected folders follow the same procedure. No prior upload, separate timer command or host import is required. The first scheduled pass can deliver eligible pending work.

Verify the timer is enabled and active, targets the expected checkout and has a next run. For a new timer, check the service result after the first run. If it has not run yet, report that separately. A settings check alone cannot verify the timer or a delivery. Report any failed step without changing other timers, editing units, granting trust, forcing a send, changing permissions or resetting registration. Never schedule an unscoped send or use a different scheduler.

## New conversations only

Use future hook events. Never scan Claude Code or Codex transcript files, import prior conversations or replay old recordings. Do not record agent notifications, task boards or tool messages as milestones. Existing automatic queues continue to use their original authorization and receipts.

## Optional figures and references

The researcher alone reviews an already verified chat and explicitly selects an optional PNG and public references in a private terminal. See [optional figure and references](README.md#optional-figure-and-references). Never run interactive attachment approval for them, select files from chat text, scan folders or type ATTACH. Use `--attach-to-chat status` for counts only. Check for a pending attachment before uninstalling. An update does not authorize any new sharing.
