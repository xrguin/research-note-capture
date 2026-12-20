"""Local removal. No outbound requests or server-side edits."""
import os
from pathlib import Path
import re
import secrets
import sys
import github_sender as sender
import gui_actions as gui
import relay_sender as relay
import desktop_support
import lifecycle_install as app
from labpilot.engine import encode
from single_user import file_identity

require = gui.require


def snapshot(rows):
    return sorted((row["path"],row["alias"],row["registered"],row["protected"]) for row in rows)


def clear_pairing(db):
    """Remove only this exact account's credential and pairing pins."""
    if db is None or not relay.table_exists(db, "relay") or not db.execute("SELECT 1 FROM relay").fetchone():
        return
    pinned = gui.pin_for(db)
    require(pinned is not None and db.execute("SELECT COUNT(*) FROM relay").fetchone() == (1,),
            "Unverified pairing. Keep the saved credential and check your account.")
    origin, fingerprint = pinned
    account = sender.sender_id(db)
    require(re.fullmatch("[0-9a-f]{64}", fingerprint), "Unrecognized pairing format.")
    if sys.platform in ("darwin","win32"):
        store = desktop_support.vault()
        name = "Project Monitor " + origin + " " + fingerprint
        value = store.get_password(name,account)
        if value is not None:
            require(relay.digest(value) == fingerprint, "Saved pairing differs. No credential was removed.")
            store.delete_password(name,account)
            require(store.get_password(name,account) is None, "Could not confirm credential removal.")
    else:
        import gi
        gi.require_version("Secret","1")
        from gi.repository import Secret
        attrs = dict(origin=origin,sender=account,fingerprint=fingerprint)
        schema = Secret.Schema.new("org.projectmonitor.Relay.v1", Secret.SchemaFlags.NONE,
                                   {k:Secret.SchemaAttributeType.STRING for k in attrs})
        value = Secret.password_lookup_sync(schema,attrs,None)
        if value is not None:
            require(relay.digest(value)==fingerprint,"Saved pairing differs. No credential was removed.")
            require(Secret.password_clear_sync(schema,attrs,None) and
                    Secret.password_lookup_sync(schema,attrs,None) is None,"Could not clear this login's credential.")
    db.execute("DELETE FROM relay WHERE id=1")
    db.execute("DELETE FROM destination WHERE id=1")
    db.execute("UPDATE sender SET id=?",(secrets.token_hex(12),))


def stop(root, row, db):
    with sender.workspace(root/sender.STATE,lock_timeout=3) as (pub,host):
        if row:
            account = sender.sender_id(db)
            sender.sharing_stopped(pub, account, row)
            pub.set_control(sender.REGISTRATION,sender.registration(account,row[0],row[5],True))
        gui.revoke(pub)
        pub.pause(True)


def remove(root, *, expected, purge=False, clear=False, whole=False):
    import lifecycle_jobs as jobs
    import lifecycle_folder as folder
    require(all(type(v) is bool for v in (purge, clear, whole)) and not (clear and not whole),
            "Check the removal options.")
    require((whole and root is None) or (not whole and isinstance(root,Path)), "Invalid folder scope.")
    with gui.LOCK:
        rows = gui.list_folders()
        require(expected == snapshot(rows), "Folder list changed. Refresh before confirming.")
        if whole:
            app.verify(gui.HERE)
        chosen = [r for r in rows if whole or r['path']==str(root)]
        require(whole or len(chosen)==1, "Select this folder again.")
        require(not any(r['protected'] for r in chosen), "Retire the exclusive basic trial first.")
        targets = {r['path'] for r in chosen}
        for path in targets:
            gui.selected_root(Path(path), revoking=True)
            folder.preflight(Path(path), purge=purge)
        with sender.registry() as db, gui.index() as idx:
            selected = {} if idx is None else {r:(a,i) for r,a,i in idx.execute("SELECT root,alias,identity FROM selected")}
            registered = {} if db is None else {r[1]:r for r in db.execute("SELECT "+gui.FIELDS+" FROM projects")}
            require(not (whole and gui.exclusive_registry(db)), "Retire the exclusive basic trial first.")
            actual = sorted((p,registered[p][0] if p in registered else selected[p][0],p in registered,
                             bool(p in registered and gui.exclusive_registry(db))) for p in selected.keys()|registered.keys())
            require(actual==expected,"Folder registration changed. Refresh first.")
            for path in targets:
                if path in selected:
                    require(selected[path][1]==encode(file_identity(Path(path))),"Selected folder changed.")
                stop(Path(path), registered.get(path), db)
            # A failed cleanup leaves the project stopped and the registration available for repair.
            for path in sorted(targets):
                folder.cleanup(Path(path), purge=False)
            if db is not None and (whole or targets.intersection(registered)):
                jobs.detach(db,targets)
            if whole:
                jobs.require_no_job()
            for path in sorted(targets):
                if path in registered:
                    workspace = registered[path][3]
                    for table in ("timer_projects","relay_schedule","relay_chat_schedule"):
                        if relay.table_exists(db,table):
                            db.execute("DELETE FROM "+table+" WHERE workspace=?",(workspace,))
                    db.execute("DELETE FROM projects WHERE root=?", (path,))
                if path in selected:
                    idx.execute("DELETE FROM selected WHERE root=?", (path,))
        if purge:
            # Delay irreversible history removal until the native job and registration are gone.
            for path in sorted(targets):
                folder.cleanup(Path(path),purge=True)
        if whole:
            if clear:
                try:
                    with sender.registry() as db:
                        require(db is None or not db.execute("SELECT 1 FROM projects").fetchone(),"A folder was added.")
                        clear_pairing(db)
                except Exception:
                    raise gui.GuiError("Monitoring stopped. Credential removal is unconfirmed. Check the login keychain and retry uninstall.") from None
            app.uninstall(gui.HERE)
            return "Project Monitor was uninstalled for this login. Your research files and website history are unchanged."
        return "Project removed. Monitoring stopped for this folder. Your research files and website history are unchanged."
