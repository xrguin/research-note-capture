# Project Monitor desktop setup from source

When acting on the copied website prompt, use only the supplied GitHub repository, branch and exact commit. Check local policy first. If GitHub access, running this client or a required step is blocked, stop and explain the restriction. Do not change security settings or use an alternate download location.

If a different desktop runtime is already installed, pause for the user to note project IDs and choose Settings → Uninstall Project Monitor in the previous dashboard. Leave both deletion options unchecked to preserve local history and pairing. Do not uninstall on the user's behalf. A legacy exclusive sender requires separate review.

1. Use the approved Git client to clone only the named branch, without submodules, into a fresh private folder under the user's home. Keep this path outside any synced or monitored folder. If the designated checkout already exists, reuse only a clean and verified checkout at the exact commit with no unexpected files. Stop on a conflict. Never reset or overwrite existing work.
2. Verify the expected commit against Git HEAD, check the source files and follow this guide from that revision. Do not run any code if the hash differs. Use the same interpreter for the prerequisite check and final launcher.
3. Run the read-only check below. If anything is missing, name the dependencies and ask before installing anything. After approval use only the approved organization source. For Mac or Windows, use a dedicated private virtual environment outside the checkout and install the applicable requirements from requirements-desktop.txt if needed. On Ubuntu use the desktop's approved system packages. Recheck before proceeding. Stop if any blocker remains.
4. Run the normal setup once. Tell the user where to find the launcher. Leave folder selection, hook trust, pairing and every sharing permission to the user. Never collect codes, private URLs, chat contents or credentials.

Keep the complete approved Git checkout in a dedicated, stable folder outside every monitored project (use `~/.project-monitor-client-<first 12 characters of the verified commit>` for a new checkout, preserving earlier checkouts). The setup program does not fetch or install dependencies. Choose the approved Python installation before running it, and keep that interpreter and checkout at their locations after setup.

From any current directory, run the following with the absolute path of that approved Python and checkout. The examples show a preexisting checkout. Substitute the actual checkout path. Reuse a verified, compatible private Python environment such as ~/.project-monitor-env if present.

| macOS or Ubuntu | Windows PowerShell |
| --- | --- |
| `python3 -I -B "$HOME/.project-monitor-client/setup_desktop.py" --check` | `python -I -B "$HOME\.project-monitor-client\setup_desktop.py" --check` |
| `python3 -I -B "$HOME/.project-monitor-client/setup_desktop.py"` | `python -I -B "$HOME\.project-monitor-client\setup_desktop.py"` |

Substitute the actual stable interpreter path for `python3` or `python` if using a virtual environment. PowerShell requires the call operator (`&`) before a quoted executable path.

- macOS requires Python 3.11 or newer with Tk, Git and time zone data. Delivery also requires the macOS keyring backend and launchctl.
- Windows requires native Python 3.13 or newer with Tk, pythonw.exe, Git, pywin32 and tzdata. Delivery also requires the Windows keyring backend.
- Ubuntu requires Python 3.11 or newer with Tk, Git and time zone data. Approved system packages may include `git`, `python3-tk`, `python3-gi` and `gir1.2-secret-1`. Delivery needs an active systemd user-session timer service and an unlocked login Secret Service keyring. The system Python commonly provides access to the system desktop bindings.

If packages are missing, ask for explicit approval to obtain them using the organization's approved software process. For approved Mac or Windows Python dependencies, an agent can prepare a private virtual environment after separate approval. Use its interpreter for both setup and later launches. Refer to the existing `requirements-desktop.txt`.

The read-only `--check` reports local and delivery dependencies and exits unsuccessfully if any dependency check fails. It does not open the credential store. The standard setup requires the local dependencies and reports missing delivery dependencies, if any. This allows local use before the approved delivery prerequisites are prepared.

The standard setup stages an application runtime under ~/.project-monitor-gui/runtime, creates or reuses an identical launcher and opens the local dashboard. Find **Project Monitor** on the macOS or Windows Desktop or in the Ubuntu application menu. Afterward, simply launch it there. If the launcher conflicts with an existing item or a previously selected Python path, the script exits. The user can relocate the conflicting launcher before rerunning setup.

Setup does not select any project, enable conversation recording, pair an account, or schedule delivery. Those choices are made separately by the user within the dashboard. Run the synthetic tests with `python -I -B test_setup_desktop.py`.

## Local management

Use **Add Project** to select the exact Git root. Review the full path, project ID and apps. For retained folders use the original ID and review sharing again. Choose **Connect & Start** or **Keep local**. Follow the [recording and sharing steps](README.md) for each folder. The local dashboard is the only folder picker. A website cannot select paths on this computer.

Use **Manage → Remove project** to stop one folder. Use **Settings → Uninstall Project Monitor** to remove this login's installation. Keep history and pairing unless you specifically want to remove them. Website history is unaffected. The Git source and Python environment are not deleted. For a reinstall, repeat setup from the verified checkout. If a different version or a legacy exclusive sender is found, stop and check it before any migration. Never replace an existing sender automatically.
