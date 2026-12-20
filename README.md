# Project Monitor · Local dashboard test branch

Use **Setup → Copy setup prompt** on your Project Monitor website. Paste the prompt once into your local coding agent, then follow the [source setup guide](SOURCE_SETUP.md). This branch runs from source. It needs approved Git, Python and native desktop services. Stop if your organization does not permit any required step.

Open **Project Monitor** from the desktop launcher. It opens a private loopback page that expires after 30 minutes of inactivity. Do not share the launch URL. Installing the launcher does not select a project or enable uploads.

1. **Add folder** opens a local folder picker. Choose the exact root of an unsynced Git project. Enter a non-sensitive project ID and select Codex, Claude Code or both. Review the path before enabling recording. This adds project instructions and client hooks. Local records are plain text. Review client hook trust and restart the client session as needed.
2. **Manage → Connect** enables summary delivery for this folder. Approve the first pairing code in the signed-in website's **Setup → Pair computer** within 15 minutes. Never paste the code into an AI chat. Additional folders on this login share one sender. Use GitHub matching on each copy to group approved copies of one origin. The hint grants no permissions.
3. **Optional automatic chats** require both **Actual chats + summaries** on the website and **Share chats** locally. Wait for the website to confirm automatic sharing, then start a new chat at the project root. Only eligible future prompts and final replies are included. There is no transcript backfill. Website administrators can read shared chats. ChatGPT requires separate owner consent per folder and a connection to the selected project.
4. **Pause recording** stops new local records. **Stop sharing** blocks future sends and revokes chat consent for the selected folder. An in-flight send may finish. **Disable hooks** stops the chat hooks. Closing the dashboard leaves configured background checks in place.

For a first test, use a disposable Git project with fictional data. The sender checks about every five minutes while signed in and awake. New projects default to hourly summaries. Check the website for a verified upload, not just a check-in. A login reserved for the earlier basic-only Mac trial cannot connect additional folders. Keep the existing sender intact.

The dashboard serves local assets only. Folder operations require the per-launch session, exact loopback origin and an explicit confirmation. The sender uses the product's fixed HTTPS origin and the operating system's credential store. Source code, transcripts, tool logs and other directories are outside automatic delivery. Prompts and final replies can themselves contain sensitive text. Pause before private work.

This is a test branch. Native Windows and Ubuntu integration require verification on those systems. Do not replace a checkout or interpreter used by installed hooks or a running sender.
