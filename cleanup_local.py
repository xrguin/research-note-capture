"""Verify the two private OS-login indexes before removing them."""
import hashlib
import os
from pathlib import Path

import github_sender as sender
import gui_actions as gui
from lifecycle_folder import checked
from labpilot.engine import encode

SCHEMA = {
    "selected":"root alias identity", "projects":"alias root label origin baseline discussion",
    "sender":"id", "destination":"id pin", "relay":"id origin fingerprint confirmed",
    "desktop_job":"id alias workspace", "timer_projects":"workspace identity",
    "relay_schedule":"workspace version last_pass", "relay_chat_schedule":"workspace last_pass",
}


def require(ok):
    gui.require(ok, "The private indexes contain unexpected data. Keep these files and check the installation.")


def inspect(db, idx, *, empty=False):
    stamp = hashlib.sha256()
    files = {}
    for conn, folder, name in ((idx,".project-monitor-gui","selected.sqlite"),
                              (db,".project-monitor-sender","registry.sqlite")):
        parent = Path.home()/folder
        path = parent/name
        if os.path.lexists(parent):
            checked(parent, directory=True, private=True)
            allowed = {name}
            if conn is idx and name=="selected.sqlite":
                allowed.update(("runtime","sources.json","environment.json","retained.json"))
                allowed.update(p.name for p in parent.glob("rollback-*"))
            require(all(p.name in allowed for p in parent.iterdir()))
        if conn is None:
            require(not os.path.lexists(path))
            continue
        info = checked(path, private=True)
        files[path] = info
        stamp.update(encode([folder,info.st_dev,info.st_ino]).encode())
        tables = dict(conn.execute("SELECT name,type FROM sqlite_master WHERE type!='index'"))
        if conn is idx:
            require(set(tables)=={"selected"})
        else:
            require({"sender","projects"} <= set(tables) <= set(SCHEMA)-{"selected"})
            sender.sender_id(conn)
        for table,kind in sorted(tables.items()):
            require(kind=="table" and [r[1] for r in conn.execute("PRAGMA table_info("+table+")")]==SCHEMA[table].split())
            rows=conn.execute("SELECT * FROM "+table+" ORDER BY 1").fetchall()
            if empty and table!="sender":
                require(not rows)
            if table in ("destination","relay"):
                require(len(rows)<=1 and all(r[0]==1 for r in rows))
            # Last delivery timestamps do not change the scope of an uninstall.
            if table in ("relay_schedule","relay_chat_schedule"):
                rows=[r[:1] for r in rows]
            stamp.update(encode([table, rows]).encode())
    return stamp.hexdigest(), files


def remove_indexes():
    with sender.registry() as db, gui.index() as idx:
        _,files=inspect(db, idx, empty=True)
    for path,info in files.items():
        current=checked(path, private=True)
        require(os.path.samestat(info,current) and info.st_mtime_ns==current.st_mtime_ns and info.st_size==current.st_size)
        require(not any(os.path.lexists(str(path)+suffix) for suffix in ("-journal","-wal","-shm")))
        path.unlink()
    parent=Path.home()/".project-monitor-sender"
    if os.path.lexists(parent):
        checked(parent,directory=True,private=True)
        parent.rmdir()
