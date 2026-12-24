"""Local removal. The only request tells the website that the folders are off. It deletes nothing there."""
from contextlib import suppress
import os
import cleanup_history as history
import cleanup_assets as assets
import cleanup_local as local
import folder_mode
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


def pairing(db):
    if db is None:
        return None
    gui.require_origin(db,connecting=True,during_pairing=True)
    if not relay.table_exists(db,"relay") or not db.execute("SELECT 1 FROM relay").fetchone():
        require(not relay.table_exists(db,"destination") or not db.execute("SELECT 1 FROM destination").fetchone(),
                "An unmatched destination exists. Check this installation before removal.")
        return None
    row=db.execute("SELECT origin,fingerprint,confirmed FROM relay WHERE id=1").fetchone()
    require(row and row[2] in (0,1) and relay.table_exists(db,"destination") and
            (row[2]==0 or gui.pin_for(db)==row[:2]) and re.fullmatch("[0-9a-f]{64}",row[1]),
            "Unverified pairing. Keep the saved credential and check your account.")
    return row[0],row[1],sender.sender_id(db)


def clear_pairing(db):
    """Include a pending local enrollment even if its response never arrived."""
    pinned=pairing(db)
    if not pinned:
        return
    origin,fingerprint,account=pinned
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


def stop(root, row, db, *, purge=False):
    with sender.workspace(root/sender.STATE,lock_timeout=3) as (pub,host):
        require(purge or not pub.control(sender.EXTRA_GRANT),
                "This folder has a queued attachment. Cancel the attachment first or review permanent deletion.")
        if row:
            account = sender.sender_id(db)
            sender.sharing_stopped(pub, account, row)
            pub.set_control(sender.REGISTRATION,sender.registration(account,row[0],row[5],True))
        gui.revoke(pub)
        pub.pause(True)


def goodbye(db, projects):
    """Tell the website that these folders are off now. Without its answer the removal goes on."""
    with suppress(*sender.ERRORS):
        for project in projects:
            found = relay.linked(db, project)
            if found:
                with sender.workspace(Path(project[1])/sender.STATE,lock_timeout=3) as (pub,_), pub.db:
                    folder_mode.remember(folder_mode.Switches(pub.db),"off")
                token = relay.keyring(found[0],sender.sender_id(db),found[1])
                folder_mode.tell(db,project,found[0],token,"off")


def selection(root, expected, whole):
    require((whole and root is None) or (not whole and isinstance(root,Path)), "Invalid folder scope.")
    rows = gui.list_folders()
    require(expected == snapshot(rows), "Folder list changed. Refresh before confirming.")
    chosen = [r for r in rows if whole or r['path']==str(root)]
    require(whole or len(chosen)==1, "Select this folder again.")
    require(not any(r['protected'] for r in chosen), "Retire the exclusive basic trial first.")
    targets = {r['path'] for r in chosen}
    for path in targets:
        gui.selected_root(Path(path), revoking=True)
    if whole:
        app.verify(gui.HERE)
        targets.update(str(p) for p in history.retained())
    return targets


def plan(targets, whole):
    paths = sorted(targets)
    review = dict(paths=paths,history=history.preview([Path(p) for p in paths]),assets={})
    items = None
    if whole:
        with sender.registry() as db, gui.index() as idx:
            require(not gui.exclusive_registry(db), "Retire the exclusive basic trial first.")
            review["index"] = local.inspect(db,idx)[0]
            review["pairing"] = pairing(db)
        review["instance"] = app.manifest(gui.HERE)["instance"]
        items = assets.inventory()
        review["assets"] = assets.describe(items)
    return review,items


def preview_removal(root, *, expected, whole):
    """No delivery, vault access or deletion. Only server-selected identities are eligible."""
    with gui.LOCK:
        targets = selection(root,expected,whole)
        return plan(targets,whole)[0]


CHANGED = "Local files or records changed. Review the new counts before deleting anything."


def remove(root, *, expected, purge=False, clear=False, whole=False, approval=None):
    import lifecycle_jobs as jobs
    import lifecycle_folder as folder
    require(all(type(v) is bool for v in (purge,clear,whole)) and clear==whole and (not whole or purge),
            "Review all local data before uninstalling.")
    with gui.LOCK:
        targets = selection(root,expected,whole)
        if purge:
            require(approval is not None, "Review the deletion counts before confirming.")
            review,items = plan(targets,whole)
            require(approval==review,CHANGED)
        for path in targets:
            folder.preflight(Path(path),purge=purge)
        with sender.registry() as db, gui.index() as idx:
            if whole:
                require(local.inspect(db,idx)[0]==review["index"], CHANGED)
            selected = {} if idx is None else {r:(a,i) for r,a,i in idx.execute("SELECT root,alias,identity FROM selected")}
            registered = {} if db is None else {r[1]:r for r in db.execute("SELECT "+gui.FIELDS+" FROM projects")}
            require(not (whole and gui.exclusive_registry(db)), "Retire the exclusive basic trial first.")
            actual = sorted((p,registered[p][0] if p in registered else selected[p][0],p in registered,
                             bool(p in registered and gui.exclusive_registry(db))) for p in selected.keys()|registered.keys())
            require(actual==expected,"Folder registration changed. Refresh first.")
            if purge:
                roots=[Path(p) for p in sorted(targets)]
                require(history.preview(roots)==review["history"],CHANGED)
                stamps={p:history.preview([p])["stamp"] for p in roots}
            for path in targets:
                if path in selected:
                    require(selected[path][1]==encode(file_identity(Path(path))),"Selected folder changed.")
                history.remember(Path(path))
                stop(Path(path), registered.get(path), db, purge=purge)
            goodbye(db, [registered[path] for path in sorted(targets) if path in registered])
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
        if whole:
            try:
                with sender.registry() as db:
                    require(db is None or not db.execute("SELECT 1 FROM projects").fetchone(),"A folder was added.")
                    require(pairing(db)==review["pairing"],CHANGED)
                    clear_pairing(db)
            except Exception:
                raise gui.GuiError("Stopped. The key of this computer may still be in the keychain. Uninstall again.") from None
        if purge:
            # Recheck after stopping the jobs and hooks, before the first permanent deletion.
            def recheck(path):
                current=history.preview([path])
                require(current["stamp"]==stamps[path] and not current["pending"],CHANGED)
            require(history.preview(roots)["stamp"]==review["history"]["stamp"], CHANGED)
            for path in roots:
                folder.cleanup(path,purge=True,recheck=recheck)
                history.forget(path)
        if whole:
            require(not history.retained() and not gui.list_folders(), CHANGED)
            local.remove_indexes()
            app.verify(gui.HERE)
            assets.remove(items, before_environment=lambda: app.uninstall(gui.HERE))
            private = app.location().parent
            kept = review["assets"]["retained"]
            if not any(private.iterdir()):
                private.rmdir()
            else:
                require(all(p.name in kept for p in private.iterdir()),CHANGED)
            message = "Uninstalled. Your files stay."
            if kept:
                message += " Please check: " + ", ".join(kept)
            return message
        return "Removed. Your files stay."
