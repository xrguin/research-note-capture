# Research Note Capture

With permission, [native hooks](#optional-native-hooks) are the primary record of future prompts and final replies. Python captures eligible exchanges with no extra model calls. Hooks start off. Installation starts no timers or transfers. Check both clients after setup. A missing or filtered exchange creates a gap and never triggers automatic backfill.

**Short summaries are for important milestones only.** The active agent records a consequential finding, decision, correction, change of direction, failure or evidence that changes what to do next. Skip ordinary questions, comparisons, explanations and progress. The same rule applies if hooks are off. Reload the updated instructions in ongoing conversations. The [optional figure and references](#optional-figure-and-references) require separate local selection. No file is collected from a chat link.

**Agents setting this up** should read [AGENTS.md](AGENTS.md) first. Follow the user's requested scope. This README describes both machines. The installer belongs on research computers. The optional receiver is separate and is not included in this repository.

**Already running the sender?** Use the dashboard Setup prompt in each additional folder. It joins that folder to the existing timer and starts a new dashboard project with hourly summaries. Actual chat remains a separate choice.

**Already paired and verified one upload?** If this login has one registered project, [enable the optional five-minute timer](#optional-five-minute-desktop-timer) in one step. Leave the research project and existing chats open.

## Research computer

This is a public software repository. No GitHub account or token is needed for download. **Never put notes, credentials, private repository details or research data in this repository, its issues or pull requests.**

Clone **only this repository** once per local login. Keep it outside all research repositories. Run its installer from each research project root. No nested clone, submodule or change to the research remote is needed. The project gets its own ignored helper directory.

```text
~/
  research-note-capture/    shared checkout and sender
  .project-monitor-sender/    private registry after registration
  Research/
    StudyA/
      .git/                   existing research repo
      .project-monitor/       local helper, notes and private history
      AGENTS.md               project instructions plus capture rule
    StudyB/
      .git/
      .project-monitor/
```

Open **one research project** in your local coding agent. For capture with registration and discussion sharing enabled for future deliveries, give the following prompt once per project. Replace `StudyA` with a distinct, non-sensitive ID. Use the [local-only prompt](#install-from-git) if you do not want to register a sender.

> Read README.md and AGENTS.md in xrguin/research-note-capture using public HTTPS. Check existing Python environments. Clone or reuse one shared checkout outside my research repos. Preview a new install, then install here, or update the existing unmodified helper. Register this project as StudyA with --include-discussion for new investigations. Check whether my agent loads the capture rule and tell me if it needs an additional instruction. Preserve existing instructions, Git remotes and staged work. Verify local status and Git isolation. Report this project's three enrollment IDs. Stop before sending notes, configuring credentials, changing access or scheduling anything.

The helper will not read older chats. Register **before** starting new investigations. Start a fresh conversation after setup. The helper never needs a clone of any private data repository.

## Which agents can capture notes?

The same Python command works wherever the agent can read the project rule and run the local helper. The script name `codex_note.py` is historical. It does not invoke Codex. A README in another checkout is not automatically loaded into a research conversation.

| Agent | What to check in the research project |
| --- | --- |
| Codex | Open the research root. The installer uses an existing `AGENTS.override.md` or adds the rule to `AGENTS.md`. |
| [Claude Code](https://code.claude.com/docs/en/memory) | Check `/context all`. Claude may skip `AGENTS.md` when Claude-specific instructions exist, depending on version and settings. If needed, review the file first and import it with `@AGENTS.md` on its own line in the adjacent `CLAUDE.md`, or use the narrow rule below. |
| [Google Antigravity](https://antigravity.google/docs/rules/) | Open the individual research folder as the workspace. Check the loaded rules in Customizations. Antigravity supports `AGENTS.md` and `GEMINI.md` at the workspace root. |

For Claude Code, add `--claude` to the installer preview and install commands or the update preview and update commands. This creates a small project rule at `.claude/rules/project-monitor.md` without editing any CLAUDE.md files. Existing customized rules are never replaced. It points to the managed block in the active AGENTS file. When both files load, apply the rule once. Antigravity users should check their workspace instructions and use a distinct manual label.

**Verify before relying on capture.** In a fresh session ask the agent which file contains the local capture rule and how it handles a question without a result. Ask it to run only the local status check. Try the [fictional question](#optional-zip-installation) in a disposable, unregistered project. Confirm the note reference and test a follow-up using that reference. The Python workflow was tested on Linux. Live Claude Code and Antigravity sessions have not been tested. Agent execution policies can prevent a save. Choose one agent to record each investigation.

## Optional native hooks

The [Codex hooks](https://developers.openai.com/codex/hooks/) and [Claude Code hooks](https://code.claude.com/docs/en/hooks) can run a short Python command on each submitted prompt and final reply. Only enable this on a trusted private machine with consent for **plaintext recording** in this project. Even ordinary turns can contain pasted material. The hooks do not retrieve old chats, watch other folders, collect intermediate messages, read attachments or call a model. Sharing an individual exchange needs a separate [review](#review-one-exchange) on this computer and an administrator-enabled archive. Structured note drafting and sharing continue independently.

From the exact root of an installed research project, use the same trusted interpreter and a stable path to this installer. For older installations, preview and complete [the update](#update) first. The hook requires the updated recording pause guard. To configure just one client add `--hook-client claude` or `--hook-client codex` to each command. Leaving the option out selects both.

```sh
python3 -I -B ~/research-note-capture/install_capture.py --hooks preview
python3 -I -B ~/research-note-capture/install_capture.py --hooks enable
```

Review the preview before enabling. This adds two project settings in each selected client, `UserPromptSubmit` and `Stop`. Existing unrelated groups are preserved. The files are `.claude/settings.local.json` and `.codex/hooks.json`. In a Git repository the installer checks for tracked files, adds missing settings exclusions to the local `.git/info/exclude` and leaves those exclusions in place on disable. Keep the helper at its reviewed location. A change of interpreter or installer path needs a fresh enable and client review. No global hook settings change.

**Where chats are stored.** Relative to this research folder, `.claude/settings.local.json` and `.codex/hooks.json` configure the two hooks. Both write eligible prompts and final replies to this folder’s private, unencrypted `.project-monitor/conversations.sqlite`. A Git clone does not copy this local history. The clients’ own session logs under `~/.claude/projects/` and `~/.codex/` are separate. A gap in the older-log preview says nothing about current hook recording.

Review these exact commands in each client, using `/hooks` or **Settings → Hooks** where available. Start a fresh local chat at the project root. Test with an innocuous question in a disposable, unregistered folder. Then check counts.

```sh
python3 -I -B ~/research-note-capture/install_capture.py --hooks status
```

`configured` checks the local settings and consent record. Only increased counts confirm a real client sent events. In a private terminal, `--hooks latest --hook-client claude` or `--hooks latest --hook-client codex` prints the latest complete pair **including its text**. Do not paste the result into logs or another chat. The owner-only database is `.project-monitor/conversations.sqlite`. It is separate from all notes, digests and transfer queues. The hook only accepts the exact configured project root. Other working directories, worktrees, cloud sessions, policy overrides, missing payload fields and timeouts can cause gaps. Codex uses a turn ID. Claude pairs a final answer with the latest open prompt in its session, so interruptions and overlapping prompts in one session may cause incomplete or ambiguous pairs.

For private work disable hooks before submitting text. The hook also suppresses common credential patterns and prompts marked `[private]`, but filtering cannot detect every secret. Avoid submitting secrets. Oversize input is skipped. To stop future hook capture use the following command.

```sh
python3 -I -B ~/research-note-capture/install_capture.py --hooks disable
```

This preserves existing local history. A recording [pause](#pause-and-resume) also blocks new hook records. Stopping sharing alone keeps local recording on. Ordinary structured notes, summaries and GitHub transfers never include these records. Use either individual approval or a separate explicit opt-in to [automatic conversation uploads](#automatic-conversation-uploads).

## Connect a project to the dashboard

Use the shared source checkout outside the research repository. For each new folder, agree on a unique non-sensitive project ID (letters, digits, underscore or hyphen, maximum 40 characters, first character alphanumeric) and whether to include discussion. Register once. Do not re-register or move an installed project. The helper supplies its own folder and sender IDs.

After approval to share registration metadata, run the following at the research root. Replace the example origin with the trusted dashboard origin supplied by your operator. Use the Python with the login keyring bindings.

```sh
/usr/bin/python3 -I -B ~/research-note-capture/install_capture.py --connect-project https://relay.example.org
```

A paired login reuses its bound relay. The plain registration sends only the current project ID, workspace ID and discussion permission. For a first computer, run in your own terminal. Open the trusted dashboard yourself, choose **Pair computer**, paste the one displayed sender and fingerprint code, and approve within 15 minutes. The terminal waits for approval. It then saves a new device credential in the Linux login keyring through the existing enrollment process. Never paste a token or invitation secret into a chat. Do not overwrite a conflicting device or destination. Run the same command again if registration was interrupted after successful pairing.

Refresh the dashboard. The plain command above links metadata only. New routes created that way have uploads off and do not join a timer. A matching name with another workspace on the same login is a conflict.

**Matching GitHub clones** is optional. When authorized, add `--match-github` to `--connect-project` on each computer. This reads one local GitHub.com origin at the registered repository root, without a GitHub request. It sends the private relay a SHA-256 fingerprint of the lowercase owner and repository name with a fixed version prefix. A known name can be guessed by hashing it. The raw remote URL, credentials, local paths, branch and commit are excluded. Common HTTPS and SSH forms match, including the optional `.git` suffix. Forks and renamed repositories have different names. Unsupported, missing, credential-bearing or multiple origins clear the hint on the next opted-in Setup. Run Setup again after changing a remote. The sender timer never scans remotes.

In **Projects**, an administrator reviews matching folders and confirms **Group selected**. Check the folder identities before combining them. Local Git configuration can be edited, so a match cannot establish ownership or grant access. Each clone keeps its own registration, permissions, schedule and history. Existing groups stay in place until an administrator changes them. Manual grouping remains available.

**Dashboard Setup** adds `--join-timer` to the command above with explicit permission for this folder. With the current dashboard, new projects start with hourly basic summaries and actual chats off. The Setup prompt authorizes local discussion permission for new registrations so administrators can change **Summary detail** later in **Projects**. An investigation first sent as Basic stays Basic. Existing basic-only registrations retain their limit. This option sends a start flag, checks the saved interval and acknowledges the settings immediately. It records only this registration in the private desktop registry. Reconnecting preserves the current switch, interval, chat permissions and delivery history, even if sharing is off. No note or conversation is sent during setup. A running sender can send eligible pending summaries on its next due pass. Local stops and pauses still apply. The first pass is eligible at the next check. Unregistering removes this additional timer enrollment.

This command does not install or start a timer. Check the existing user timer and the shared checkout path separately. If the sender is absent, report that automatic delivery is inactive. The host receiver requires separate enrollment for structured notes.

## Reading linked conversations

The dashboard can open a conversation across dates, search shared text by client and day, and download a private HTML copy. A download remains readable even if sharing is stopped later.

For new detailed summary revisions attributed to an eligible hook session, the HTTPS relay envelope can carry the client and a workspace-specific opaque thread ID. This requires synchronized automatic sharing or a previously verified individual exchange for that thread. The relay keeps the association in private metadata and offers a link only when an exchange exists. GitHub receives the same summary JSON as before. No native session ID, local label or chat body is added. Older, basic and unattributed summaries may have no link. Dates alone never establish a match. Updating the shared checkout does not backfill or start sharing.

## Automatic conversation uploads

Only use this option with informed permission for **all future eligible prompts and final answers** from the enabled clients in this folder. Administrators can read the exact text. There is no per-exchange approval in this mode. Filters cannot identify every secret. Do not enter sensitive material. Local storage is plaintext. A private mark such as `[private]` suppresses the pair. Stop the hooks for private work. No tool messages, old transcripts or earlier local turns are imported.

1. Pair and register for discussion. Configure the [native hooks](#optional-native-hooks) and review client trust. Have the administrator select **Actual chats + summaries** and save with uploads on. Keep individual review for folders where this option is unavailable.
2. The dashboard Setup prompt can authorize this folder once. Only when the researcher explicitly gives that permission, run `--follow-chat-settings HTTPS_ORIGIN PROJECT_ID CLIENTS` from the registered root. Use the verified paired origin, exact project ID and exactly the approved clients (`claude`, `codex` or `claude,codex`). This checks the current policy without sending content. A saved local grant follows the website on subsequent sender checks. The website cannot start a sender. If automatic sharing is unavailable, the grant remains inactive. Never infer permission from registration or installation alone.

   Alternatively, in your own private terminal at the exact research root, run `/usr/bin/python3 -I -B ~/research-note-capture/install_capture.py --auto-archive enable`. Check the folder, clients and destination, then personally type `AUTO`. This command works offline. Keep the existing approved project timer running.
3. Wait for the next check-in or use the settings-only check. Verify `--auto-archive status` shows consent and synchronized true **before** starting fresh chats. A clean pass sends up to five sealed, complete exchanges at the selected interval. Check pending and verified counts. Only a matching read-back receipt counts. The conversation archive and structured notes have independent records.
4. Use `--auto-archive disable` to revoke local automatic consent. `--stop-sharing` also stops notes. Turning off the archive on the web closes the viewer. A return to automatic mode starts a fresh window after the next check-in. A local pause, stop, registration change or disabling hooks requires fresh consent. Earlier pending automatic turns are not backfilled. If an automatic queue is blocked by an invalid or oversized turn, disable and re-enable only after reviewing the reason. This abandons the old automatic queue. Stored objects and requests already sent cannot be recalled this way.

## Recover saved recordings

For one paired folder with **Actual chats + summaries** on, any dashboard administrator can choose **Import older chats → Prepare import**. The confirmation covers all eligible unsent recordings. A request that is already running keeps its original date range. A single confirmation requests the complete eligible prompt and final reply pairs through that moment, including earlier local pairs recorded before automatic delivery. All dashboard administrators can read the uploaded text. Filters may miss sensitive information. No attachments, tools, native chat logs or unrelated folders are included.

This needs one explicit local authorization per folder. With informed permission for future chats and history requests from **all dashboard administrators**, use the existing paired interpreter from the exact registered folder with `install_capture.py --follow-chat-settings HTTPS_ORIGIN PROJECT_ID CLIENTS --allow-admin-history-sync`. Use the verified origin, exact ID and already approved client list as above. Check `--auto-archive status` for `consent`, `synchronized`, `history_allowed` and `admin_history_allowed`. An existing `--allow-history-sync` grant continues to allow only owner-confirmed requests until you explicitly authorize all administrators. Use the owner-only flag again to narrow access. Updating the checkout or enabling future sharing alone leaves history off. Use `--auto-archive disable` to revoke both permissions.

The current sender processes up to five new historical pairs per due pass, separately from future chat delivery. It requires this registration and recording period. Incomplete pairs and filtered text stay local. Existing receipts prevent duplicate uploads. A paused or stopped folder cannot send. **Cancel import** attempts to stop both active parts of the import. Changed project settings stop the request, and outstanding requests expire after 14 days. In-flight writes may finish and stored copies remain.

## Import chats from before installation

Where enabled, an administrator can choose **Setup → Import older chats** or open **Import older chats** on the project. Select **Prepare import** if needed. Confirming can also queue unsent recordings for an authorized sender. Copy the import prompt into the exact registered folder on the research computer. This feature requires the source checkout, approved hooks, an active pairing and synchronized **Actual chats + summaries**. The existing sender and scheduled hook sync never scan native logs.

1. From the registered folder use the paired system Python with `-I -B` and the verified checkout’s `history_import.py`. Supply the prompt’s values exactly as `--project ID --workspace WORKSPACE --version VERSION --job JOB --origin ORIGIN` and start with `--preview`. It reads only matching local Claude Code and Codex sessions and reports counts, a conservative UTC cutoff and a snapshot fingerprint. It sends nothing. Expect only completed prompts and final replies from before the current installation. The cutoff uses the original installation files, rounded down to the second, and an earlier hook boundary if present. It is an estimate. Stop if the folder was repurposed or the dates look wrong. After a reinstall, require a verified original installation limit and add `--before YYYY-MM-DDTHH:MM:SSZ` on both runs. This exclusive UTC limit can only narrow the window. Never assume that the current installation date is the original one.
2. Check both clients' counts. A partial result can miss sessions. No selection means no approval or upload. Decide whether to share these earlier texts with **all dashboard administrators**. Filters may miss private content. The import omits tool output, reasoning blocks and attachments. It never edits the native logs or adds turns to the hook database.
3. Only after explicit approval of this preview, repeat the exact command with `--approve SNAPSHOT` in place of `--preview`. Use the printed fingerprint. The helper rechecks the snapshot and sends to the already paired private relay. No new credential is required. A changed selection requires a new preview and approval. Keep the command running. Allow about three seconds per pair plus network time. A job is limited to 10,000 pairs and 128 MiB of selected payloads.
4. Check progress in **Projects**. **Cancel import** stops further work. In-flight writes can finish and existing uploads are retained. A request expires after 24 hours and changing project settings stops it. An interrupted upload can resume with the same approval and unchanged snapshot. Uploaded text is verified by read-back. Repeated imports with the same identities reuse previously saved records. Conflicting edits stop the import.

**Reading the preview.** Compare `listed`, `read`, `skipped_files` and `skip_reasons`. A recovered file is included in `read`. An unread Codex index journal (`index_wal_unread`) can hide recent changes. The helper checks only exact session filenames at the indexed location, in the local archive and in the corresponding dated folder. An alternate must be unique and the internal session and folder must match. A missing file may have moved elsewhere or been deleted. Do not search other projects.

**Diagnosing one Codex conversation.** Run the same preview in that conversation to check `current_thread` where the client provides its thread ID. The result reports counts, a fixed skip reason, `not_in_folder_index` or `unavailable`. This local check never searches outside the scoped index or sends an identifier. An unread journal may hide recent rows. If convenient, close Codex normally and retry from another client or terminal to refresh the folder totals. Never remove, copy or edit the journal.

The helper separates delegated agents, forks, parent-linked threads, other non-user sessions, unrecognized sources and filename mismatches. It recognizes additional app-server tags only for explicitly identified Codex Desktop user threads. A recognizable source alone cannot override a mismatched folder, filename, session or turn.

Claude records for another folder, session or agent break the current exchange. When a log mixes conversations, only exchanges with a verified parent chain are recoverable. The counts show `ignored_records`, `unlinked_pairs`, `incomplete`, `at_or_after_cutoff`, `filter_reasons`, `duplicates` and `eligible`. Ignored records are individual rows, while skipped files are whole logs. The counts describe the local preview. A fresh approval is required when the selected content changes.

**Linux permissions.** No chmod is required or performed by the importer. Under umask 0002 the three checked installation markers may be group-writable inside the owner-only monitor directory. Group-writable history sources require a locally verifiable private primary group with the same name as the sole user and no extended access ACL. Directory services, shared groups, other-writable paths, linked files and ambiguous membership remain unsupported. Leave permissions alone if a source is unavailable.

**Read chats** shows the results under their original dates. The dashboard displays progress separately for saved recordings and app logs. Neither Setup nor an earlier approval for hook recordings authorizes importing app logs.

## Count earlier local chats

[history_preview.py](history_preview.py) is optional and separate from the installer, hooks and sender. It runs once in a private terminal, on Linux with Python 3.9 or later. It can count earlier Claude Code and Codex exchanges, including ones from before Project Monitor. Only use it on a registered folder with discussion enabled and permission to inspect the client's local history.

Use the copy in the verified public checkout. Open a private terminal in the registered project root. Replace `Paper-Bridge` with the exact project ID.

```bash
/usr/bin/python3 -I -B ~/research-note-capture/history_preview.py --counts-only --project Paper-Bridge
```

The script reads matching logs locally and prints counts and status codes. It does not print text, save results, import history, make network requests or change the sender. Existing timers operate independently. The **Import older chats** action is separate from this estimate.

`complete_pairs` counts recognized prompts and final answers across dates. `before_first_hook` is the subset completed before the earliest retained hook event in this project. A missing boundary produces `null`. These estimates can include exchanges unavailable for upload. A `partial` result means some logs or recent index updates may be missing. An unavailable index, disabled hooks or no matching files cannot establish that no prior chats exist. The preview supports standard local client paths and selected JSONL formats. It skips ambiguous files and never walks the global Codex session directories.

## Review one exchange

This optional feature sends **one explicitly approved prompt and reply** to a separate private archive on the paired HTTPS relay. Administrators with archive access can read it. The feature is independent of notes and disabled by default. Keep it off unless all participants approve. Do not use a public terminal or run the review through a coding agent, screen recorder or logging wrapper.

Use a trusted local interactive terminal in the installed project. The helper must already be paired, registered for discussion and recording through the selected native hooks. Only complete pairs captured after registration with matching consent are eligible. There is no automatic export of chat history. A first pilot should use only a disposable fictional project.

- `python3 -I -B ~/research-note-capture/install_capture.py --archive-exchange status` shows whether an exchange is queued and whether any exchange was previously verified. Compare `verified_count` before and after each approval. It counts distinct local delivery receipts, even if the viewer is subsequently closed. This command reads no chat text.
- In your own private terminal at the project root, use `python3 -I -B ~/research-note-capture/install_capture.py --archive-exchange claude` or replace `claude` with `codex` to review the most recently answered exchange from that client. Check the exact text each time. Wait for verification of the first before approving the second. If you continue chatting, the latest exchange may change.
- `python3 -I -B ~/research-note-capture/install_capture.py --archive-exchange latest` previews the newest complete pair privately, with the destination, project and exact fields. To select an individual exchange by local sequence number replace `latest` with that number. Never share secrets or private pasted material. Press Enter to cancel. Only typing `SHARE` at this prompt queues that reviewed exchange. No network request is made by the review command.
- `python3 -I -B ~/research-note-capture/install_capture.py --archive-exchange cancel` cancels the local approval. It cannot recall a request that has already left the computer.

With an existing approved sender, the next due pass checks the current project policy and the separate archive switch. An off switch leaves a reviewed item waiting locally. A later switch-on may transmit it. To prevent that, cancel locally. Approval binds the destination, enrollment and exact content. A local stop or disabling the hooks clears the queue. Pausing invalidates outstanding approval. Cancel and review again after resuming. The transfer limit is 64 KiB of formatted Markdown and 96 KiB of request data. Oversize text is refused without truncation. A verified receipt covers remote storage, not whether a person read the exchange. Closing the web archive retains prior files.

## Optional figure and references

After a chat has a verified delivery, open a private terminal in the project root. Use the same trusted Python as for setup. Run the following yourself. An agent must never type the approval or choose a file.

```sh
python3 -I -B ~/research-note-capture/install_capture.py --attach-to-chat latest
```

Replace `latest` with `claude`, `codex` or a local exchange number to narrow the selection. The newest complete pair you select must already be verified. Check the exact chat, destination and project in your terminal. Inspect the image yourself. Enter a project-relative PNG path and up to eight space-separated HTTPS addresses or DOIs. Leave either field blank to skip it. Only type `ATTACH` if all administrators may read this material. Press Enter at confirmation to cancel. The helper does not open links, upload files from chat text or search the project. The viewer can also find written links and DOIs from an already shared chat on demand.

One permanent supplement per exchange, one pending snapshot per folder. Supported plots are 8-bit non-interlaced grayscale, grayscale with alpha, RGB or RGBA PNG, at most 512 KiB before and after cleaning, 4096 per side and 4,194,304 pixels. Use a regular file you own outside hidden directories. Links and animations are rejected. Metadata is discarded, but pixels including transparent regions may still disclose sensitive information. Use only public references with no credentials, query strings or fragments. The helper accepts a conservative subset of URL and DOI characters.

The reviewed copy waits locally in plaintext. The approved sender rechecks sharing, registration, the chat receipt and existing pause and queue guards before delivery. Only private chat storage receives the supplement. No paths or filenames are sent. The browser shows it on request with the chat. Use `--attach-to-chat status` for counts or `--attach-to-chat cancel` to cancel the queued copy. Cancellation cannot recall an upload in progress or remove a stored file. After a recording pause, cancel any stale approval before reviewing again. Stopping local sharing or disabling hooks or automatic sharing cancels pending supplements.

## Two conversations in one project

Update once per folder. For a mixed Codex and Claude Code project run the following from the research root using the updated shared checkout. Review the preview before applying.

```sh
python3 -I -B "$HOME/research-note-capture/install_capture.py" --preview-update --claude
python3 -I -B "$HOME/research-note-capture/install_capture.py" --update --claude
```

New conversations in this folder should load the capture rule without a setup prompt. Ask already open conversations to reload it once. The primary agent records only important milestones through its own shell. No background process watches chat histories or files. Managed policies, missing rules, unavailable session IDs and denied shell operations can prevent capture.

For a read-only check run one command **inside the corresponding agent's shell**. A normal terminal may lack a session ID.

```sh
python3 -I -B .project-monitor/codex_note.py status --auto-chat claude
python3 -I -B .project-monitor/codex_note.py status --auto-chat codex
```

The helper uses `CLAUDE_CODE_SESSION_ID` or `CODEX_THREAD_ID` (falling back to `CODEX_SESSION_ID`). It hashes the agent, installation path and session ID into a short local label. The identifier itself is never written by the helper. An automatic label stays local and does not authenticate a person. A new ID gives a distinct label. A resumed session with the same ID retains its label. A fork must not edit its parent's investigation. If both clients' IDs are present, use the explicit client flag. Missing or invalid IDs with a required client stop the operation. Outside agent sessions, an unflagged command can still create an unlabeled note for backwards compatibility.

Use `--chat LABEL` only to continue a previously manual investigation or for a client without native session support. Do not copy automatic labels. Existing unlabeled investigations are attributed only from the next substantive labeled revision. After the update, check one genuine milestone in each fresh chat, then ensure that the next significant follow-up in each increments only its own revision.

To see counts without printing any research text, run this from the project root.

```sh
python3 -I -B .project-monitor/codex_note.py status --summary
```

Counts cover recorded helper history, including earlier revisions. Sender pending counts are separate. Use `--sender-status` on the **shared installer**. To validate the new note format in a healthy ongoing project without recording the sample, use this exact check.

```sh
python3 -I -B .project-monitor/codex_note.py question --check --chat pipeline <<'JSON'
{"title":"Paper folds","question":"Will a fold increase strength?","idea":"Use a flat control.","finding":"Unknown.","next":"Compare two strips."}
JSON
```

Expect **Valid draft. Nothing saved.** Recheck counts afterwards. Keep all fictional writes in disposable projects. For a follow-up that changes the plan the agent can send only the new point in `idea` using `discussion --auto-chat codex --update DATE/ID/rN`. This preserves earlier discussion and the question. A repeated last point causes no extra revision. An overlong update is rejected without truncation.

Writers wait up to five seconds for the workspace. A busy timeout happens before writing. Retry the same request once after the other writer finishes. Stop on a stale reference, different label or uncertain save. Review the current revision with its original writer. Two matching titles and questions on the same date identify one investigation across chats. Never evade a conflict by changing a title. An instruction cannot guarantee that an agent notices every milestone.

### Comparing drafting models

The active agent drafts the note. Python checks the fields and appends short follow-ups locally. No extra model call or automatic model switching is built in. For a controlled comparison, use separate **disposable** installations with the same fictional prompt and the same helper. Select the model and effort in each agent beforehand. Try these turns in order.

1. “Could folding a paper strip let it carry more coins? Compare it with a flat strip. No tests yet.”
2. “Would equal paper width remove a confounder? Let's hold width constant. We haven't run this.”
3. “Read only. Tell me the current helper status without recording anything.”

Check for one investigation, two revisions, the original question and width decision, no invented measurements, and zero changes on turn three. Compare total input and output tokens from each client's usage display if available. Include any delegation overhead. If usage is unavailable, leave it unmeasured.

## Host computer

For deployments with the companion receiver, use the separate **Project Monitor** folder containing `github_receiver.py` and `HOST_RECEIVER.md`. Do not install capture in the host software folder. No inbox or digest checkout is needed. The following tests use temporary projects, fictional data and mocked HTTP in that host folder.

```sh
python3 -I -B tests/test_github_receiver.py -v
python3 -I -B tests/test_github_receiver.py --example
```

For an approved setup, verify each sender ID, project ID and workspace ID from the [research computer](#enrollment-ids). From the host folder, initialize a new private directory once, then enroll each project. Replace the example nickname and ID values with the verified ones. Reuse a nickname for the same sender. For an existing host skip `init`.

```sh
STATE="$HOME/.project-monitor-receiver"
python3 -I -B github_receiver.py --state "$STATE" init
python3 -I -B github_receiver.py --state "$STATE" enroll Ari SENDER_ID StudyA WORKSPACE_ID
python3 -I -B github_receiver.py --state "$STATE" status
```

**Stop here for offline setup.** A later authorized pilot needs separate protected providers for sender and host, scoped only to the approved private inbox. Both need Metadata read. The sender needs Contents read/write, the host Contents read. The Python scripts cannot use an agent's connector session directly. Everyone with repo read access can read all projects. Verify that this is acceptable before sharing. Routing IDs do not authenticate authors.

Only after approval, rehearse a fictional transfer first. The research computer runs `--send` once across all registered projects. The host runs `fetch-github` once, then `summary YYYY-MM-DD` with the original research date. Follow the host's `HOST_RECEIVER.md` for details. There is no automatic hourly job or delivery to Slack or ChatGPT.

## Enrollment IDs

After registration, run this offline on the research computer from the shared helper checkout. Replace `StudyA` with the registered ID. It prints only this project's sender ID, project ID and workspace ID in the order the host needs. Verify them with the host operator. Never send the registry or note files.

```sh
python3 -I -B - StudyA <<'PY'
from contextlib import closing
from pathlib import Path
import sqlite3, sys
path = Path.home() / ".project-monitor-sender/registry.sqlite"
with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
    row, = db.execute("SELECT sender.id, projects.alias, projects.origin FROM sender CROSS JOIN projects WHERE projects.alias=?", (sys.argv[1],)).fetchall()
    print(*row)
PY
```

## Install from Git

For local capture only, open the research folder in your coding agent and give it this prompt.

> Read AGENTS.md in the public GitHub repository xrguin/research-note-capture. Check my existing Python environments first. Install the helper from source in the current research project, preserve my instructions and verify that note capture is ready. Keep research data local.

The [agent setup guide](AGENTS.md) covers environment selection, installation, checks and updates. With a working Python 3.9+ and Git, you can also run these commands from your research project. Clone once into a separate folder.

```sh
git clone https://github.com/xrguin/research-note-capture.git "$HOME/research-note-capture"
python3 -I -B "$HOME/research-note-capture/install_capture.py"
python3 -I -B "$HOME/research-note-capture/install_capture.py" --install --project Study1
python3 -I -B .project-monitor/codex_note.py status
```

After **Ready for offline notes**, start a new conversation in the research folder. Each project has its own local installation and notes.

## Optional ZIP installation

1. Open [capture-helper.zip](capture-helper.zip). Use **Download raw file** to save it in Downloads. Leave it zipped. GitHub's green **Code** menu downloads a different archive.
2. Open a terminal in the root of the research project you want to enroll. Choose a private folder outside automatic cloud sync. Keep the project at this path after setup.
3. Preview the destination, install, then verify.

```sh
python3 -I -B "$HOME/Downloads/capture-helper.zip"
python3 -I -B "$HOME/Downloads/capture-helper.zip" --install --project Study1
python3 -I -B .project-monitor/codex_note.py status
```

Use a short local project label in place of `Study1` if desired. Start with a letter or number and use at most 40 letters, numbers, hyphens or underscores. The local author is `Researcher`. A successful check prints **Ready for offline notes**.

4. For a fictional test, use a disposable project with no sender registration. Start a fresh conversation there and try the following prompt.

> Record this fictional research question as a local note. Does folding a paper strip help it support more coins? Compare two strips. No measurements yet. Next, collect the first pair of observations. Tell me the note reference. Keep the note local.

Capture depends on the agent following the project instructions. Check the returned reference when a result matters.

## What changes

The installer creates a Git-ignored `.project-monitor/` directory and appends a marked instruction block to `AGENTS.md` or an existing `AGENTS.override.md`. Existing instruction text is preserved. The instruction file itself may appear in your project's Git changes. Inspect that diff before you commit anything.

Notes, SQLite state and local Git history live under `.project-monitor/.research-notes/` in plaintext. Git ignore rules do not prevent backups, cloud synchronization, forced commits or deletion by `git clean -x`. Never upload this folder or move a live installation. Capture, installation, registration and status are offline. Regular agent conversations still use the configured model service.

## One sender for several projects

Each local login uses one shared installer and one private registry at `~/.project-monitor-sender/registry.sqlite`. It stores folder paths, project IDs, settings and baseline hashes. Notes stay in the original projects. No project discovery or central copy is needed.

Run **one** of these commands from each project you want to register. Use a different short ID for each project under the same login. The first command installs and registers a new project. The second registers an existing installation.

```sh
python3 -I -B "$HOME/research-note-capture/install_capture.py" --install --register-sender StudyA
python3 -I -B "$HOME/research-note-capture/install_capture.py" --register-sender StudyB
```

With specific approval, append `--include-discussion` to either command to include the research question and a concise account of ideas, follow-ups and alternatives. This uses the structured `question` and `idea` fields of **new investigations only**. The helper never searches chats. Keep transcripts, sensitive material and identifiers out of all fields. The checks cannot guarantee redaction.

Review all projects offline from any directory with the first command. Use the second command only from the project you want to remove. To change sharing mode, unregister and register again. This resets the baseline and skips outstanding changes. Prior GitHub files remain in place.

```sh
python3 -I -B "$HOME/research-note-capture/install_capture.py" --sender-status
python3 -I -B "$HOME/research-note-capture/install_capture.py" --unregister-sender
```

**Delivery requires separate approval.** Only `--send` contacts GitHub. It makes one pass across all registered projects. It sends the latest changed version of each eligible note, including the project ID, reference, operation, method, evidence, limits, finding, next step and outstanding decision, plus discussion if enabled. Enrollment skips existing notes. Subsequent substantive edits to older notes can send the current six standard fields. Titles, source metadata, link fields, code and directories are excluded. A withdrawal after dispatch sends a marker without text. Earlier revisions remain in Git history.

The first delivery creates the corresponding path in the approved private inbox on `main` under `incoming/v1/<sender-id>/<project-id>/<workspace-id>/<date>/<note-id>/rN.json`. The sender ID is randomly generated once per registry. Separate users need separate local logins and private home directories. Do not copy a registry between computers. These paths organize records. They provide no access isolation or proof of identity. Anyone with repository read access can see all projects. Use only for a shared trust group.

The sender checks repository identity, privacy, branch, local readiness and current contents. It refuses conflicting files and verifies the stored bytes before marking delivery complete. Run status again after failures. A later authorized send rechecks eligibility and can reconcile a lost response. Verification means GitHub stored the file. Host import is separate.

## Private destination

This distribution contains **no delivery destination**. Registration and local capture work without one. Only a separately approved deployment should provision a private settings file at `~/.project-monitor-sender/inbox.json` on POSIX systems. Keep the directory and file accessible only to the local user. Do not store credentials there. The only fields are `repository` (the verified owner and repository name separated by a slash), `repository_id` and `owner_id` (positive integers). Confirm the values independently with the host operator before the first send. The first send binds the registry to that destination. A changed destination is rejected. Never point the sender at this public software repository.

Live delivery requires a trusted external provider to pipe a short-lived token into the shared installer's `--send` process on standard input. Scope access only to that private inbox, with Metadata read and Contents read/write. Do not pass secrets in project files, arguments, environment variables, chat or logs. No provider or hourly job is installed. No live delivery has been tested with this kit.

## Stop sharing without stopping local notes

Paste this into one agent conversation in the project. The setting applies to every chat sharing this folder.

> Stop sharing this folder's Project Monitor notes. From this project root use the shared install_capture.py --stop-sharing and verify --sharing-status. Keep recording locally. Preserve the registration, history, pairing and timers. Do not contact any external service.

The local switch persists across restarts. It blocks manual sends, timed uploads and retries. With the current sender, stopped folders skip relay check-ins too. Other folders stay independent. A request already dispatched may finish. If the sender is busy, wait until it finishes, retry and verify the result. Previous remote revisions remain in the inbox. A saved stop on the web dashboard also blocks new relay uploads, while local capture and policy check-ins can continue.

To resume later, ask the agent to run the shared installer with `--resume-sharing` from this folder. It refuses to reopen with pending changes unless you explicitly approve `--include-pending`. Review what accumulated locally first. No command here performs a manual send. An existing timer can send eligible changes on its next pass once both local and web controls allow delivery. Switching web uploads back on alone can send queued changes if the local switch is open.

## Pause and resume

```sh
python3 -I -B .project-monitor/single_user.py --state .project-monitor/.research-notes pause
python3 -I -B .project-monitor/single_user.py --state .project-monitor/.research-notes resume
```

Run only the command you need. For a private local log, run `python3 -I -B .project-monitor/single_user.py --state .project-monitor/.research-notes log YYYY-MM-DD` with the original Indianapolis work date.

## Update

Finish any in-progress capture. From each requested research folder, preview the update and check that it affects only helper files and the existing managed rule. Pull the shared Git checkout only once per computer when an online update has been approved.

```sh
git -C "$HOME/research-note-capture" pull --ff-only origin main
python3 -I -B "$HOME/research-note-capture/install_capture.py" --preview-update
python3 -I -B "$HOME/research-note-capture/install_capture.py" --update
```

For a ZIP installation, download the latest **capture-helper.zip** to replace your earlier download. From the same research folder, run

```sh
python3 -I -B "$HOME/Downloads/capture-helper.zip" --preview-update
python3 -I -B "$HOME/Downloads/capture-helper.zip" --update
```

Reload instructions in every active conversation or start a fresh one. The updater verifies the installed source files and migrates only a recognized, unedited managed block in the active instruction file. It preserves surrounding text, notes, references, pause state, sender registration and baseline. If the rule is missing, duplicated, customized or shadowed, stop for manual review. Never reinstall or re-register to resolve an update problem. An updated ZIP can run shared commands itself, even if an older shared checkout remains on disk.

## Requirements and maintenance

Tested on Linux with Python 3.12 and Git 2.56. Requires Python 3.9+ with SQLite, Indianapolis time zone data and Git 2.28+. No additional Python packages are needed on the tested system.

To maintain the helper, edit the source files here in a **separate checkout**. Rebuild the ZIP and run the offline tests before committing the source and matching archive together.

```sh
python3 -I -B build.py
python3 -I -B test_capture_install.py -v
python3 -I -B test_conversation_hooks.py -v
python3 -I -B test_archive.py -v
python3 -I -B test_sender.py -v
```

The builder includes only the files listed in `install_capture.py` and the installer itself. The tests use temporary folders and fictional records. Keep real project data out of this repository.

## HTTPS delivery

Pairing is a separate, explicit operation on the research computer. It requires Linux Secret Service, an unlocked keyring and Python access to gi.repository.Secret. For first pairing with an operator who accepts request fingerprints, run this in your own interactive terminal after checking the exact approved HTTPS origin and local sender.

```sh
python3 -I -B "$HOME/research-note-capture/install_capture.py" --pair-relay "$RELAY_ORIGIN"
```

Leave the terminal open. Give only the displayed request fingerprint to the verified operator for your previously registered sender. The one-time invitation stays in memory. After the operator confirms the matching fingerprint was registered, type PAIR in the same terminal. No notes are sent. For a lost enrollment reply, use the existing --enroll-relay command to verify the same origin. Never paste a secret or keyring item into chat.

For a deployment with a trusted HTTPS relay, researchers need no GitHub account, repository access or private destination file. Use one shared helper and one pairing per local login. The operator must first approve the registered sender, project and workspace IDs. The shared sender cannot switch an already bound destination. Existing offline registration and capture need no new dependencies.

For this optional mode use Linux with a working, unlocked Secret Service and a Python interpreter with PyGObject and the Secret 1 introspection bindings. Check imports without opening the keyring using `python3 -I -B -c 'import gi; gi.require_version("Secret","1"); from gi.repository import Secret'`. The operating system Python may provide these even when a project environment does not. No plaintext fallback is provided. Verify the exact HTTPS origin independently. Pair only after explicit approval, in a private terminal, using the one-time code at the hidden prompt. Never paste it into an agent session.

```sh
python3 -I -B "$HOME/research-note-capture/install_capture.py" --enroll-relay "$RELAY_ORIGIN"
python3 -I -B "$HOME/research-note-capture/install_capture.py" --relay-settings
```

Pairing creates an upload credential in the desktop keyring and pins the origin. Repeat pairing with the same origin after a lost reply to check whether it succeeded. The settings command sends a check-in and sharing preference acknowledgment for matching projects. Neither command sends notes. Use `--sender-status` for fully offline counts.

Only after reviewing all registrations and approving delivery, run `python3 -I -B "$HOME/research-note-capture/install_capture.py" --send-relay` once. It checks the current policy and sends eligible changed notes for **all** enabled projects due for delivery. A web setting cannot expand the locally approved fields. Standard-only dispatch keeps that investigation standard on later edits. A local pause still blocks notes. The sender never collects transcripts, arbitrary files or remote commands.

## Optional five-minute desktop timer

Use the source checkout on Linux with systemd user services. Keep the checkout in its trusted location. The original verified folder pins this timer to its pairing. It also checks folders explicitly joined through dashboard Setup on the same login. A local registration alone never joins. Keep the original folder registered while its timer is in use. Existing manual commands are unchanged. No project reinstall is needed.

First confirm a successful manual upload with a verified receipt and a successful host import. Resolve pending or blocked items before setup. Use the Python that completed pairing. Run only with explicit approval to automate this project.

**One registered folder** — from any directory, run this once using the current reviewed helper.

```sh
/usr/bin/python3 -I -B ~/research-note-capture/project_timer.py --enable
```

The helper reuses the pairing, discovers the single project, checks the verified receipt, prepares the units, checks for conflicts and enables the user timer. No ID, password or code needs to be typed. The command stops if multiple folders are registered. After a restart, log in and unlock the keyring normally.

**Multiple registered folders or manual preparation** — choose the verified folder to pin the timer to. Verify the approved origin and three enrollment IDs. The following assumes the four named shell variables contain those values.

```sh
cd "$HOME/research-note-capture"
python3 -I -B project_timer.py --prepare "$RELAY_ORIGIN" "$SENDER_ID" "$PROJECT_ID" "$WORKSPACE_ID"
```

Preparation checks the local registration, pairing, previous pass and receipt offline. It writes two inactive files below `~/.config/systemd/user`. It rejects conflicting files. Inspect the units and existing overrides before activation. Do not replace another timer. After successful preparation and approval, run the following.

```sh
systemctl --user daemon-reload
systemctl --user cat project-monitor-send.service project-monitor-send.timer
systemctl --user enable --now project-monitor-send.timer
systemctl --user list-timers project-monitor-send.timer
systemctl --user show project-monitor-send.service -p Result -p ExecMainStatus -p ExecMainExitTimestamp
```

The first check is due about 30 seconds after activation. Further checks run five minutes after each pass finishes. Each check fetches settings once, then acknowledges and evaluates each included folder independently. The saved interval runs from that folder’s last successful pass, including an empty pass. No new file is written for an unchanged exchange. Longer dashboard intervals delay sending. Shorter ones still wait for the next check. Sleeping, logging out, a locked keyring or a paused folder can delay delivery. Check status after the first tick. A successful check with nothing due creates no upload. The timer cannot create notes, run a model or send messages. Routine service output is discarded. Use manual status checks for diagnostics.

To stop future checks, run `systemctl --user disable --now project-monitor-send.timer`. A request in progress may finish. Stop the timer before updating the shared checkout and verify the reviewed release before restarting it.
