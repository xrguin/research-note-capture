"""The window of Project Monitor. It talks to the service that started it through stdin and stdout.

It reads no project file except the small picture of a newest figure, and it never waits on the Tk thread.
"""
import json
import math
import os
from pathlib import Path
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog

sys.path.insert(0, str(Path(__file__).resolve().parent))
import window_dialogs as dialogs  # noqa: E402
import window_research  # noqa: E402
import window_style as style  # noqa: E402
from window_style import ACCENT, ANTIGRAVITY, BAD, CLAUDE, CODEX, EDGE, GOOD, GRAY, INK, NEUTRAL, PAGE, PAPER, SOFT, TINT, TRACK, WARN, WORKING  # noqa: E402

PAGES = {'live': 'Live Monitor', 'research': 'Research', 'folders': 'Manage Folders'}
MODES = {'off': 'Off', 'summary': 'Summary', 'chat': 'Chat'}
APPS = {'claude': 'Claude Code', 'codex': 'Codex', 'antigravity': 'Antigravity'}
# The colour of an app in the Live Monitor, and the order of the tracks.
CHAT_APPS = {'claude': CLAUDE, 'codex': CODEX, 'antigravity': ANTIGRAVITY}
INTERVALS = (5, 15, 30, 60, 180, 360, 720, 1440)
ISSUE_BUTTONS = {'send_now': 'Send now', 'aside': 'Review…', 'connect': 'Connect…', 'mode': 'Manage'}
LIVE_MS, LIST_MS, STATUS_MS = 2000, 20000, 400
HERO = 108
FIGURE = (124, 84)      # the newest figure on the Live Monitor
MOST_CHATS = 20         # another computer sends no more of one day (exchange.py)


def every(minutes):
    if minutes % 1440 == 0:
        n, unit = minutes // 1440, 'day'
    elif minutes % 60 == 0:
        n, unit = minutes // 60, 'hour'
    else:
        n, unit = minutes, 'minute'
    return f'Every {n} {unit}{"" if n == 1 else "s"}'


def age(at, now=None):
    seconds = max(0, int((now or time.time()) - at))
    for limit, size, unit in ((60, 1, 's'), (3600, 60, 'min'), (86400, 3600, 'h')):
        if seconds < limit:
            return f'{seconds // size} {unit} ago'
    return f'{seconds // 86400} d ago'


def clock(at):
    return time.strftime('%H:%M', time.localtime(at))


def when(at):
    """The time, with the date if it is not from today."""
    then = time.localtime(at)
    if then[:3] == time.localtime()[:3]:
        return clock(at)
    return f'{then.tm_mday} {time.strftime("%b", then)} {clock(at)}'


def many(n):
    return f'{n} chat{"" if n == 1 else "s"}'


def computers(chats):
    """[((other, computer), {app: chats})]: this computer first, then the others by their last activity."""
    found = {}
    for chat in chats:
        app = chat.get('app') if chat.get('app') in CHAT_APPS else 'claude'
        computer = bool(chat.get('other')), chat.get('computer') or ''
        found.setdefault(computer, {}).setdefault(app, []).append(chat)

    def place(item):
        (other, name), apps = item
        last = max(chat.get('at') or 0 for same in apps.values() for chat in same)
        return other, -last if other else 0, name
    return sorted(found.items(), key=place)


def pieces(chats):
    """[(begin, end, number of chats)] on one lane. Less than two minutes between two spans is one piece."""
    out = []
    for begin, end, chat in sorted((*span, number) for number, chat in enumerate(chats) for span in chat.get('spans') or ()):
        if out and begin - out[-1][1] < 120:
            out[-1][1] = max(out[-1][1], end)
            out[-1][2].add(chat)
        else:
            out.append([begin, end, {chat}])
    return [(begin, end, len(inside)) for begin, end, inside in out]


def picture_key(figure):
    """The small copy that the service made, or the figure itself, and its time."""
    return figure.get('picture') or figure.get('path'), figure.get('at')


class Link:
    """One JSON object per line. Threads read and write, so that Tk never waits for the pipe."""

    def __init__(self, source=0, target=1):
        self.inbox, self.outbox = queue.Queue(), queue.Queue()
        self.writer = threading.Thread(target=self.write, args=(target,), daemon=True)
        self.writer.start()
        threading.Thread(target=self.read, args=(source,), daemon=True).start()

    def read(self, source):
        rest = b''
        try:
            while chunk := os.read(source, 65536):
                *lines, rest = (rest + chunk).split(b'\n')
                for line in lines:
                    try:
                        message = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(message, dict):
                        self.inbox.put(message)
        except OSError:
            pass
        self.inbox.put(None)

    def write(self, target):
        while (message := self.outbox.get()) is not None:
            data = json.dumps(message).encode() + b'\n'
            try:
                while data:
                    data = data[os.write(target, data):]
            except OSError:
                return

    def send(self, message):
        self.outbox.put(message)

    def close(self):
        self.outbox.put(None)
        self.writer.join(1)


