# Project Monitor · Local dashboard test branch

Use **Setup → Copy setup prompt** on your Project Monitor website. Paste the prompt once into your local coding agent, then follow the [source setup guide](SOURCE_SETUP.md). This branch runs from source. It needs approved Git, Python and native desktop services. Stop if your organization does not permit any required step.

Open **Project Monitor** from the desktop launcher. It opens a private loopback page that expires after 30 minutes of inactivity. Do not share the launch URL. Installing the launcher does not select a project or enable uploads.

1. **Choose folder** opens a local folder picker. Choose the exact root of an unsynced Git project. Enter a non-sensitive project ID and select Codex, Claude Code or both. Review the path before enabling recording. This adds project instructions and client hooks. Local records are plain text. Review client hook trust and restart the client session as needed.
2. **Manage → Connect** enables summary delivery for this folder. Approve the first pairing code in the signed-in website's **Setup → Pair computer** within 15 minutes. Never paste the code into an AI chat. Additional folders on this login share one sender. Use GitHub matching on each copy to group approved copies of one origin. The hint grants no permissions.
3. **Optional automatic chats** require both **Actual chats + summaries** on the website and **Share chats** locally. Wait for the website to confirm automatic sharing, then start a new chat at the project root. Only eligible future prompts and final replies are included. There is no transcript backfill. Website administrators can read shared chats. Connected lab members can read shared material in ChatGPT.
4. **Pause recording** stops new local records. **Stop sharing** blocks future sends and revokes chat consent for the selected folder. An in-flight send may finish. **Disable hooks** stops the chat hooks. Closing the dashboard leaves configured background checks in place.

For a first test, use a disposable Git project with fictional data. The sender checks about every five minutes while signed in and awake. New projects default to hourly summaries. Check the website for a verified upload, not just a check-in. A login reserved for the earlier basic-only Mac trial cannot connect additional folders. Keep the existing sender intact.

The dashboard serves local assets only. Folder operations require the per-launch session, exact loopback origin and an explicit confirmation. The sender uses the product's fixed HTTPS origin and the operating system's credential store. Source code, transcripts, tool logs and other directories are outside automatic delivery. Prompts and final replies can themselves contain sensitive text. Pause before private work.

This is a test branch. Native Windows and Ubuntu integration require verification on those systems. Do not replace a checkout or interpreter used by installed hooks or a running sender.

## Remove one project or uninstall

Open **Manage → Remove project** and type REMOVE to end monitoring of one folder. Other enrolled folders keep their settings. If the folder anchors the background sender, an active job moves to another enrolled folder. Keep local history to reuse it when adding the same folder again. Reconnecting never re-enables old chat permissions.

Open **Settings → Uninstall Project Monitor** and type UNINSTALL to stop monitoring for this OS login and remove the verified background job, launcher and installed runtime. Close other sessions first. An upload already in progress may finish. You can separately remove this login's pairing from the OS credential store. Server history and other computers are unchanged. Use the website to turn off sharing or revoke access separately.

Both dialogs preserve local history by default. Choosing permanent deletion erases verified monitor data in the listed folders only. An unavailable folder or modified installation can block cleanup. Review the reported state and keep the checkout and Python environment for recovery. The source checkout, dependencies, inactive project helpers with retained history, private configuration directories and unrelated user files are not deleted.
