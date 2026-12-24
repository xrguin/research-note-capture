"""Figures stay on this computer. Version 23 could queue one for the website: show it, cancel it, or drop it."""
import json
from pathlib import Path

import github_sender as sender
from relay_sender import require

RECEIPT = "archive/v1/attached/"  # what version 23 sent


def review(root, choice):
    """No network. Show whether a figure from version 23 still waits in this folder, or cancel it."""
    require(choice in ("status", "cancel"))
    with sender.registry() as db:
        require(db is not None)
        project = db.execute("SELECT alias FROM projects WHERE root=?", (str(root),)).fetchone()
        require(project)
        with sender.workspace(root / sender.STATE, lock_timeout=3, allow_unbound=True) as (pub, host):
            if choice == "cancel":
                pub.set_control(sender.EXTRA_GRANT, "")
            count, = pub.db.execute("SELECT COUNT(*) FROM controls WHERE key GLOB ?", (RECEIPT + "*",)).fetchone()
            print(json.dumps(dict(project=project[0], queued=bool(pub.control(sender.EXTRA_GRANT)),
                                  verified_count=count)))


def drop(project):
    """A figure that version 23 queued leaves the queue. It is never sent."""
    with sender.workspace(Path(project[1]) / sender.STATE) as (pub, host):
        if pub.control(sender.EXTRA_GRANT):
            pub.set_control(sender.EXTRA_GRANT, "")
