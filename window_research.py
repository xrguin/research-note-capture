"""The Research page: what was done on a chosen day in each folder, and the figures of that day to keep.

The data come from the request `research`. Only the small pictures are read here, one in each idle step, and
long lists are drawn piece by piece, so that the window stays usable.
"""
from collections import deque
from datetime import date, timedelta
import math
import os
import time
import tkinter as tk

import window_style as style
from window_style import ACCENT, DEEP, EDGE, FOCUS, GRAY, INK, NEUTRAL, PAGE, PAPER, RIM, SOFT, TINT, TRACK, WARN

REFRESH_MS = 30000
SOON_MS = 1200          # the service still makes small pictures
STEP_SECONDS = .012
TILE_MIN, TILE_HEIGHT, GAP, DAY_WIDTH = 168, 158, 9, 140
PICTURE_HEIGHT = 100
STATES = {'changed': 'Changed since', 'gone': 'Deleted since'}
KEPT = 'kept 7 days unless saved'


def count(number, word):
    return f'{number} {word}{"" if number == 1 else "s"}'


def chats_of(data):
    """None stands for a day before the app recorded the folder."""
    number = data.get('chats', 0)
    if number and data.get('more'):
        return f'{number}+ chats'
    return 'Not recorded' if number is None else count(number, 'chat') if number else 'No chats'


def short_day(day, today):
    then, now = date.fromisoformat(day), date.fromisoformat(today)
    if then == now:
        return 'Today'
    if then == now - timedelta(days=1):
        return 'Yesterday'
    return f'{then:%a} {then.day} {then:%b}'


def long_day(day):
    then = date.fromisoformat(day)
    return f'{then:%A}, {then.day} {then:%B}'


def clock(at):
    return time.strftime('%H:%M', time.localtime(at))


class DayButton(style.Button):
    """One day in the list at the left: the date, the number of chats and a dot for a day with work."""

    def __init__(self, parent, page, day):
        self.head, self.under, self.work = '', '', False
        super().__init__(parent, page.app.ui, '', lambda: page.choose(day), 'plain', width=DAY_WIDTH - 12,
                         height=46, bg=PAGE)
        self.day = day
        self.bind('<Up>', lambda _: self.step(self.tk_focusPrev()))
        self.bind('<Down>', lambda _: self.step(self.tk_focusNext()))

    def step(self, other):
        if isinstance(other, DayButton):
            other.focus_set()
        return 'break'

    def paint(self, *_):
        self.delete('all')
        s = self.ui.px
        w = self.winfo_width() if self.winfo_width() > 5 else int(self['width'])
        h = self.winfo_height() if self.winfo_height() > 5 else int(self['height'])
        down = self.pressed and self.inside
        _, _, pressed, edge = style.CHOSEN['off']
        fill = pressed if down else PAPER if self.selected else style.KINDS['plain'][2] if self.hover else PAGE
        style.rounded(self, s(2), s(2), w - s(2), h - s(2), s(9), fill, edge if self.selected else '')
        if self.focused:
            style.rounded(self, 1, 1, w - 2, h - 2, s(11), '', FOCUS, width=s(2))
        face = self.ui.face(13, self.selected)
        self.create_text(s(13), h / 2 - s(8), text=style.short(self.head, face, w - s(30)), font=face, fill=INK,
                         anchor='w')
        self.create_text(s(13), h / 2 + s(10), text=self.under, font=self.ui.face(11), fill=GRAY, anchor='w')
        if self.work:
            self.create_oval(w - s(17), h / 2 - s(11), w - s(11), h / 2 - s(5), fill=ACCENT, outline='')