class FolderCard(style.Card):
    """One folder on Manage Folders: name, path, the bar, the interval, the menu and a status line."""

    def __init__(self, parent, app):
        super().__init__(parent, app.ui)
        self.app, self.row, self.shown = app, None, None
        ui = app.ui
        self.bar = tk.Canvas(self, width=ui.px(206), height=ui.px(36), bg=PAPER, bd=0, highlightthickness=0)
        style.rounded(self.bar, 0, 0, ui.px(206), ui.px(36), ui.px(11), TRACK)
        self.segments = {}
        for index, (mode, caption) in enumerate(MODES.items()):
            part = style.Button(self.bar, ui, caption, lambda m=mode: app.choose_mode(self.row, m), 'segment',
                                width=(56, 80, 62)[index], height=32, value=mode, bg=TRACK)
            part.place(x=ui.px((4, 60, 140)[index]), y=ui.px(2))
            self.segments[mode] = part
        self.interval = style.Button(self, ui, '', lambda: app.interval_menu(self.row, self.interval),
                                     width=132, height=36, bg=PAPER)
        self.more = style.Button(self, ui, '•••', lambda: app.folder_menu(self.row, self.more), 'plain',
                                 width=38, height=36, bg=PAPER)
        self.aside = style.Button(self, ui, 'Review…', lambda: dialogs.aside(app, self.row), 'link', height=26,
                                  bg=PAPER)
        self.clear = style.Button(self, ui, 'Delete…', lambda: dialogs.clear_text(app, self.row), 'link', height=26, bg=PAPER)

    def show(self, row, task):
        """Draw again only if something of this folder changed."""
        busy = task if task and task.get('key') == row.get('key') else None
        state = (row, busy)
        if state != self.shown:
            self.shown, self.row = state, row
            self.render()

    def status(self):
        """A few words below the folder, by priority, or nothing. The second value marks a problem."""
        row = self.row
        mode, pending, site = row.get('mode', 'off'), row.get('pending', ''), row.get('site', '')
        aside = len(row.get('aside') or ())
        if row.get('issue'):
            return row['issue'], True
        if site == 'paused':
            return 'Paused on the website', True
        if site == 'lowered':
            return 'Chats stopped on the website', True
        if pending == 'website' or site == 'unsent':
            return 'Waiting for the website', True
        if site == 'unknown':
            return 'Not known to the website yet', True
        if pending == 'recording':
            return 'Still recording. Choose Off.', True
        if aside:
            return f'{aside} message{"" if aside == 1 else "s"} set aside', True
        if mode != 'off' and not row.get('connected'):
            return 'Not connected', False
        if mode != 'off':
            silent = [c for c in row.get('clients', '').split(',') if c in APPS and c not in row.get('observed', ())]
            asked = [APPS[c] for c in silent if c != 'antigravity']
            if asked:
                return f'Approve the hooks in {" and ".join(asked)}: /hooks', True
            if silent:
                return 'Open and trust the folder in Antigravity', True
        waiting = row.get('waiting', 0)
        return f'{waiting} message{"" if waiting == 1 else "s"} waiting' if waiting else '', False

    def paint(self, width):
        row, task, ui = self.row, self.shown[1], self.ui
        s = ui.px
        left, right = s(20), width - s(14)
        protected = row.get('protected')
        controls = s(0 if protected else 206 + 8 + 132 + 8 + 38)
        room = right - left - controls - s(14)
        name = row.get('alias') or row.get('name') or Path(row.get('path', '')).name
        path = style.tilde(row.get('path', ''))
        self.text(left, s(27), style.short(name, ui.face(16, True), room, True), 16, True)
        self.text(left, s(48), style.short(path, ui.face(12), room, True), 12, fill=GRAY)
        busy = task is not None
        if not protected:
            mode, allowed = row.get('mode'), row.get('modes') or ()
            target = task.get('mode') if busy else None
            for value, part in self.segments.items():
                part.set(selected=value == mode and target in (None, value), pending=value == target != mode,
                         dim=value not in allowed and value != mode, enabled=not busy or value == 'off' != target)
            minutes = row.get('minutes') or 60
            self.interval.set(caption=every(minutes) + '  ▾', enabled=mode != 'off' and not busy)
            self.more.set(enabled=not busy)
            self.put(self.bar, right - s(38 + 8 + 132 + 8 + 206), s(19))
            self.put(self.interval, right - s(38 + 8 + 132), s(19))
            self.put(self.more, right - s(38), s(19))
        line, problem = (f'{task["about"]}…', False) if busy else self.status()
        old = 0 if protected else row.get('old_text', 0)
        height = s(74)
        if line or old:
            self.create_line(left, s(68), width - s(20), s(68), fill='#edf0f6', tags='draw')
        y = s(84)
        color = WARN[1] if problem else GRAY
        if problem:
            self.create_oval(left, y - s(3), left + s(7), y + s(4), fill='#d98a1f', outline='', tags='draw')
        start = left + (s(14) if problem else 0)
        review = bool(row.get('aside')) and line.endswith('set aside') and not busy
        lines = style.wrapped(line, ui.face(13), width - s(20) - start - (s(90) if review else 0)) if line else []
        for index, part in enumerate(lines):
            self.text(start, y + s(18) * index, part, fill=color)
        if review:
            self.put(self.aside, start + ui.face(13).measure(lines[0]) + s(6), y, 'w')
        else:
            self.hide(self.aside)
        if lines:
            y += s(18) * len(lines)
            height = y - s(2)
        if old:
            self.clear.set(enabled=not busy)
            said = f'{old} old chat text{"" if old == 1 else "s"}'
            self.text(left, y, said, 13, fill=GRAY)
            self.put(self.clear, left + ui.face(13).measure(said) + s(6), y, 'w')
            height = y + s(16)
        else:
            self.hide(self.clear)
        return height


