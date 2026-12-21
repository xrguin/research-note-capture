# Project Monitor · Local dashboard test branch

Use **Setup → Copy setup prompt** on your Project Monitor website. Paste the prompt once into your local coding agent, then follow the [source setup guide](SOURCE_SETUP.md). This branch runs from source. It needs approved Git, Python and native desktop services. Stop if your organization does not permit any required step.

Open **Project Monitor** from the desktop launcher. It opens a private loopback page that expires after 30 minutes of inactivity. Do not share the launch URL. Installing the launcher does not select a project or enable uploads.

1. **Add Project** opens a local picker. Choose the exact Git root. Review the suggested ID and apps (Codex, Claude Code or both). Local capture installs project instructions and hooks. It stores plain text in the folder, which cloud storage may sync. Use **Keep local** for local recording only.
2. **Connect & Start** enables background milestone delivery. Administrators can enable detailed summaries containing questions and ideas. Optional GitHub grouping uses a repository hash and keeps each copy's permissions separate. Approve the first pairing for this computer login on the signed-in website under **Setup → Pair computer** within 15 minutes. Never paste a pairing code into a chat.
3. To share new questions and final replies, check the sharing box before connecting or use **Share chats** later. Follow **Review chat sharing** if approval is needed. Once the website allows chats, wait for sync and click **Refresh**. Review UserPromptSubmit and Stop for this project in Codex (Settings → Hooks or /hooks) or Claude Code (/hooks). Restart the session if needed. Start a new chat at the project root. No history is imported. Lab members can read shared content through ChatGPT.
4. **Pause recording** stops new local records. **Stop sharing** blocks future sends and revokes chat consent for the selected folder. An in-flight send may finish. **Disable hooks** stops the chat hooks. Closing the dashboard leaves configured background checks in place.

For a first test, use a disposable Git project with fictional data. The sender checks about every five minutes while signed in and awake. New projects default to hourly summaries. Check the website for a verified upload, not just a check-in. A login reserved for the earlier basic-only Mac trial cannot connect additional folders. Keep the existing sender intact.

The dashboard serves local assets only. Folder operations require the per-launch session, exact loopback origin and an explicit confirmation. The sender uses the product's fixed HTTPS origin and the operating system's credential store. Source code, transcripts, tool logs and other directories are outside automatic delivery. Prompts and final replies can themselves contain sensitive text. Pause before private work.

Claude Code prompts consisting entirely of machine-generated cross-session message envelopes are excluded from recording and delivery. Questions that include these envelopes alongside human text, and final replies that quote them, remain subject to the usual content filters and sharing consent. Previously sealed machine prompts are skipped during automatic delivery after their seal is verified. The sender also retires a matching manual chat approval when it verifies the original recording. An earlier attachment approval stays pending for your review. With the project as your working directory, use your approved Python interpreter and the absolute path to the separate client checkout’s `install_capture.py` with `--attach-to-chat status`. Use `--attach-to-chat cancel` only if you want to cancel that approval.

This is a test branch. Native Windows and Ubuntu integration require verification on those systems. Do not replace a checkout or interpreter used by installed hooks or a running sender.

## Remove one project or uninstall

Open **Manage → Remove project** and type REMOVE to end monitoring of one folder. Other enrolled folders keep their settings. If the folder anchors the background sender, an active job moves to another enrolled folder. Keep local history to reuse it when adding the same folder again. Reconnecting never re-enables old chat permissions.

Open **Settings → Uninstall Project Monitor** and type UNINSTALL to stop monitoring for this OS login and remove the verified background job, launcher and installed runtime. Close other sessions first. An upload already in progress may finish. You can separately remove this login's pairing from the OS credential store. Server history and other computers are unchanged. Use the website to turn off sharing or revoke access separately.

Both dialogs preserve local history by default. Choosing permanent deletion erases verified monitor data in the listed folders only. An unavailable folder or modified installation can block cleanup. Review the reported state and keep the checkout and Python environment for recovery. The source checkout, dependencies, inactive project helpers with retained history, private configuration directories and unrelated user files are not deleted.
