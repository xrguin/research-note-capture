# Project Monitor · Local window test branch

Use **Setup → Copy setup prompt** on your Project Monitor website. Paste the prompt once into your local coding agent, then follow the [source setup guide](SOURCE_SETUP.md). This branch runs from source. It needs approved Git, Python with Tk and native desktop services. Stop if your organization does not permit any required step.

Open **Project Monitor** from the desktop launcher. It opens one window with three pages, **Live Monitor**, **Research** and **Manage Folders**. It uses no browser and opens no network port. Closing the window leaves recording and background delivery as they are. A change that is running is finished first. Installing the launcher does not select a folder or enable uploads.

For an update, use the same setup prompt. Finish any pending changes first. The installer detects verified earlier releases, keeps their registered folders, sharing choices and pairing, and stops on conflicting files. Do not uninstall first. If you already uninstalled, use the same prompt to reinstall, then add each folder you want to reconnect. This release is **Project Monitor 24**. The release program verifies the installed version, the launcher and the new window before removing verified obsolete copies. Only PM-READY confirms completion. PM-RETAINED lists items preserved for review. Full uninstall includes a permanent deletion preview for this login.

Each folder has a bar **Off**, **Summary**, **Chat** and one interval. Both are set on this computer. A folder that is added starts at Off.

1. **Add folder** opens a folder dialog. Choose the exact Git root. Review the suggested ID and apps (Claude Code, Codex, Antigravity). Capture installs project instructions and hooks.
2. **Off** records nothing and sends nothing. **Summary** sends notes and keeps no chat text. **Chat** sends notes and chats to the website, where the members of the project can read them. Chat text on this computer is deleted once the website has confirmed it.
3. The first connection of this computer login shows a private pairing code. Approve it on the signed-in website under **Setup → Pair computer** within 15 minutes. Never paste a pairing code into a chat.
4. Review UserPromptSubmit and Stop for the folder in Codex (Settings → Hooks or /hooks) or Claude Code (/hooks). Codex skips a hook until you trust it. In Antigravity, open the folder as a project and trust it. Then start a new chat in the folder or one of its subfolders. No history is imported.
5. The website can pause a folder or lower it to Summary. It never raises it above the choice of this computer.

For a first test, use a disposable Git project with fictional data. The sender checks about every five minutes while signed in and awake. The interval starts at one hour. Check the website for a verified upload, not just a check-in. A login reserved for the earlier basic-only Mac trial cannot connect additional folders. Keep the existing sender intact.

The window talks only to its own local service. Changes of a folder require a current folder list and an explicit confirmation. The sender uses the product's fixed HTTPS origin and the operating system's credential store. Source code, transcripts, tool logs and other directories are outside automatic delivery. Prompts and final replies can themselves contain sensitive text. Set the folder to Off before private work.

**What becomes one chat.** A reply is recorded with every question it answers: the first message, messages you add while the app is working, and a question whose answer you interrupted. Each later message carries its own time. Text that an app puts in front of your words, such as reminders and background notices, is removed. In VS Code the path of the open file or the selected text can stay in front of your question. A turn that only such a notice started is not recorded, and neither are the prompts that the Codex app writes to suggest a next message. One exception: if you interrupted the answer to a question, the reply of such a turn can be saved with that question. A scheduled prompt, for example from `/loop`, looks like a typed one and is recorded.

**What stays on this computer.** Put **[private]** or **[私密]** anywhere in a message to keep that exchange on this computer. The same happens to an exchange that holds a password or a key in a common format. No filter finds every secret, so keep them out of chats. If one message of an exchange is private, the whole exchange stays. A chat that starts in a separate git worktree is not recorded, because your consent covers the selected folder. It stays out also when its app moves to the selected folder later. A chat that starts in the selected folder is recorded also while the app works in such a worktree.

**One line a day.** From its third message of a day on, a chat is asked for one sentence at the end of a reply: `Progress today: …`. It is saved as a note. A chat with a private message is not asked that day, and neither is a folder on a day on which it was Off, came from version 23 or got another app.

**Research.** The page shows one day: the notes and the figures of each folder. Save copies the ticked figures into `selected_figures/<date>/` of the project. Figures never leave this computer.

**Other computers.** Computers with the same GitHub repository see each other's name, working times, goal and notes, once an administrator allows it on the website. Chat text and figures are never part of it, and a goal or note that names a file stays here. A note that is withdrawn later than the next day stays on the other computers for up to 60 days, or until this folder is Off.

**A chat that was not sent.** If one chat cannot be sent, the window lists it with the reason, and the other chats go on. A question that this computer's clock places before the website confirmed sharing is not covered by the consent. It stays on this computer without a notice. Choose **Retry** to send it again, or **Keep here** to leave it on this computer for good. Choosing Summary or Off with chats not sent asks first: **Send first** or **Delete**. Delete erases their words, also of chats set aside.

Claude Code prompts consisting entirely of machine-generated cross-session message envelopes are excluded from recording and delivery. Questions that include these envelopes alongside human text, and final replies that quote them, remain subject to the usual content filters and sharing consent. Previously sealed machine prompts are skipped during automatic delivery after their seal is verified. The sender also retires a matching manual chat approval when it verifies the original recording. An earlier attachment approval stays pending for your review. With the project as your working directory, use your approved Python interpreter and the absolute path to the separate client checkout’s `install_capture.py` with `--attach-to-chat status`. Use `--attach-to-chat cancel` only if you want to cancel that approval.

This is a test branch. Native Windows and Ubuntu integration require verification on those systems. Keep the original interpreter and previous source directories available. Use the verified installer to update the managed runtime.

## Remove one project or uninstall

Open the folder's **•••** menu, choose **Remove project** and type REMOVE to end monitoring of one folder. Other enrolled folders keep their settings. If the folder anchors the background sender, an active job moves to another enrolled folder. Keep local history to reuse it when adding the same folder again. Reconnecting never re-enables old chat permissions.

Selecting permanent deletion for one folder requires a preview, an acknowledgment and REMOVE. A queued attachment must be cancelled or included in a confirmed deletion.

Choose **Uninstall…** on the Manage Folders page to remove this login’s installation. Review the paths, counts and files that will be kept. The preview includes registered folders and folders retained by this release. It cannot discover folders forgotten by older releases. Check those separately. Project Monitor does not search your computer.

No pending records are uploaded by uninstall. A transfer already running may finish. Website history is unchanged. A receipt does not establish a complete backup. The warning counts every stored summary version, conversation row and queued attachment, plus drafts that differ from all stored versions. Check the warning and type UNINSTALL only if permanent loss is acceptable. Changes to reviewed records require a new preview.

Full uninstall removes the verified app, shortcut, job, login pairing, listed local Project Monitor data and verified installation copies. It can remove a dedicated Mac virtual environment registered at creation. It preserves research files, original Codex and Claude Code chats, developer checkouts, shared Python and the running Windows environment. Modified or unverified items are kept or block removal. Review any items shown as kept. Deleting monitor copies inside synced project folders can propagate to other devices. Reinstall with a fresh website prompt and review folder access again.