class FigureTile(tk.Canvas):
    """One figure: its small picture, the tick, the name and what became of it.

    A click on the picture opens the figure, a click below it sets the tick. Space sets the tick, Return opens.
    """

    def __init__(self, parent, page, toggle, open_figure):
        ui = page.app.ui
        super().__init__(parent, width=ui.px(TILE_MIN), height=ui.px(TILE_HEIGHT), bg=PAPER, bd=0,
                         highlightthickness=0, takefocus=1, cursor='hand2')
        self.page, self.ui, self.toggle, self.open_figure = page, ui, toggle, open_figure
        self.figure, self.label, self.ticked, self.pressed, self.focused = None, '', False, None, False
        self.shown, self.drawn = None, 0
        self.bind('<Configure>', self.resized)
        self.bind('<ButtonPress-1>', self.press)
        self.bind('<ButtonRelease-1>', self.release)
        self.bind('<space>', lambda _: self.toggle(self))
        for key in ('<Return>', '<KP_Enter>'):
            self.bind(key, lambda _: self.open_figure(self.figure))
        self.bind('<FocusIn>', lambda _: self.focus_state(True))
        self.bind('<FocusOut>', lambda _: self.focus_state(False))

    def resized(self, event):
        if event.width != self.drawn:       # Tk also reports each move, for example while scrolling.
            self.paint()

    def part(self, event):
        if not (0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height()):
            return None
        return 'picture' if event.y < self.ui.px(PICTURE_HEIGHT + 8) else 'tick'

    def press(self, event):
        self.pressed = self.part(event)
        self.paint()

    def release(self, event):
        pressed, self.pressed = self.pressed, None
        self.paint()
        if pressed and self.part(event) == pressed:
            if pressed == 'picture':
                self.open_figure(self.figure)
            else:
                self.toggle(self)

    def focus_state(self, focused):
        self.focused = focused
        self.paint()

    def show(self, figure, label, ticked):
        state = (figure, label, ticked)
        if state != self.shown:
            self.shown, self.figure, self.label, self.ticked = state, figure, label, ticked
            self.paint()

    def paint(self):
        if not self.figure:
            return
        self.delete('all')
        ui, s, figure = self.ui, self.ui.px, self.figure
        w = self.drawn = self.winfo_width() if self.winfo_width() > 5 else int(self['width'])
        h = s(TILE_HEIGHT)
        style.rounded(self, s(1), s(1), w - s(1), h - s(1), s(10), PAPER, RIM if self.ticked else EDGE)
        if self.focused:
            style.rounded(self, 1, 1, w - 2, h - 2, s(11), '', FOCUS, width=s(2))
        image = self.image = self.page.picture(self)     # held here too: the page forgets old pictures
        middle = s(4 + PICTURE_HEIGHT / 2)
        if self.pressed == 'picture':
            style.rounded(self, s(4), s(4), w - s(4), s(4 + PICTURE_HEIGHT), s(7), style.KINDS['secondary'][3])
        if image:
            self.create_image(w / 2, middle, image=image)
        else:
            if self.pressed != 'picture':
                style.rounded(self, s(5), s(5), w - s(5), s(3 + PICTURE_HEIGHT), s(7), SOFT)
            if image is None:
                kind = os.path.splitext(figure.get('name', ''))[1][1:].upper()[:5] or 'FILE'
                self.create_text(w / 2, middle, text=kind, font=ui.face(18, True), fill=GRAY)
        y = s(PICTURE_HEIGHT + 20)
        fill = ACCENT if self.ticked else PAPER
        if self.pressed == 'tick':
            fill = DEEP if self.ticked else style.KINDS['secondary'][3]
        style.rounded(self, s(9), y - s(8), s(25), y + s(8), s(4), fill, fill if self.ticked else style.KINDS['secondary'][4])
        if self.ticked:
            self.create_line(s(13), y, s(16), y + s(3), s(21), y - s(3), fill=PAPER, width=s(2),
                             capstyle='round', joinstyle='round')
        face = ui.face(12)
        self.create_text(s(31), y, text=style.short(self.label, face, w - s(39), True), font=face,
                         fill=INK if self.ticked else GRAY, anchor='w')
        words = [clock(figure['at'])] if figure.get('at') else []
        saved, new, state = figure.get('saved'), figure.get('new'), figure.get('state')
        if new or saved and state == 'changed':
            state = ''                  # the other drawing of this file has a tile of its own
        words += [word for word in ('Saved' if saved else 'New drawing' if new else '', STATES.get(state)) if word]
        face = ui.face(11)
        self.create_text(s(31), y + s(19), text=style.short(' · '.join(words), face, w - s(37)), font=face,
                         fill=WARN[1] if state else GRAY, anchor='w')


