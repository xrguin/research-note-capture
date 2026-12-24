"""The data of the Research page, and the figure work of the five-minute check.

It reads what the other modules keep: the folder list and the chat times as the Live Monitor does, the notes, and
the figures of each day. Only figure_days writes, below the cache folder of the app and, on Save, selected_figures.
"""
from datetime import date, datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import time

import conversation_hooks as hooks
import exchange
import figure_days
import figures
import live_feed

DAYS = 60
STORE_DAYS = 7      # private copies of a folder that is not collected any more stay at most this long


def stores():
    from dashboard import cache_folder      # dashboard imports this module too
    return cache_folder() / "figures"


def store_of(root):
    """The private folder of this project for figure_days."""
    return stores() / hashlib.sha256(os.fsencode(os.path.normcase(str(root)))).hexdigest()[:24]


class Research:
    def __init__(self, peek=live_feed.peek):
        self.feed = live_feed.Feed(peek)

    def shown(self):
        """(folder, name, mode) of every folder on Summary or Chat."""
        for path, alias in self.feed.known().items():
            root = Path(path)
            try:
                choice = self.feed.peek(root)
                usable = choice and choice["mode"] != "off" and root.is_dir() and root.resolve() == root
            except Exception:       # one folder that cannot be read must not empty the page
                continue
            if usable:
                yield root, alias or root.name, choice["mode"]

    def chats(self, root, since):
        """{day: {(app, chat), ...}} from the times of the recorded messages."""
        query = live_feed.turns_query(datetime.fromtimestamp(since, timezone.utc).isoformat())
        found = self.feed.sources.read(root / hooks.DB, "research-turns", query)
        days = {}
        for _, client, chat, asked, _ in found[1] if found else []:
            try:
                days.setdefault(figures.day_of(live_feed.epoch(asked)), set()).add((client, chat))
            except (ValueError, TypeError):
                continue
        return days

    def data(self, day, key_of, now=None):
        """The answer to the research request. day is empty for today."""
        now = now or time.time()
        today = figures.day_of(now)
        day = date.fromisoformat(day).isoformat() if day else today
        since = figures.midnight((date.fromisoformat(today) - timedelta(days=DAYS * 2)).isoformat())
        totals = {today: dict(chats=0, entries=0, figures=0)}
        projects = []

        def count(of, what, number):
            totals.setdefault(of, dict(chats=0, entries=0, figures=0))[what] += number

        for root, name, mode in self.shown():
            store = store_of(root)
            chats = self.chats(root, since)
            notes = live_feed.notes_of(self.feed.sources, root)
            found = figure_days.look(root, store, now)
            for of, found_chats in chats.items():
                count(of, "chats", len(found_chats))
            for note in notes:
                count(note["day"], "entries", 1)
            for of, items in found.items():
                if items:
                    count(of, "figures", len(items))
            # What the other computers of this repository did, from the copies. No network.
            remote = exchange.others(root)
            for status in remote:
                count(status["day"], "chats", len(status["chats"]))
                count(status["day"], "entries", len(status["entries"]))
            remote = [status for status in remote if status["day"] == day]
            of_day = sorted([note for note in notes if note["day"] == day] +
                            [dict(entry, text=entry["text"] or entry["next"] or entry["decision"])
                             for status in remote for entry in status["entries"]], key=lambda note: note["at"])

            def newest(field):
                for note in reversed(of_day):
                    if note[field] and note[field] != "None":
                        return dict(text=note[field], at=note["at"], computer=note["computer"])
                return None
            computers = {note["computer"] for note in of_day}
            computers |= {status["computer"] for status in remote if status["chats"]}
            if day in chats:
                computers.add(live_feed.this_computer())
            projects.append(dict(
                key=key_of(str(root)), name=name, mode=mode, 
                chats=len(chats.get(day, ())) + sum(len(status["chats"]) for status in remote),
                computers=sorted(computers),
                entries=[{k: note[k] for k in ("at", "computer", "app", "text")} for note in of_day],
                next=newest("next"), decision=newest("decision"),
                figures=figure_days.of_day(root, store, day, found),
                folder=f"{root.name}/{figure_days.SELECTED}/{day}"))
        listed = sorted((of for of in totals if of <= today), reverse=True)[:DAYS]
        return dict(day=day, today=today, days=[dict(day=of, **totals[of]) for of in listed], projects=projects)

    def collect(self, now):
        """The figure part of the five-minute check. Never raises: the sending must go on."""
        try:
            shown = list(self.shown())
        except Exception:
            return
        for root, _, _ in shown:
            try:
                figure_days.collect(root, store_of(root), now)
            except Exception:
                pass
        try:
            for store in stores().iterdir():
                try:        # one entry that is not a store must not stop the cleaning
                    old = now - (store / "figures.sqlite").stat().st_mtime > STORE_DAYS * 86400
                except OSError:
                    old = True
                if old and store not in {store_of(root) for root, _, _ in shown}:
                    for part in ("copies", "open", "pictures"):
                        figure_days.wipe(store / part)
        except OSError:
            pass


def collect(now=None):
    Research().collect(now or time.time())


def selected_folder(root, day):
    """selected_figures/<day> of this folder, if it is there as ordinary folders."""
    try:
        parent = root / figure_days.SELECTED
        folder = parent / date.fromisoformat(day).isoformat()
        return str(folder) if figure_days.real_folder(parent) and figure_days.real_folder(folder) else None
    except (OSError, ValueError):
        return None


def save(root, day, keep, drop):
    return figure_days.save(root, store_of(root), day, keep, drop)


def figure_path(root, day, ident):
    return figure_days.path_of(root, store_of(root), day, ident)