class LiveCard(style.Card):
    """One watched folder on the Live Monitor."""

    def __init__(self, parent, app):
        super().__init__(parent, app.ui)
        self.app, self.data, self.day_end = app, None, None
        self.ages, self.lanes, self.buttons = [], [], {}
        self.figure_button = style.Button(self, app.ui, 'Open', lambda: app.open('figure', self.data['key']),
                                          'link', height=26, bg=PAPER)
        self.draws = 0
        self.tag_bind('piece', '<Enter>', self.hover)
        self.tag_bind('piece', '<Leave>', lambda _: self.delete('tip'))

    def show(self, data, day_end):
        if (data, day_end) != (self.data, self.day_end):
            self.data, self.day_end = data, day_end
            self.render()

    def tick(self, now):
        for item, at, form in self.ages:
            text = form.format(age(at, now))
            if self.itemcget(item, 'text') != text:
                self.itemconfigure(item, text=text)

    def hover(self, _):
        item = self.find_withtag('current')
        for piece, text in self.lanes:
            if item and piece == item[0]:
                self.tip(piece, text)

    def tip(self, piece, text):
        """The times of a piece of the timeline, drawn inside the card."""
        s, face = self.ui.px, self.ui.face(12)
        self.delete('tip')
        x1, y1, x2, _ = self.bbox(piece)
        half = face.measure(text) / 2 + s(9)
        x = max(half + s(4), min(self.drawn - half - s(4), (x1 + x2) / 2))
        style.rounded(self, x - half, y1 - s(27), x + half, y1 - s(5), s(7), INK, tags='tip')
        self.create_text(x, y1 - s(16), text=text, fill=PAPER, font=face, tags='tip')

    def paint(self, width):
        ui, data = self.ui, self.data
        s = ui.px
        self.draws += 1
        self.ages, self.lanes = [], []
        self.delete('tip')
        left, right = s(20), width - s(20)
        issues = data.get('issues') or []
        # Header: name and mode at the left, the sendings and the number of issues at the right.
        y = s(28)
        label = f'{len(issues)} issue{"" if len(issues) == 1 else "s"}'
        used = self.pill(right, y, label, WARN if issues else GOOD, 'e')
        sent, following = data.get('sent'), data.get('next')
        sending = (f'Sent {when(sent)}' if sent else 'Nothing sent yet') + (f' · next {when(following)}' if following else '')
        if data.get('pending') == 'website':
            sending = 'Waiting for the website'
        elif data.get('pending') == 'recording':
            sending = 'Still recording'
        self.text(right - used - s(12), y, sending, 12, fill=GRAY, anchor='e')
        taken = used + s(12) + ui.face(12).measure(sending) + s(12)
        mode = MODES.get(data.get('mode'), 'Not known')
        pill = ui.face(12, True).measure(mode) + s(18)
        name = style.short(data.get('name', ''), ui.face(16, True), right - left - taken - pill - s(10), True)
        self.text(left, y, name, 16, True)
        self.pill(left + ui.face(16, True).measure(name) + s(10), y, mode,
                  (TINT, ACCENT) if data.get('mode') == 'chat' else NEUTRAL)
        y = s(48)
        goal = data.get('goal')
        if goal:
            style.rounded(self, left, y, right, y + s(34), s(9), SOFT)
            steps = f'{goal["done"]}/{goal["of"]} steps' if goal.get('of') else ''
            space = ui.face(12, True).measure(steps) + s(40) if steps else s(24)
            self.text(left + s(12), y + s(17), style.short('Goal: ' + goal.get('text', ''), ui.face(13, True),
                                                           right - left - space), 13, True)
            if steps:
                self.text(right - s(12), y + s(17), steps, 12, True, ACCENT, 'e')
            y += s(34)
        y = self.timeline(y + s(20), left, right, data.get('chats') or [])
        figure, latest = data.get('figure'), data.get('latest')
        if figure or latest:
            y = self.results(y, left, right, figure, latest)
        if not figure:
            self.hide(self.figure_button)
        used_buttons = set()
        for index, issue in enumerate(issues):
            y += s(8)
            do = issue.get('do') if issue.get('do') in ISSUE_BUTTONS else None
            button = None
            if do:
                button = self.buttons.get((index, do))
                if button is None:
                    button = self.buttons[index, do] = style.Button(
                        self, ui, ISSUE_BUTTONS[do], lambda d=do: self.app.issue(self.data['key'], d), height=30, bg=WARN[0])
                used_buttons.add((index, do))
            room = right - left - s(28) - (button.fit(button.caption) + s(12) if button else 0)
            lines = style.wrapped(issue.get('text', ''), ui.face(13), room, 3)
            height = max(s(40), s(18) * len(lines) + s(18))
            style.rounded(self, left, y, right, y + height, s(9), WARN[0])
            for number, part in enumerate(lines):
                self.text(left + s(14), y + height / 2 + s(18) * (number - (len(lines) - 1) / 2), part, fill=WARN[1])
            if button:
                self.put(button, right - s(6), y + height / 2, 'e')
            y += height
        for key, button in self.buttons.items():
            if key not in used_buttons:
                self.hide(button)
        return y + s(18)

    def timeline(self, y, left, right, chats):
        """One row per computer: state and name, a track per app, the number of its chats and what goes on."""
        ui = self.ui
        s = ui.px
        if not chats:
            self.text(left, y, 'No chats today', 13, fill=GRAY)
            return y + s(14)
        rows = computers(chats)
        used = [app for app in CHAT_APPS if any(app in apps for _, apps in rows)]
        x = left
        for app in used:
            style.rounded(self, x, y - s(5), x + s(10), y + s(5), s(2), CHAT_APPS[app])
            self.text(x + s(16), y, APPS[app], 12, fill=GRAY)
            x += s(30) + ui.face(12).measure(APPS[app])
        y += s(16)
        now = time.time()
        starts = [a for c in chats for a, _ in c.get('spans') or ()]
        first = time.localtime(min(starts, default=now))
        start = time.mktime((first.tm_year, first.tm_mon, first.tm_mday, first.tm_hour, 0, 0, 0, 0, -1))
        end = self.day_end
        start = min(start, end - 4*3600)
        # The names of the computers get the room they need, up to a quarter of the card.
        longest = max(ui.face(13, True).measure(computer) for (_, computer), _ in rows)
        names = max(s(130), min(s(230), (right - left) // 4, longest + s(24)))
        texts = max(s(150), min(s(230), (right - left) // 5))
        x1, x2 = left + names, right - texts
        room = right - x2 - s(12)

        def place(at):
            return x1 + (x2 - x1) * max(0, min(1, (at - start) / (end - start)))
        # Every row has the same tracks, and is as high as the two lines at its right need.
        height = max(s(40), s(10) * len(used) + s(14))
        for (other, computer), apps in rows:
            middle = y + height / 2
            here = [chat for same in apps.values() for chat in same]
            busy = max((c for c in here if c.get('busy')), key=lambda c: c.get('at') or 0, default=None)
            self.create_oval(left, middle - s(4), left + s(8), middle + s(4), width=s(1.5), tags='draw',
                             fill=WORKING if busy else PAPER, outline=WORKING if busy else '#aab2c6')
            name = style.short(computer, ui.face(13, True), names - s(22), True)
            cut = name != computer
            title = self.text(left + s(15), middle, name, 13, True, tags=('draw', 'piece') if cut else 'draw')
            if cut:
                self.lanes.append((title, computer))
            for number, app in enumerate(used):
                track = middle + s(10) * (number - (len(used) - 1) / 2)
                self.create_line(x1, track, x2, track, fill='#eef1f6', tags=('draw', 'lane'))
                same = apps.get(app, ())
                for begin, finish, number_of in pieces(same):
                    a = place(begin)
                    b = min(x2, max(a + s(3), place(finish)))
                    piece = self.create_rectangle(a, track - s(3.5), b, track + s(3.5), tags=('draw', 'piece'),
                                                  outline='', fill=CHAT_APPS[app])
                    self.lanes.append((piece, f'{APPS[app]} · {many(number_of)} · {clock(begin)} – {clock(finish)}'))
            self.text(x2 + s(12), middle - s(8), f'{MOST_CHATS}+ chats' if other and len(here) >= MOST_CHATS else many(len(here)), 13)
            at = max(c.get('at') or 0 for c in here)
            if busy:
                doing = busy.get('doing')
                said = 'working' if doing in (None, '', 'finished its turn', 'idle') else doing
            else:
                said = age(at, now) if at else ''
            item = self.text(x2 + s(12), middle + s(9), style.short(said, ui.face(12), room), 12, fill=GRAY)
            if at and not busy:
                self.ages.append((item, at, '{}'))
            y += height
        hours = round((end - start) / 3600)
        stride = next((n for n in (1, 2, 3, 4, 6, 8, 12, 24) if (x2 - x1) * n / max(1, hours) >= s(52)), 24)
        for hour in range(0, hours + 1, stride):
            x = place(start + hour*3600)
            self.create_line(x, y + s(1), x, y + s(5), fill='#c3cadb', tags='draw')
            anchor = 'n' if 0 < hour < hours else ('nw' if hour == 0 else 'ne')
            self.text(x, y + s(6), clock(start + hour*3600), 11, fill=GRAY, anchor=anchor)
        return y + s(22)

    def results(self, y, left, right, figure, latest):
        """The newest figure of today and the latest note, side by side."""
        ui = self.ui
        s = ui.px
        y += s(10)
        self.create_line(left, y, right, y, fill='#edf0f6', tags='draw')
        y += s(12)
        half = left + (right - left) * 46 // 100
        height = s(36)
        if figure:
            picture = self.app.picture(figure)
            x = left
            if picture:
                wide, height = s(FIGURE[0] + 8), s(FIGURE[1] + 8)
                style.rounded(self, x, y, x + wide, y + height, s(8), PAPER, EDGE)
                self.create_image(x + wide / 2, y + height / 2, image=picture, tags='draw')
                x += wide + s(14)
            space = (half - x - s(16)) if latest else right - x
            self.text(x, y + s(8), style.short(figure.get('name', ''), ui.face(13, True), space, True), 13, True)
            item = self.text(x, y + s(28), age(figure['at']), 12, fill=GRAY)
            self.ages.append((item, figure['at'], '{}'))
            self.put(self.figure_button, x - s(7), y + s(38), 'nw')
            height = max(height, s(64))
        if latest:
            x = half if figure else left
            head = ' · '.join(filter(None, (latest.get('computer'), when(latest['at']))))
            self.text(x, y + s(8), style.short(head, ui.face(12), right - x), 12, fill=GRAY)
            lines = style.wrapped(latest.get('text', ''), ui.face(13), right - x, 2)
            for number, part in enumerate(lines):
                self.text(x, y + s(28) + s(18) * number, part)
            height = max(height, s(30) + s(18) * len(lines))
        return y + height


class App:
    def __init__(self, root, link, choose=None):
        self.root, self.link = root, link
        self.ui = ui = style.Theme(root)
        self.choose = choose or (lambda: filedialog.askdirectory(parent=root, title='Choose a project folder',
                                                                 mustexist=True))
        s = ui.px
        self.rows, self.live, self.review, self.probed = [], None, None, False
        self.page, self.chosen, self.task, self.dialog, self.ended = None, False, None, None, False
        self.later = {}     # folders switched off while something else worked
        self.computer, self.serial, self.pending, self.timers = 'This computer', 0, {}, {}
        self.naming = None
        self.listing, self.again, self.living, self.after_list, self.pictures = False, False, False, [], {}
        self.folder_cards, self.live_cards, self.closed = {}, {}, False
        root.title('Project Monitor')
        style.prepare(root)

        self.hero = ui.canvas(root, 400, HERO, bg=PAGE)
        self.hero.pack(fill='x')
        self.tabs = tk.Canvas(self.hero, width=s(370), height=s(38), bg=PAGE, bd=0, highlightthickness=0)
        style.rounded(self.tabs, 0, 0, s(370), s(38), s(12), TRACK)
        self.tab_buttons = {}
        for index, (page, caption) in enumerate(PAGES.items()):
            button = style.Button(self.tabs, ui, caption, lambda p=page: self.show_page(p, True), 'tab',
                                  width=(122, 100, 138)[index], height=34, name='tab_' + page, bg=TRACK)
            button.place(x=s((3, 127, 229)[index]), y=s(2))
            self.tab_buttons[page] = button
        self.hero.bind('<Configure>', lambda _: self.draw_hero())

        foot = tk.Frame(root, bg=PAPER)
        foot.pack(side='bottom', fill='x')
        tk.Frame(root, bg=EDGE, height=1).pack(side='bottom', fill='x')
        self.uninstall = style.Button(foot, ui, 'Uninstall…', lambda: dialogs.removal(self), 'plain', name='uninstall')
        links = tk.Frame(foot, bg=PAPER)
        links.pack(side='right', padx=(0, s(20)), pady=s(5))
        style.Button(links, ui, 'Help', lambda: dialogs.help(self), 'plain').pack(side='left')
        style.Button(links, ui, 'Website ↗', lambda: self.open('website'), 'plain').pack(side='left')
        self.note = ui.label(foot, '', 13, fg=GRAY)
        self.note.configure(anchor='center', justify='center')
        self.note.pack(side='right', fill='both', expand=True, padx=s(10))
        self.note.bind('<Configure>', lambda e: self.note.configure(wraplength=max(s(200), e.width - 8)))

        self.warning = ui.label(root, 'Clicks may get lost. Install the current Python from python.org.',
                                13, fg=WARN[1])
        self.warning.configure(bg=WARN[0], anchor='center', pady=s(6))

        self.body = tk.Frame(root, bg=PAGE)
        self.body.pack(fill='both', expand=True)
        self.views = {page: tk.Frame(self.body, bg=PAGE) for page in PAGES if page != 'research'}
        self.loading = ui.label(self.body, 'Loading…', 14, fg=GRAY)
        self.loading.pack(pady=s(40))

        view = self.views['folders']
        head = tk.Frame(view, bg=PAGE)
        head.pack(fill='x', padx=s(28), pady=(0, s(10)))
        self.count = ui.label(head, '', 13, fg=GRAY)
        self.count.pack(side='left')
        self.add = style.Button(head, ui, '+  Add folder', self.add_folder, 'primary', height=36, name='add')
        self.add.pack(side='right')
        self.exclusive = ui.label(view, 'This login has an exclusive sender. Other folders cannot connect.', 13,
                                  fg=WARN[1])
        self.exclusive.configure(bg=WARN[0], pady=s(6), anchor='center')
        self.name_line = tk.Frame(view, bg=PAGE)
        self.name_text = ui.label(self.name_line, '', 13, fg=GRAY)
        self.name_text.pack(side='left')
        self.name_button = style.Button(self.name_line, ui, 'Rename…',
                                        lambda: dialogs.computer_name(self, self.naming['name']), 'link', height=26,
                                        name='computer_name')
        self.name_button.pack(side='left', padx=s(8))
        self.folder_list = style.Scroller(view, ui)
        self.folder_list.pack(fill='both', expand=True)
        self.empty = tk.Frame(self.folder_list.body, bg=PAGE)
        ui.label(self.empty, 'No folders yet', 17, True).pack(pady=(s(46), s(6)))

        view = self.views['live']
        self.live_list = style.Scroller(view, ui)
        self.live_list.pack(fill='both', expand=True)
        self.watched = tk.Frame(self.live_list.body, bg=PAGE)
        self.watched.pack(fill='x')
        self.off_line = ui.label(self.live_list.body, '', 13, fg=GRAY)
        self.quiet = tk.Frame(self.live_list.body, bg=PAGE)
        ui.label(self.quiet, 'Every folder is off', 17, True).pack(pady=(s(46), s(6)))
        style.Button(self.quiet, ui, 'Manage folders', lambda: self.show_page('folders', True)).pack(pady=s(14))
        self.live_waiting = ui.label(self.live_list.body, 'Loading…', 14, fg=GRAY)
        self.live_waiting.pack(pady=s(40))
        self.research = self.views['research'] = window_research.ResearchPage(self.body, self)
        root.scroller = None

        self.menu = tk.Menu(root, tearoff=False, bg=PAPER, fg=INK, activebackground=TINT, activeforeground=INK,
                            bd=1, relief='solid', font=ui.face(13))
        for event in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
            root.bind_all(event, self.wheel)
        if tk.TkVersion >= 8.7:
            root.bind_all('<TouchpadScroll>', self.touchpad)
        root.bind_all('<FocusIn>', self.reveal, add='+')
        root.protocol('WM_DELETE_WINDOW', self.close)
        if root.tk.call('tk', 'windowingsystem') == 'aqua':
            root.createcommand('::tk::mac::Quit', self.close)
        self.rounds = 0
        self.pump()
        self.tick()
        self.schedule('list', LIST_MS, self.periodic)
        self.refresh()

    # ---- the pipe ----
    def schedule(self, name, ms, call):
        if name in self.timers:
            self.root.after_cancel(self.timers[name])
        self.timers[name] = self.root.after(ms, call)

    def pump(self):
        if self.ended or self.closed:
            return
        self.schedule('pump', 15, self.pump)    # First: a fault in one answer must not stop the others.
        while not self.ended and not self.closed:
            try:
                message = self.link.inbox.get_nowait()
            except queue.Empty:
                break
            try:
                self.take(message)
            except Exception:
                if not self.closed:
                    self.root.report_callback_exception(*sys.exc_info())

    def take(self, message):
        if message is None:
            self.end('Project Monitor stopped. Open it again.')
        elif 'hello' in message:
            self.hello(message['hello'])
        elif message.get('event') == 'raise':
            self.raise_window()
        elif message.get('event') == 'close':
            self.close()
        elif reply := self.pending.pop(message.get('id'), None):
            reply(message.get('data') or {}, message.get('error'))

    def call(self, action, reply=None, **fields):
        self.serial += 1
        if reply:
            self.pending[self.serial] = reply
        self.link.send(dict(id=self.serial, action=action, **fields))

    def hello(self, data):
        self.computer = str(data.get('computer') or self.computer)
        self.draw_hero()
        if data.get('tk_old'):
            self.warning.pack(fill='x', before=self.body, padx=self.ui.px(28), pady=(0, self.ui.px(8)))

    def raise_window(self):
        self.root.deiconify()
        self.root.lift()
        (self.dialog.top if self.dialog else self.root).focus_force()

    def close(self):
        """Close at once. The service sees the end of the pipe and finishes what it does."""
        if self.closed:
            return
        self.stop()
        self.root.destroy()

    def stop(self):
        self.closed = True
        for timer in self.timers.values():
            self.root.after_cancel(timer)
        self.timers.clear()
        events = ['<MouseWheel>', '<Button-4>', '<Button-5>', '<FocusIn>']
        for event in events + (['<TouchpadScroll>'] if tk.TkVersion >= 8.7 else []):
            self.root.unbind_all(event)

    def end(self, message):
        """Nothing can be done in this window any more."""
        self.ended = True
        if self.dialog:
            self.dialog.close()
        for child in self.root.winfo_children():
            if child is not self.menu and not isinstance(child, tk.Toplevel):
                child.pack_forget()
        ui, s = self.ui, self.ui.px
        screen = tk.Frame(self.root, bg=PAGE, name='ended')
        screen.pack(expand=True)
        mark = ui.canvas(screen, 44, 44)
        ui.mark(mark, 0, 0, 43)
        mark.pack(pady=(0, s(16)))
        text = ui.label(screen, message, 15, True, wrap=520)
        text.configure(justify='center')
        text.pack()
        self.close_button = style.Button(screen, ui, 'Close', self.close, 'primary', width=110, height=36)
        self.close_button.pack(pady=s(18))
        self.close_button.focus_set()

    # ---- pages ----
    def draw_hero(self):
        c, ui, s = self.hero, self.ui, self.ui.px
        width = c.winfo_width()
        if width < 50:
            return
        c.delete('draw')
        ui.wave(c, width, HERO, 'draw')
        ui.mark(c, s(28), s(18))
        c.create_text(s(66), s(32), text='Project Monitor', font=ui.face(15, True), fill=INK, anchor='w', tags='draw')
        x = s(66) + ui.face(15, True).measure('Project Monitor') + s(10)
        c.create_text(x, s(33), text=style.short(self.computer, ui.face(12), width - x - s(420)),
                      font=ui.face(12), fill=GRAY, anchor='w', tags='draw')
        c.create_text(s(28), s(80), text=PAGES.get(self.page, ''), font=ui.face(26, True), fill=INK, anchor='w',
                      tags='draw')
        c.delete('tabs')
        c.create_window(width - s(28), s(14), window=self.tabs, anchor='ne', tags='tabs')

    def show_page(self, page, by_user=False):
        self.chosen = self.chosen or by_user
        if page == self.page or self.ended:
            return
        self.page = page
        for name, button in self.tab_buttons.items():
            button.set(selected=name == page)
        self.loading.pack_forget()
        for name, view in self.views.items():
            if name != page:
                view.pack_forget()
        self.views[page].pack(fill='both', expand=True)
        if page == 'folders':
            self.uninstall.pack(side='left', padx=(self.ui.px(20), 0), pady=self.ui.px(5), before=self.note)
        else:
            self.uninstall.pack_forget()
        self.root.scroller = {'folders': self.folder_list, 'research': self.research}.get(page, self.live_list)
        self.draw_hero()
        if page == 'live':
            self.watch()
        elif page == 'research':
            self.research.shown()
        elif by_user:
            self.refresh()

    def notice(self, message='', error=False):
        self.note.configure(text=message, fg=BAD[1] if error else GRAY)
        if 'note' in self.timers:
            self.root.after_cancel(self.timers.pop('note'))
        if message and not error and not self.task:
            self.schedule('note', 9000, lambda: self.note.configure(text=''))

    def wheel(self, event):
        if event.num in (4, 5):
            pixels = -40 if event.num == 4 else 40
        elif sys.platform == 'darwin' and tk.TkVersion < 8.7:
            pixels = -event.delta * 8
        else:
            pixels = -event.delta / 3
        self.scroll(event.widget, pixels)

    def touchpad(self, event):
        # Two-finger scrolling arrives in pixels from Tk 8.7 on.
        dy = int(self.root.tk.splitlist(self.root.tk.call('tk::PreciseScrollDeltas', event.delta))[1])
        self.scroll(event.widget, -dy * self.ui.scale)

    def scroll(self, widget, pixels):
        if isinstance(widget, tk.Misc) and (area := getattr(widget.winfo_toplevel(), 'scroller', None)):
            getattr(area, 'at', lambda _: area)(widget).scroll(pixels)

    def reveal(self, event):
        if isinstance(event.widget, tk.Misc) and (area := getattr(event.widget.winfo_toplevel(), 'scroller', None)):
            getattr(area, 'at', lambda _: area)(event.widget).reveal(event.widget)

    # ---- the folder list ----
    def periodic(self):
        self.schedule('list', LIST_MS, self.periodic)
        self.rounds += 1
        # The Live Monitor shows the problems of this list too, so it is asked for there as well, less often.
        if ((self.page == 'folders' or self.page == 'live' and self.rounds % 4 == 0)
                and not self.task and not self.dialog and self.root.winfo_viewable()):
            self.refresh()

    def refresh(self, then=None):
        """Ask for the folders. `then` runs after an answer that was asked for after this call."""
        if then:
            self.after_list.append(then)
        if self.listing:
            self.again = True
            return
        if self.task:
            return
        self.listing, self.again = True, False
        self.call('list', self.listed)

    def listed(self, data, error):
        self.listing = False
        if self.again:
            self.again = False
            return self.refresh()
        waiting, self.after_list = self.after_list, []
        if error:
            self.notice(error, True)
            if self.page is None:
                self.show_page('folders')
        else:
            self.rows, self.review = data.get('rows', []), data.get('review')
            self.naming = data.get('computer')
            self.draw_folders()
            if not self.chosen and self.page is None:
                watched = any(row.get('mode') in ('summary', 'chat') for row in self.rows)
                self.show_page('live' if watched else 'folders')
                if not watched:
                    self.watch()
            if data.get('setupProbe') and not self.probed:
                # Setup waits for this: the first list is drawn by now.
                self.probed = True
                self.schedule('ready', 60, lambda: self.call('ready'))
        for then in waiting:
            then(error)

    def row(self, key):
        return next((row for row in self.rows if row.get('key') == key), None)

    def draw_folders(self):
        s = self.ui.px
        number = len(self.rows)
        self.count.configure(text=f'{number} folder{"" if number == 1 else "s"}' if number else '')
        keys = [row['key'] for row in self.rows]
        for key in list(self.folder_cards):
            if key not in keys:
                self.folder_cards.pop(key).destroy()
        order = list(self.folder_cards)
        for row in self.rows:
            card = self.folder_cards.get(row['key'])
            if card is None:
                card = self.folder_cards[row['key']] = FolderCard(self.folder_list.body, self)
            card.show(row, self.later.get(row['key']) or self.task and dict(self.task))
        if order != keys:
            self.folder_cards = {key: self.folder_cards[key] for key in keys}
            for card in self.folder_cards.values():
                card.pack_forget()
            for card in self.folder_cards.values():
                card.pack(fill='x', padx=s(27), pady=(0, s(10)))
        if keys:
            self.empty.pack_forget()
        else:
            self.empty.pack(fill='x')
        if any(row.get('protected') for row in self.rows):
            self.exclusive.pack(fill='x', padx=s(28), pady=(0, s(10)), before=self.folder_list)
        else:
            self.exclusive.pack_forget()
        # Asked once, as soon as a folder can take part in the exchange between computers.
        if self.naming and not self.naming.get('asked') and any(row.get('connected') for row in self.rows):
            self.name_text.configure(text=f'Other computers see “{self.naming["name"]}”')
            self.name_line.pack(fill='x', padx=s(28), pady=(0, s(10)), before=self.folder_list)
        else:
            self.name_line.pack_forget()

    # ---- the Live Monitor ----
    def watch(self):
        """Ask for the live data now and then every two seconds while the page is shown."""
        if not self.living:
            self.living = True
            self.call('live', self.lived)
        self.schedule('live', LIVE_MS, self.again_live)

    def again_live(self):
        if self.page == 'live' and self.root.winfo_viewable():
            self.watch()
        elif self.page == 'live':
            self.schedule('live', LIVE_MS, self.again_live)

    def lived(self, data, error):
        self.living = False
        if not error:
            self.live = data
            self.draw_live()

    def draw_live(self):
        s = self.ui.px
        folders = self.live.get('folders') or []
        self.live_waiting.pack_forget()
        keys = [folder['key'] for folder in folders]
        for key in list(self.live_cards):
            if key not in keys:
                self.live_cards.pop(key).destroy()
        order = list(self.live_cards)
        # The timeline ends at the next full hour, which changes its scale once an hour.
        day_end = math.ceil((time.time() + 60) / 3600) * 3600
        for folder in folders:
            card = self.live_cards.get(folder['key'])
            if card is None:
                card = self.live_cards[folder['key']] = LiveCard(self.watched, self)
            card.show(folder, day_end)
        if order != keys:
            self.live_cards = {key: self.live_cards[key] for key in keys}
            for card in self.live_cards.values():
                card.pack_forget()
            for card in self.live_cards.values():
                card.pack(fill='x', padx=s(27), pady=(0, s(12)))
        off = self.live.get('off') or []
        if off:
            text = style.short('Off: ' + ', '.join(off), self.ui.face(13),
                               max(s(400), self.root.winfo_width() - s(70)))
            if self.off_line['text'] != text:
                self.off_line.configure(text=text)
            if not self.off_line.winfo_manager():
                self.off_line.pack(anchor='w', padx=s(30), pady=(s(2), s(14)))
        else:
            self.off_line.pack_forget()
        if folders:
            self.quiet.pack_forget()
        elif not self.quiet.winfo_manager():
            self.quiet.pack(fill='x', before=self.watched)

    def tick(self):
        self.schedule('tick', 1000, self.tick)
        if self.page == 'live':
            now = time.time()
            for card in self.live_cards.values():
                card.tick(now)

    def picture(self, figure):
        """The small picture of a figure, read once per version of the file."""
        key = picture_key(figure)
        if key not in self.pictures:
            shown = [picture_key(folder['figure']) for folder in (self.live or {}).get('folders', ()) if folder.get('figure')]
            self.pictures = {old: image for old, image in self.pictures.items() if old in shown}
            self.pictures[key] = style.small_picture(self.root, key[0], self.ui.px(FIGURE[0]), self.ui.px(FIGURE[1]))
        return self.pictures[key]

    # ---- actions ----
    def run(self, about, action, **fields):
        """A change. Only one runs at a time, and the pages stay usable meanwhile. Off does not wait."""
        if self.task:
            leaving = self.asked['action'] == 'uninstall' or (
                self.asked['action'] in ('remove', 'forget') and self.asked['key'] == fields.get('key'))
            if fields.get('mode') == 'off' and not leaving:
                self.later[fields['key']] = dict(about=about, key=fields['key'], mode='off')
                self.draw_folders()
                self.halt(fields['key'])
                return True
            self.notice('Still working. Please wait.', True)
            return False
        if action in ('mode', 'remove', 'forget'):      # another action of the folder does not do what Off does
            self.later.pop(fields['key'], None)
        self.task = dict(about=about, key=fields.get('key'), mode=fields.get('mode') if action == 'mode' else None)
        self.asked = dict(action=action, **fields)
        self.notice(about + '…')
        self.draw_folders()
        self.research.tasked()
        self.call(action, self.follow, **fields)
        return True

    def halt(self, key):
        """Off while another action works. Recording stops at once, the rest follows when that action is done."""
        def halted(_, error):
            if error:       # a hook or the sender held the folder for three seconds
                self.schedule('halt ' + key, 1000, lambda: key in self.later and self.halt(key))
        self.call('halt', halted, key=key, confirmed=True)

    def go_on(self, problem=None):
        while self.later and not self.task and not self.dialog and not self.ended:
            key, later = next(iter(self.later.items()))
            del self.later[key]
            if self.row(key):
                self.run(later['about'], 'mode', key=key, mode='off', confirmed=True)
                self.asked['problem'] = problem     # of the action before, which would be gone from the screen

    def follow(self, data, error):
        if not error and data.get('state') == 'busy':
            self.schedule('status', STATUS_MS, lambda: self.call('status', self.follow))
            if data.get('pair') or data.get('enrolling'):
                dialogs.pairing(self, data.get('pair'))
            return
        error = error or data.get('error')
        asked, self.task = self.asked, None
        if asked['action'] in ('mode', 'send_now') and asked['key'] in self.later:
            data, error = {}, None      # Off was chosen since and ended it. What became of it says nothing any more.
        elif asked['action'] == 'mode' and not error and not data.get('ask'):
            # The service has done it. The list that says so comes later, or not at all.
            self.rows = [dict(row, mode=asked['mode'], pending='') if row['key'] == asked['key'] else row
                         for row in self.rows]
        if self.dialog and self.dialog.kind in ('pairing', 'busy'):
            self.dialog.close()
        self.draw_folders()
        self.research.finished(asked, error)
        if error:
            self.notice(error, True)
        elif data.get('uninstalled'):
            return self.end(data.get('message') or 'Uninstalled.')
        elif data.get('picked'):
            self.notice()
            dialogs.add_folder(self, data['picked'])
            return
        elif data.get('ask'):
            self.notice()
            if row := self.row(asked['key']):
                dialogs.waiting(self, row, asked['mode'], data['ask'].get('waiting', 0))
        else:
            self.notice(asked.get('problem') or data.get('message', ''), bool(asked.get('problem')))
        reopen = asked['action'] in ('retry_chat', 'keep_chat') and not error
        self.refresh((lambda _: self.reopen(asked['key'])) if reopen else None)
        self.go_on(error or asked.get('problem'))
        if self.page == 'live':
            self.watch()

    def reopen(self, key):
        """Go on with the chats set aside while some are left."""
        row = self.row(key)
        if row and row.get('aside') and not self.dialog:
            dialogs.aside(self, row)

    def add_folder(self):
        if self.task:
            return self.notice('Still working. Please wait.', True)
        path = self.choose()
        if path:
            self.run('Checking the folder', 'picked', path=str(path))

    def choose_mode(self, row, mode):
        # Off again finishes an Off that was cut off or whose question was cancelled.
        if mode == row.get('mode') and not row.get('pending') and mode != 'off':
            return
        if mode not in (row.get('modes') or ()) and mode != row.get('mode'):
            # A problem that leaves at most Off is the reason: unreadable ([]) or, say, an old helper (['off']).
            stuck = not {'summary', 'chat'} & set(row.get('modes') or ())
            return self.notice(row['issue'] if row.get('issue') and stuck else
                               'Connect this folder first (•••).' if not row.get('connected')
                               else f'{MODES[mode]} is not available now.', True)
        if mode == 'chat' and row.get('mode') != 'chat':
            return dialogs.chat(self, row)
        self.set_mode(row, mode)

    def set_mode(self, row, mode, **extra):
        self.run(f'Setting {row["alias"]} to {MODES[mode]}', 'mode', key=row['key'], mode=mode,
                 confirmed=True, **extra)

    def popup(self, anchor, entries):
        self.menu.delete(0, 'end')
        for entry in entries:
            if entry is None:
                self.menu.add_separator()
            else:
                self.menu.add_command(label=entry[0], command=entry[1])
        try:
            self.menu.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height())
        finally:
            self.menu.grab_release()

    def interval_menu(self, row, anchor):
        values = sorted(set(INTERVALS) | {row.get('minutes') or 60})

        def choose(minutes):
            if minutes != row.get('minutes'):
                self.run(f'Changing the interval of {row["alias"]}', 'interval', key=row['key'],
                         minutes=minutes, confirmed=True)
        self.popup(anchor, [(('✓ ' if value == row.get('minutes') else '    ') + every(value),
                             lambda v=value: choose(v)) for value in values])

    def folder_menu(self, row, anchor):
        key = row['key']
        entries = [('Show folder', lambda: self.open('folder', key))]
        if row.get('registered'):
            entries.append(('Open on the website', lambda: self.open('website', key)))
        if not row.get('connected') and not row.get('issue') and not any(r.get('protected') for r in self.rows):
            entries.append(('Connect…', lambda: dialogs.connect(self, row)))
        if row.get('connected') and row.get('mode') != 'off':
            entries.append(('Send now', lambda: self.send_now(key)))
        entries.append(('Recording apps…', lambda: dialogs.apps(self, row)))
        if row.get('aside'):
            entries.append(('Review messages…', lambda: dialogs.aside(self, row)))
        entries.append(('Update helper…', lambda: dialogs.confirm(self, row, 'update')))
        entries.append(None)
        if not row.get('registered') and not row.get('clients'):
            entries.append(('Remove from list…', lambda: dialogs.confirm(self, row, 'forget')))
        entries.append(('Remove project…', lambda: dialogs.removal(self, row)))
        self.popup(anchor, entries)

    def send_now(self, key):
        row = self.row(key) or {}
        self.run(f'Sending {row.get("alias", "")}', 'send_now', key=key, confirmed=True)

    def open(self, what, key=''):
        self.call('open', lambda data, error: error and self.notice(error, True), what=what, key=key)

    def issue(self, key, do):
        """The button next to a problem on the Live Monitor."""
        if do == 'send_now':
            return self.send_now(key)
        if do not in ('aside', 'connect'):
            return self.show_page('folders', True)

        def open_dialog(error):
            row = self.row(key)
            if error or not row or self.dialog:
                return
            if do == 'connect':
                dialogs.connect(self, row)
            elif row.get('aside'):
                dialogs.aside(self, row)
            else:
                self.show_page('folders', True)
        self.refresh(open_dialog)     # The list may be older than the Live Monitor.


def main():
    link = Link()
    sys.stdout = sys.stderr     # Only protocol lines may reach the service.
    if sys.platform == 'win32':
        import ctypes
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    root = tk.Tk(className='project-monitor')
    root.withdraw()
    app = App(root, link)
    ui = app.ui
    width = min(ui.px(1040), root.winfo_screenwidth() - 32)
    height = min(ui.px(760), root.winfo_screenheight() - 84)
    root.geometry(f'{width}x{height}+{max(0, (root.winfo_screenwidth() - width) // 2)}'
                  f'+{max(0, (root.winfo_screenheight() - height) // 3)}')
    root.minsize(min(ui.px(760), width), min(ui.px(560), height))
    try:
        root.icon = tk.PhotoImage(master=root, file=str(Path(__file__).with_name('icon.png')))
        root.iconphoto(True, root.icon)
    except tk.TclError:
        pass    # the window also works without its icon
    root.deiconify()
    root.mainloop()
    link.close()


if __name__ == '__main__':
    main()
