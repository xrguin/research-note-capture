# Project Monitor desktop source

For a user-requested installation, use SOURCE_SETUP.md from the exact revision named in the website prompt. Work only on the desktop client in its own checkout. Never install monitoring in the client checkout. Do not search for projects, select folders, edit research files, enable hooks, pair, start a sender or approve any sharing as part of launcher setup. The person at the computer makes those choices from the dashboard.

Use approved dependencies and ask before any missing software installation. Stop on managed policy restrictions or ambiguous existing installations. Preserve all prior state. Never disclose pairing codes, private launch URLs, tokens, credentials, project data or private remote addresses.

For maintenance, use disposable home directories, fictional Git projects and mocked transports. Keep the website and the client separate. Run test_gui_actions.py, test_service.py and test_window.py with the approved interpreter in isolated mode. Tests never show a window on a person's screen. Test only the intended operating system. Native scheduling, client trust and real account pairing are separate interactive checks.

PM-20 uses a single verified setup_release.py invocation with the full website revision. Only exit 0 and PM-READY establish success. Report PM-RETAINED separately and keep everything it lists. Never force-stop processes, remove files manually or treat a read-only check as installation. Run release_lint.py and the isolated release, upgrade and cleanup tests before publishing.

PM-20.1 accepts only the two exact legacy Git control file variants when retiring the pinned 9f3963f checkout. Current-source verification stays byte exact. Preserve any other discrepancy. Run test_legacy_clone.py only in a disposable fixture.

PM-21. All noninteractive Git launches must keep the selected absolute executable, offline guard and isolated environment. Use no_console() on each call. Run test_windows_silent.py and the isolated pythonw cycle before release. Preserve the original five-minute scheduler and all user grants. Never run the trial on a real registration.