class ProjectCard(style.Card):
    """One folder on the chosen day."""

    def __init__(self, parent, page):
        super().__init__(parent, page.app.ui)
        self.page, self.data, self.day, self.tiles = page, None, None, {}
        self.draws = 0
        ui = self.ui
        self.save = style.Button(self, ui, 'Save (0)', lambda: page.save(self), 'primary', width=110,
                                 height=34, bg=PAPER)
        self.folder = style.Button(self, ui, 'Show folder', lambda: page.open('selected', self.data['key'], self.day),
                                   width=112, height=34, bg=PAPER)

    def render(self):
        if self.data:
            super().render()

    def show(self, data, day):
        self.day = day      # a click before the card shows another day still belongs to this one
        if data != self.data:
            self.data = data
            drawings = [figure['id'] for figure in data.get('figures') or ()]
            for ident in [i for i in self.tiles if i not in drawings]:
                tile = self.tiles.pop(ident)
                self.hide(tile)
                tile.destroy()
            self.render()
        self.update_ticks()

    def label_of(self, figure):
        """The name. With a second figure of that name on the day also the folders in which they differ."""
        same = [other['path'].split('/') for other in self.data.get('figures') or () if other.get('name') == figure.get('name')]
        if len(same) < 2:
            return figure.get('name', '')
        shared = os.path.commonprefix([path[:-1] for path in same])
        return '/'.join(figure['path'].split('/')[len(shared):])

    def update_ticks(self):
        """The ticks and the two buttons. Nothing else of the card is drawn again."""
        figures = self.data.get('figures') or []
        ticks = self.page.ticks(self.data, self.day)
        for figure in figures:
            if tile := self.tiles.get(figure['id']):
                tile.show(figure, self.label_of(figure), ticks[figure['id']])
        chosen = sum(ticks.values())
        differs = any(ticks[f['id']] != bool(f.get('saved')) for f in figures)
        saving = self.page.saving == (self.day, self.data['key'])
        self.save.set(caption=f'Save ({chosen})', pending=saving,
                      enabled=differs and not self.page.app.task and not saving)
        self.folder.set(enabled=any(f.get('saved') for f in figures))

    def make_tile(self, ident):
        """Make the control of one figure. False if the figure is gone or already has one."""
        figure = next((f for f in self.data.get('figures') or () if f['id'] == ident), None)
        if not figure or ident in self.tiles or ident not in self.slots:
            return False
        tile = self.tiles[ident] = FigureTile(self, self.page, self.toggle, self.open_figure)
        self.place_tile(ident)
        tile.show(figure, self.label_of(figure), self.page.ticks(self.data, self.day)[ident])
        return True

    def place_tile(self, ident):
        x, y, width = self.slots[ident]
        tile = self.tiles[ident]
        if int(tile['width']) != width:
            tile.configure(width=width)
        self.put(tile, x, y)

    def order(self):
        """The Tab key goes through the figures in their order, then to the buttons."""
        for figure in self.data.get('figures') or ():
            if tile := self.tiles.get(figure['id']):
                tk.Misc.lift(tile)
        tk.Misc.lift(self.save)
        tk.Misc.lift(self.folder)

    def toggle(self, tile):
        self.page.toggle(self.data, tile.figure['id'], self.day)
        self.update_ticks()

    def open_figure(self, figure):
        # `id` is the number of the request on the pipe, so the figure has a field of its own.
        self.page.open('day_figure', self.data['key'], self.day, figure=figure['id'])

    def block(self, y, x, width, value, size=13, fill=INK, most=6):
        """Wrapped text from y down. Returns the y below it."""
        s = self.ui.px
        for part in style.wrapped(value, self.ui.face(size), width, most):
            self.text(x, y + s(9), part, size, fill=fill)
            y += s(18)
        return y

    def paint(self, width):
        ui, data = self.ui, self.data
        s = ui.px
        self.draws += 1
        left, right = s(18), width - s(18)
        computers = data.get('computers') or []
        said = chats_of(data)
        if computers:
            said += ' · ' + count(len(computers), 'computer')
        y = s(28)
        self.text(right, y, said, 12, fill=GRAY, anchor='e')
        mode = 'Chat' if data.get('mode') == 'chat' else 'Summary'
        pill = ui.face(12, True).measure(mode) + s(18)
        room = right - left - ui.face(12).measure(said) - pill - s(22)
        name = style.short(data.get('name', ''), ui.face(16, True), room, True)
        self.text(left, y, name, 16, True)
        self.pill(left + ui.face(16, True).measure(name) + s(10), y, mode,
                  (TINT, ACCENT) if mode == 'Chat' else NEUTRAL)
        y = s(50)

        entries = data.get('entries') or []
        figures = data.get('figures') or []
        self.slots = {}
        if not entries:
            # Only a day that is known to have had no chats is empty. Before the recording nobody knows.
            lacks = 'No notes' if figures else 'Nothing on this day' if data.get('chats', 0) == 0 else 'No notes or figures'
            y = self.block(y, left, right - left, lacks, fill=GRAY) + s(2)
        narrow = width < s(640)
        column = s(48) + s(88 if narrow else 112)
        for entry in entries:
            self.text(left, y + s(9), clock(entry['at']), 12, fill=GRAY)
            self.text(left + s(46), y + s(9), style.short(entry.get('computer', ''), ui.face(12), column - s(54)),
                      12, fill=GRAY)
            y = self.block(y, left + column, right - left - column, entry.get('text', '')) + s(6)

        notes = [(label, data.get(field), color) for label, field, color in
                 (('Next step', 'next', GRAY), ('Decision needed', 'decision', WARN[1])) if data.get(field)]
        if notes:
            y += s(2)
            space = ui.face(12, True).measure('Decision needed') + s(14)
            for label, note, color in notes:
                lines = style.wrapped(note.get('text', ''), ui.face(13), right - left - space - s(24), 5)
                height = s(18) * max(1, len(lines)) + s(14)
                style.rounded(self, left, y, right, y + height, s(9), WARN[0] if label != 'Next step' else SOFT)
                self.text(left + s(12), y + s(16), label, 12, True, color)
                for number, part in enumerate(lines):
                    self.text(left + s(12) + space, y + s(16) + s(18) * number, part)
                y += height + s(6)

        if not figures:
            self.hide(self.save)
            self.hide(self.folder)
            if entries:
                y = self.block(y, left, right - left, 'No figures', fill=GRAY)
            return y + s(14)
        y += s(6)
        self.create_line(left, y, right, y, fill=TRACK, tags='draw')
        y += s(18)
        self.text(left, y, 'Figures', 13, True)
        if not all(figure.get('saved') for figure in figures):
            self.text(left + ui.face(13, True).measure('Figures') + s(10), y, KEPT, 12, fill=GRAY)
        y += s(18)
        gap = s(GAP)
        columns = max(1, (right - left + gap) // (s(TILE_MIN) + gap))
        each = (right - left - gap * (columns - 1)) // columns
        for number, figure in enumerate(figures):
            x = left + (number % columns) * (each + gap)
            top = y + (number // columns) * (s(TILE_HEIGHT) + gap)
            ident = figure['id']
            self.slots[ident] = (x, top, each)
            if ident in self.tiles:
                self.place_tile(ident)
            else:
                style.rounded(self, x + s(1), top + s(1), x + each - s(1), top + s(TILE_HEIGHT - 1), s(10), PAPER, EDGE)
                self.page.later('tile', self, ident)
        y += math.ceil(len(figures) / columns) * (s(TILE_HEIGHT) + gap) - gap + s(10)
        self.put(self.save, left - s(2), y)
        self.put(self.folder, left + s(116), y)
        x = left + s(116 + 112 + 10)
        folder = data.get('folder', '')
        face = ui.face(12)
        if right - x >= min(face.measure(folder), s(220)):
            self.text(x, y + s(17), style.short(folder, face, right - x, True), 12, fill=GRAY)
            return y + s(50)
        self.text(left, y + s(46), style.short(folder, face, right - left, True), 12, fill=GRAY)
        return y + s(68)


class ResearchPage(tk.Frame):
    """The list of days at the left, the chosen day at the right."""

    def __init__(self, parent, app):
        super().__init__(parent, bg=PAGE)
        self.app = app
        ui, s = app.ui, app.ui.px
        self.chosen = None                  # The chosen day, None for today.
        self.today, self.days, self.data = None, [], {}
        self.error, self.ticket, self.asking = '', 0, None
        self.changed, self.file_of, self.saving, self.lacking = {}, {}, None, 0
        self.cards, self.buttons, self.pictures = {}, {}, {}
        self.jobs, self.queued, self.stepping, self.top_of = deque(), set(), False, None

        self.list = style.Scroller(self, ui, DAY_WIDTH)
        self.list.pack(side='left', fill='y', padx=(s(22), s(6)))
        self.list.pack_propagate(False)
        self.list.configure(width=s(DAY_WIDTH))
        right = tk.Frame(self, bg=PAGE)
        right.pack(side='left', fill='both', expand=True)
        self.headline = ui.label(right, '', 17, True)
        self.headline.pack(fill='x', padx=(s(2), s(27)), pady=(s(2), s(10)))
        self.problem = tk.Frame(right, bg=WARN[0])
        self.problem_text = ui.label(self.problem, '', 13, fg=WARN[1], wrap=420)
        self.problem_text.pack(side='left', fill='x', expand=True, padx=s(14), pady=s(9))
        self.retry = style.Button(self.problem, ui, 'Try again', self.ask, height=30, bg=WARN[0])
        self.retry.pack(side='right', padx=s(8), pady=s(5))
        self.area = style.Scroller(right, ui)
        self.area.pack(fill='both', expand=True)
        self.waiting = ui.label(self.area.body, 'Loading…', 14, fg=GRAY)
        self.waiting.configure(pady=s(2))
        self.holder = tk.Frame(self.area.body, bg=PAGE)
        self.holder.pack(fill='x')
        self.nothing = tk.Frame(self.area.body, bg=PAGE)
        ui.label(self.nothing, 'Every folder is off', 17, True).pack(pady=(s(46), 0))
        style.Button(self.nothing, ui, 'Manage folders', lambda: app.show_page('folders', True)).pack(pady=s(14))

    # ---- asking ----
    def day(self):
        return self.chosen or self.today

    def shown(self):
        """The page came to the front."""
        self.draw()
        self.ask()
        self.app.schedule('research', REFRESH_MS, self.periodic)

    def periodic(self):
        if self.app.ended:
            return
        if self.app.page == 'research' and not self.chosen and self.asking != '' and self.winfo_viewable():
            self.ask()
        self.app.schedule('research', REFRESH_MS, self.periodic)

    def ask(self):
        self.ticket += 1
        self.asking = self.chosen or ''
        ticket = self.ticket
        self.app.call('research', lambda data, error: self.answered(ticket, data, error), day=self.asking)

    def answered(self, ticket, data, error):
        if ticket != self.ticket:
            return                          # Another day was chosen meanwhile.
        self.asking = None
        running = self.app.task and self.app.asked['action'] == 'save_figures'  # it can still change what is saved
        saved = self.saving
        if not running:
            self.saving = None
        if error:
            self.error = error
        else:
            self.error = ''
            self.today, self.days = data['today'], data.get('days') or []
            self.data[data['day']] = data
            for project in () if running else data.get('projects') or ():
                self.settle(project, data['day'])
        self.draw()
        if saved:
            self.tasked()
        # Small pictures are made after the answer. Ask again as long as more of them arrive.
        lacking = 0 if error else sum(not f.get('picture') for p in data.get('projects') or () for f in p.get('figures') or ())
        if lacking and lacking != self.lacking:
            self.app.schedule('research_soon', SOON_MS, self.soon)
        self.lacking = lacking

    def soon(self):
        if not self.app.ended and self.app.page == 'research' and self.asking is None:
            self.ask()

    def choose(self, day):
        chosen = None if day == self.today else day
        if chosen == self.chosen and not self.error:
            return
        self.chosen, self.error, self.lacking = chosen, '', 0
        self.draw()
        self.ask()

    # ---- ticks and saving ----
    def ticks(self, project, day):
        """For each figure whether it is ticked: the person's choice, else whether this drawing is saved."""
        changed = self.changed.get((day, project['key']), {})
        return {f['id']: changed.get(f['id'], bool(f.get('saved'))) for f in project.get('figures') or []}

    def toggle(self, project, ident, day):
        self.changed.setdefault((day, project['key']), {})[ident] = not self.ticks(project, day)[ident]
        self.file_of[ident] = next(f['path'] for f in project['figures'] if f['id'] == ident)

    def settle(self, project, day):
        """Compare the choices with a new answer. A file that is drawn again between tick and Save keeps its tick: the
        drawing that had it is not listed any more. And a choice that was carried out is none any more."""
        changed = self.changed.get((day, project['key']), {})
        figures = {f['id']: f for f in project.get('figures') or ()}
        for ident in [i for i, ticked in changed.items() if ticked and i not in figures]:
            path = self.file_of[ident]
            later = [f['id'] for f in figures.values() if f['path'] == path and not f.get('saved')]
            if later:                   # the newest is the last one
                del changed[ident]
                changed[later[-1]], self.file_of[later[-1]] = True, path
        for ident, figure in figures.items():
            if changed.get(ident) == bool(figure.get('saved')):
                del changed[ident]

    def save(self, card):
        project, day = card.data, card.day
        ticks = self.ticks(project, day)
        keep = [f['id'] for f in project['figures'] if ticks[f['id']]]
        drop = [f['id'] for f in project['figures'] if f.get('saved') and not ticks[f['id']]]
        if self.app.run(f'Saving figures of {project["name"]}', 'save_figures', key=project['key'], day=day,
                        keep=keep, drop=drop):
            self.saving = (day, project['key'])
            self.tasked()

    def finished(self, asked, error):
        """An action of the window ended."""
        if asked['action'] == 'save_figures':
            if error:
                self.saving = None
            else:
                if asked['day'] != self.day():
                    self.saving = None
                    self.data.pop(asked['day'], None)
        if self.app.page == 'research':
            self.ask()
        else:
            self.saving = self.asking = None
            self.ticket += 1        # an answer that is still on its way tells what was before the end
        self.tasked()

    def tasked(self):
        for card in self.cards.values():
            if card.data:
                card.update_ticks()

    def open(self, what, key, day, **more):
        self.app.call('open', lambda data, error: error and self.app.notice(error, True), what=what, key=key,
                      day=day, **more)

    # ---- drawing ----
    def draw(self):
        s = self.app.ui.px
        day = self.day()
        data = self.data.get(day) if day else None
        self.headline.configure(text=long_day(day) if day else '')
        self.draw_days()
        if self.error:
            self.problem_text.configure(text=self.error)
            self.problem.pack(fill='x', padx=(0, s(27)), pady=(0, s(10)), before=self.area)
        else:
            self.problem.pack_forget()
        if data is None:
            self.holder.pack_forget()
            self.nothing.pack_forget()
            if self.error:
                self.waiting.pack_forget()
                self.area.body.configure(height=1)      # An emptied frame keeps its size, and so the scrollbar.
            else:
                self.waiting.pack(pady=s(40))
            self.top_of = None
            return
        self.waiting.pack_forget()
        self.holder.pack(fill='x')
        if self.top_of != day:
            self.top_of = day
            self.area.canvas.yview_moveto(0)
        projects = data.get('projects') or []
        keys = [p['key'] for p in projects]
        for key in [k for k in self.cards if k not in keys]:
            self.cards.pop(key).destroy()
        order = list(self.cards)
        for project in projects:
            card = self.cards.get(project['key'])
            if card is None:
                card = self.cards[project['key']] = ProjectCard(self.holder, self)
            if card.data != project or card.day != day:
                self.later('card', card, project['key'])
            else:
                card.update_ticks()
        if order != keys:
            self.cards = {key: self.cards[key] for key in keys}
            for card in self.cards.values():
                card.pack_forget()
                tk.Misc.lift(card)
            for card in self.cards.values():
                card.pack(fill='x', padx=(0, s(27)), pady=(0, s(12)))
        if projects:
            self.nothing.pack_forget()
        else:
            self.nothing.pack(fill='x')

    def draw_days(self):
        if not self.today:
            return
        s = self.app.ui.px
        listed = [d['day'] for d in self.days]
        for day in [d for d in self.buttons if d not in listed]:
            self.buttons.pop(day).destroy()
        order = list(self.buttons)
        for item in self.days:
            day = item['day']
            button = self.buttons.get(day)
            if button is None:
                button = self.buttons[day] = DayButton(self.list.body, self, day)
            work = bool(item.get('chats') or item.get('entries') or item.get('figures'))
            button.set(head=short_day(day, self.today), work=work, selected=day == self.day(),
                       under=chats_of(item))
        if order != listed:
            self.buttons = {day: self.buttons[day] for day in listed}
            for button in self.buttons.values():
                button.pack_forget()
                tk.Misc.lift(button)
            for button in self.buttons.values():
                button.pack(fill='x', padx=(0, s(10)))    # Room for the scroll bar.

    # ---- work in small steps ----
    def later(self, kind, target, name):
        key = (kind, str(target), name)
        if key not in self.queued:
            self.queued.add(key)
            self.jobs.append((key, target))
        if not self.stepping:
            self.stepping = True
            self.app.schedule('research_work', 1, self.step)

    def busy(self):
        return bool(self.jobs) or self.asking is not None

    def step(self):
        """One card or one picture, or some controls of figures, then the window handles events again."""
        self.stepping = False
        try:
            self.work()
        finally:                # a fault in one card must not stop the others
            if self.jobs and not self.stepping:
                self.stepping = True
                self.app.schedule('research_work', 1, self.step)

    def work(self):
        began = time.perf_counter()
        while self.jobs and time.perf_counter() - began < STEP_SECONDS:
            rank = min(('card', 'tile', 'picture').index(job[0][0]) for job in self.jobs)
            index = next(i for i, job in enumerate(self.jobs) if ('card', 'tile', 'picture').index(job[0][0]) == rank)
            key, target = self.jobs[index]
            del self.jobs[index]
            self.queued.discard(key)
            kind, _, name = key
            if not target.winfo_exists():
                continue
            if kind == 'card':
                self.draw_card(target, name)
                break
            if kind == 'tile':
                if target.make_tile(name) and not any(job[0][0] == 'tile' for job in self.jobs):
                    target.order()
            else:
                self.read_picture(target)
                break

    def draw_card(self, card, key):
        data = self.data.get(self.day()) or {}
        if project := next((p for p in data.get('projects') or () if p['key'] == key), None):
            card.show(project, self.day())

    def picture(self, tile):
        """The small picture of a tile, False while it is not read yet, None if there is none."""
        path = tile.figure.get('picture')
        if not path:
            return None
        at = (tile.figure['id'], path)
        if at in self.pictures:
            return self.pictures[at]
        self.later('picture', tile, str(at))
        return False

    def read_picture(self, tile):
        figure = tile.figure
        at = (figure['id'], figure.get('picture'))
        if at not in self.pictures:
            if len(self.pictures) >= 400:
                self.pictures.clear()
            s = self.app.ui.px
            self.pictures[at] = style.small_picture(self.app.root, at[1], s(TILE_MIN - 8), s(PICTURE_HEIGHT))
        tile.paint()

    # ---- scrolling ----
    def at(self, widget):
        """The scrolling area that holds a control."""
        return self.list if str(widget).startswith(str(self.list)) else self.area
