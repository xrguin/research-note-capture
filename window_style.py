"""Colors, drawing and keyboard-operable controls of the window, in blue. The website is green."""
import base64
import math
import os
import struct
import sys
import tkinter as tk
from tkinter import font

PAPER = '#ffffff'
PAGE = '#f8f9fc'
INK = '#182039'
GRAY = '#59647d'
EDGE = '#dfe4ef'
TRACK = '#eceff6'
SOFT = '#f4f6fb'
ACCENT = '#1b54b5'
DEEP = '#103778'         # the accent while it is pressed
FOCUS = '#5c92ea'
TINT = '#e3eeff'
RIM = '#9bbdf0'          # the border of a chosen pale control
CLAUDE = '#257de0'
CODEX = '#f47230'
ANTIGRAVITY = '#4a3aa7'
WORKING = '#1d9e75'
GOOD = ('#dff3e8', '#12663a')
WARN = ('#fdefd9', '#8a4a00')
BAD = ('#fbe7e7', '#9d1f2c')
NEUTRAL = ('#eceff6', '#3c465f')

PICTURE_BYTES, PICTURE_PIXELS = 8_000_000, 4_200_000

# fill, text, hover, pressed, border
KINDS = {
    'primary': (ACCENT, PAPER, '#17489c', DEEP, ''),
    'danger': ('#b3362f', PAPER, '#9b2b25', '#7c1f1a', ''),
    'secondary': (PAPER, INK, '#f1f3f9', '#dde2ee', '#d3d9e6'),
    'plain': ('', GRAY, '#e9edf6', '#d9dfed', ''),
    'link': ('', ACCENT, '#e9f1ff', '#d3e3fd', ''),
    'tab': ('', GRAY, '#e2e6f0', '#d5dbea', ''),
    'segment': ('', GRAY, '#e2e6f0', '#d2d8e8', ''),
}
# The chosen part of a bar: fill, text, pressed, border
CHOSEN = {
    'tab': (PAPER, INK, '#e7eaf2', EDGE),
    'off': (PAPER, INK, '#e7eaf2', '#cfd5e3'),
    'summary': (TINT, '#17489c', '#cbdffb', RIM),
    'chat': (ACCENT, PAPER, DEEP, ACCENT),
}


def prepare(window):
    """Every window of the program passes here before it is shown. The look is light only."""
    if sys.platform == 'darwin':
        window.update_idletasks()     # Tk has to make the window before it can set its look.
        window.tk.call('tk::unsupported::MacWindowStyle', 'appearance', window, 'aqua')
    window.configure(bg=PAGE)


def tilde(path):
    """A path with ~ for the home folder."""
    home = os.path.expanduser('~')
    return '~' + path[len(home):] if path == home or path.startswith(home + os.sep) else path


def rounded(canvas, x, y, right, bottom, radius, fill, edge='', tags='draw', width=1):
    r = max(0, min(radius, (right - x) / 2, (bottom - y) / 2))
    return canvas.create_polygon(
        x+r, y, right-r, y, right, y, right, y+r, right, bottom-r, right, bottom, right-r, bottom,
        x+r, bottom, x, bottom, x, bottom-r, x, y+r, x, y,
        smooth=True, splinesteps=14, fill=fill, outline=edge, width=width, tags=tags)


def short(value, face, width, middle=False):
    """The text on one line that fits, with … at the end, or in the middle for names and paths."""
    value = ' '.join(str(value).split())
    if face.measure(value) <= width:
        return value

    def cut(n):
        return (value[:(n+1)//2] + '…' + value[len(value)-n//2:]) if middle else value[:n].rstrip() + '…'
    low, high = 0, len(value) - 1
    while low < high:
        n = (low + high + 1) // 2
        if face.measure(cut(n)) <= width:
            low = n
        else:
            high = n - 1
    return cut(low)


def wrapped(value, face, width, most=2):
    """At most `most` lines of a text. The last one ends with … if something is left out."""
    words, lines = str(value).split(), []
    while words and len(lines) < most - 1:
        line = words.pop(0)
        while words and face.measure(line + ' ' + words[0]) <= width:
            line += ' ' + words.pop(0)
        lines.append(short(line, face, width))
    if words:
        lines.append(short(' '.join(words), face, width))
    return lines


class Theme:
    def __init__(self, root):
        self.root = root
        self.scale = 1 if sys.platform == 'darwin' else max(1, min(
            root.winfo_fpixels('1i') / 96, root.winfo_screenwidth() / 820, root.winfo_screenheight() / 700, 2))
        self.family = font.nametofont('TkDefaultFont', root=root).actual('family')
        self.faces = {}

    def px(self, value):
        return round(self.scale * value)

    def face(self, size=13, bold=False):
        if (size, bold) not in self.faces:
            self.faces[size, bold] = font.Font(self.root, family=self.family, size=-self.px(size),
                                               weight='bold' if bold else 'normal')
        return self.faces[size, bold]

    def label(self, parent, text, size=13, bold=False, fg=INK, wrap=0):
        return tk.Label(parent, text=text, bg=parent['bg'], fg=fg, font=self.face(size, bold), bd=0,
                        padx=0, pady=0, justify='left', anchor='w', wraplength=self.px(wrap) if wrap else 0)

    def canvas(self, parent, width, height, **kw):
        kw.setdefault('bg', parent['bg'])
        return tk.Canvas(parent, width=self.px(width), height=self.px(height), bd=0, highlightthickness=0, **kw)

    def mark(self, canvas, x, y, size=28, tags='draw'):
        """The mark of Project Monitor: a pulse line on blue."""
        k = size / 28
        rounded(canvas, x, y, x + self.px(size), y + self.px(size), self.px(8*k), ACCENT, tags=tags)
        line = (5, 15, 10, 15, 12.5, 8, 16.5, 21, 19, 12.5, 20.5, 15, 23, 15)
        canvas.create_line(*((x if i % 2 == 0 else y) + v * k * self.scale for i, v in enumerate(line)),
                           fill=PAPER, width=self.px(2*k), capstyle='round', joinstyle='round', tags=tags)

    def icon(self):
        """The same mark for the Dock and the task bar."""
        image = tk.PhotoImage(master=self.root, width=128, height=128)
        points = [v * 128 / 28 for v in (5, 15, 10, 15, 12.5, 8, 16.5, 21, 19, 12.5, 20.5, 15, 23, 15)]
        segments = [points[i:i+4] for i in range(0, len(points) - 2, 2)]
        for y in range(8, 120):
            for x in range(8, 120):
                if math.hypot(max(36 - x, 0, x - 91), max(36 - y, 0, y - 91)) > 28:
                    continue
                near = 99.0
                for ax, ay, bx, by in segments:
                    vx, vy = bx - ax, by - ay
                    t = max(0, min(1, ((x-ax)*vx + (y-ay)*vy) / (vx*vx + vy*vy)))
                    near = min(near, math.hypot(x - ax - t*vx, y - ay - t*vy))
                image.put(PAPER if near < 4.5 else ACCENT, (x, y))
        return image

    def wave(self, canvas, right, height, tags):
        """A family of soft curves at the top right, as in Research Lab."""
        left = right - self.px(455)
        for i in range(25):
            t = i / 24
            for j in range(18):
                points = []
                for k in range(j*5, j*5 + 6):
                    x = k * 5
                    y = height*.56 + 10*math.cos(x/60) + (t-.5)*(18 + x*.15)*math.sin((x-115)/56)
                    points.extend((left + self.px(x), self.px(y)))
                strength = (.14 + .24*math.sin(math.pi*t)) * min(1, j/12)**1.6      # out of nothing at the left
                color = '#%02x%02x%02x' % tuple(round(a + (b-a)*strength) for a, b in zip((248, 249, 252), (38, 104, 220)))
                canvas.create_line(*points, fill=color, tags=tags)


def natural_size(data):
    """Width and height of a PNG or GIF from its first bytes, or None."""
    if data[:8] == b'\x89PNG\r\n\x1a\n' and len(data) > 23:
        return struct.unpack('>II', data[16:24])
    if data[:6] in (b'GIF87a', b'GIF89a') and len(data) > 9:
        return struct.unpack('<HH', data[6:10])
    return None


def small_picture(root, path, width, height):
    """The picture file, small enough for the box, or None. Thin lines of a plot stay whole."""
    path = str(path or '')
    kind = os.path.splitext(path)[1].lower()
    try:
        if os.path.getsize(path) > PICTURE_BYTES:
            return None
        if 'nsimage' in root.tk.splitlist(root.tk.call('image', 'types')):
            return native_picture(root, path, kind, width, height)
        if kind not in ('.png', '.gif'):
            return None
        with open(path, 'rb') as stream:
            data = stream.read()
        size = natural_size(data)
        if not size or not 0 < size[0] * size[1] <= PICTURE_PIXELS:
            return None
        return averaged(root, tk.PhotoImage(master=root, data=base64.b64encode(data)), width, height)
    except (OSError, ValueError, tk.TclError):
        return None


def native_picture(root, path, kind, width, height):
    """macOS with Tk 9 draws the file itself, sharp on a display with double pixels."""
    if kind not in ('.png', '.gif', '.jpg', '.jpeg', '.pdf', '.svg'):
        return None
    options = {'source': path, 'as': 'file'}
    whole = tk.Image('nsimage', cnf=options, master=root)
    w, h = whole.width(), whole.height()
    if not w or not h:
        return None
    factor = min(width / w, height / h)
    with open(path, 'rb') as stream:
        size = natural_size(stream.read(24))
    if size:
        factor = min(factor, size[0] / w)     # Never larger than its own pixels.
    options.update(width=max(1, round(w * factor)), height=max(1, round(h * factor)))
    return tk.Image('nsimage', cnf=options, master=root)


def averaged(root, full, width, height):
    """Tk can only leave pixels out. So it makes a copy of up to five times the size, and blocks of it are averaged."""
    factor = max(1, math.ceil(max(full.width() / width, full.height() / height)))
    if factor == 1:
        return full
    # The pair with the least loss of size: every step-th pixel, then blocks of block x block.
    step, block = min(((math.ceil(factor / n), n) for n in range(min(3, factor), min(5, factor) + 1)),
                      key=lambda pair: (pair[0] * pair[1], -pair[1]))
    large = full.subsample(step) if step > 1 else full
    w, h = large.width() // block, large.height() // block
    data = root.tk.call(large, 'data', '-format', 'ppm', '-background', PAPER)
    data = data.encode('latin-1') if isinstance(data, str) else bytes(data)
    row = large.width() * 3
    data = data[len(data) - row * large.height():]
    lines = []
    for y in range(h):
        sums = [0] * (w * 3)
        for line in range(y * block, (y + 1) * block):
            for x in range(block):
                for color in range(3):
                    part = data[line * row + x*3 + color:line * row + w * block * 3:block * 3]
                    sums[color::3] = map(int.__add__, sums[color::3], part)
        lines.append(bytes(value // (block * block) for value in sums))
    return tk.PhotoImage(master=root, data=b'P6 %d %d 255\n' % (w, h) + b''.join(lines), format='ppm')


class Button(tk.Canvas):
    """Takes the pressed look on the press and acts on a release inside. Space and Return do the same."""

    def __init__(self, parent, ui, text, action, kind='secondary', width=None, height=32, name=None,
                 size=13, bg=None, value=None):
        self.ui, self.action, self.kind, self.value, self.size = ui, action, kind, value or kind, size
        self.caption = text
        self.hover = self.focused = self.pressed = self.inside = self.selected = False
        self.enabled, self.dim, self.pending = True, False, False
        self.auto = width is None
        width = self.fit(text) if self.auto else ui.px(width)
        options = {'name': name} if name else {}
        super().__init__(parent, width=width, height=ui.px(height), highlightthickness=0, bd=0,
                         bg=bg or parent['bg'], cursor='hand2', takefocus=1, **options)
        for event, call in (('<Configure>', self.paint), ('<Enter>', self.enter), ('<Leave>', self.leave),
                            ('<FocusIn>', self.focus_in), ('<FocusOut>', self.focus_out),
                            ('<ButtonPress-1>', self.press), ('<B1-Motion>', self.drag),
                            ('<ButtonRelease-1>', self.release), ('<space>', self.key), ('<Return>', self.key),
                            ('<KP_Enter>', self.key)):
            self.bind(event, call)

    def fit(self, text):
        link = self.kind == 'link'
        return self.ui.face(self.size, not link).measure(text) + self.ui.px(14 if link else 26)

    def set(self, **state):
        changed = {k: v for k, v in state.items() if getattr(self, k) != v}
        if not changed:
            return
        self.__dict__.update(changed)
        if 'enabled' in changed:
            self.configure(cursor='hand2' if self.enabled else '', takefocus=int(self.enabled))
        if 'caption' in changed and self.auto:
            self.configure(width=self.fit(self.caption))
        self.paint()

    def enter(self, _):
        self.set(hover=True, inside=True)

    def leave(self, _):
        self.set(hover=False, inside=False)

    def focus_in(self, _):
        self.set(focused=True)

    def focus_out(self, _):
        self.set(focused=False)

    def press(self, _):
        if self.enabled:
            self.set(pressed=True, inside=True)

    def drag(self, event):
        self.set(inside=self.holds(event))

    def holds(self, event):
        return 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height()

    def release(self, event):
        if self.pressed:
            self.set(pressed=False)
            if self.holds(event):
                self.invoke()

    def key(self, _):
        self.invoke()
        return 'break'

    def invoke(self):
        if self.enabled:
            self.action()

    def look(self):
        """Fill, text color and border for the present state."""
        fill, ink, hover, pressed, edge = KINDS[self.kind]
        down = self.pressed and self.inside
        if self.selected:
            fill, ink, pressed, edge = CHOSEN[self.value]
            return (pressed if down else fill), ink, edge
        if self.pending:
            return PAPER, ACCENT, FOCUS
        if not self.enabled:
            return ('#eceef4' if self.kind in ('primary', 'danger', 'secondary') else ''), '#737c92', ''
        if self.dim:
            return (pressed if down else ''), '#8b93a8', ''
        return (pressed if down else hover if self.hover else fill), ink, edge

    def paint(self, *_):
        self.delete('all')
        w, h = self.winfo_width(), self.winfo_height()
        if w < 5:
            w, h = int(self['width']), int(self['height'])
        s = self.ui.px
        fill, ink, edge = self.look()
        inset = s(2)
        rounded(self, inset, inset, w - inset, h - inset, s(8), fill or self['bg'], edge)
        if self.focused:
            rounded(self, 1, 1, w - 2, h - 2, s(10), '', FOCUS, width=s(2))
        face = self.ui.face(self.size, self.kind in ('primary', 'danger') or self.selected)
        self.create_text(w / 2, h / 2, text=short(self.caption, face, w - s(12)), fill=ink, font=face)


class Check(tk.Frame):
    """A check box with a wrapping text, drawn like the other controls."""

    def __init__(self, parent, ui, text, checked=False, command=None, wrap=470):
        super().__init__(parent, bg=parent['bg'])
        self.ui, self.checked, self.command, self.enabled = ui, checked, command, True
        self.pressed = self.focused = False
        self.box = ui.canvas(self, 22, 22, takefocus=1, cursor='hand2')
        self.box.pack(side='left', anchor='n')
        self.text = ui.label(self, text, wrap=wrap)
        self.text.configure(cursor='hand2')
        self.text.pack(side='left', anchor='n', padx=(ui.px(6), 0), pady=(ui.px(2), 0))
        for widget in (self.box, self.text):
            widget.bind('<ButtonPress-1>', lambda _: self.hold(True))
            widget.bind('<ButtonRelease-1>', self.release)
        self.box.bind('<space>', lambda _: self.toggle())
        self.box.bind('<Return>', lambda _: self.toggle())
        self.box.bind('<FocusIn>', lambda _: self.focus_state(True))
        self.box.bind('<FocusOut>', lambda _: self.focus_state(False))
        self.paint()

    def hold(self, pressed):
        self.pressed = pressed and self.enabled
        self.paint()

    def focus_state(self, focused):
        self.focused = focused
        self.paint()

    def release(self, event):
        widget = event.widget
        inside = 0 <= event.x < widget.winfo_width() and 0 <= event.y < widget.winfo_height()
        self.hold(False)
        if inside:
            self.toggle()

    def toggle(self):
        if self.enabled:
            self.checked = not self.checked
            self.paint()
            if self.command:
                self.command()

    def set(self, checked=None, enabled=None):
        self.checked = self.checked if checked is None else checked
        self.enabled = self.enabled if enabled is None else enabled
        self.box.configure(takefocus=int(self.enabled))
        self.text.configure(fg=INK if self.enabled else '#737c92')
        self.paint()

    def paint(self):
        c, s = self.box, self.ui.px
        c.delete('all')
        fill = ACCENT if self.checked else PAPER
        if self.pressed:
            fill = DEEP if self.checked else '#dde2ee'
        elif not self.enabled:
            fill = '#c6cbd8' if self.checked else '#eceef4'
        rounded(c, s(3), s(3), s(19), s(19), s(5), fill, fill if self.checked else '#b9c1d3')
        if self.focused:
            rounded(c, 1, 1, s(21), s(21), s(7), '', FOCUS, width=s(2))
        if self.checked:
            c.create_line(s(7), s(11), s(10), s(14), s(15), s(8), fill=PAPER, width=s(2),
                          capstyle='round', joinstyle='round')


class Field(tk.Frame):
    """A text field with one thin border that turns blue with the focus."""

    def __init__(self, parent, ui, value='', width=28, readonly=False, size=13):
        super().__init__(parent, bg='#d3d9e6', padx=1, pady=1)
        self.value = tk.StringVar(self, value)
        inner = tk.Frame(self, bg=PAPER, padx=ui.px(9), pady=ui.px(6))
        inner.pack(fill='both', expand=True)
        self.entry = tk.Entry(inner, textvariable=self.value, width=width, bd=0, relief='flat',
                              highlightthickness=0, bg=PAPER, fg=INK, insertbackground=INK,
                              readonlybackground=PAPER, disabledbackground=PAPER, disabledforeground='#737c92',
                              selectbackground=TINT, selectforeground=INK, font=ui.face(size),
                              state='readonly' if readonly else 'normal')
        self.entry.pack(fill='x')
        self.entry.bind('<FocusIn>', lambda _: self.configure(bg=FOCUS))
        self.entry.bind('<FocusOut>', lambda _: self.configure(bg='#d3d9e6'))

    def get(self):
        return self.value.get()


class Card(tk.Canvas):
    """A white rounded card. A subclass draws its content and returns the height it needs."""

    def __init__(self, parent, ui):
        super().__init__(parent, bg=parent['bg'], width=ui.px(100), height=ui.px(60), bd=0,
                         highlightthickness=0, takefocus=0)
        self.ui, self.drawn, self.placed = ui, 0, {}
        self.bind('<Configure>', self.resized)

    def resized(self, event):
        if event.width != self.drawn:
            self.render()

    def put(self, widget, x, y, anchor='nw'):
        """Place a control. It is moved later, never made again, so it keeps its focus and does not flicker."""
        if widget not in self.placed:
            self.placed[widget] = self.create_window(x, y, window=widget, anchor=anchor)
        else:
            self.coords(self.placed[widget], x, y)
            self.itemconfigure(self.placed[widget], anchor=anchor)

    def hide(self, widget):
        if widget in self.placed:
            self.delete(self.placed.pop(widget))

    def pill(self, x, y, text, colors, anchor='w', size=12):
        """A small rounded label around (x, y). Returns its width."""
        face, s = self.ui.face(size, True), self.ui.px
        width = face.measure(text) + s(18)
        x = x - width if anchor == 'e' else x
        rounded(self, x, y - s(11), x + width, y + s(11), s(10), colors[0])
        self.create_text(x + width / 2, y, text=text, fill=colors[1], font=face, tags='draw')
        return width

    def text(self, x, y, value, size=13, bold=False, fill=INK, anchor='w', tags='draw'):
        return self.create_text(x, y, text=value, font=self.ui.face(size, bold), fill=fill, anchor=anchor, tags=tags)

    def render(self):
        width = self.winfo_width()
        if width < 50:
            return
        self.drawn = width
        self.delete('draw')
        height = self.paint(width)
        self.tag_lower(rounded(self, 1, 1, width - 2, height - 1, self.ui.px(14), PAPER, EDGE))
        self.configure(height=height)


class Scroller(tk.Frame):
    """A scrolling area with a thin bar of its own. `most` limits the height that it asks for."""

    def __init__(self, parent, ui, width=100, most=0):
        super().__init__(parent, bg=parent['bg'])
        self.ui, self.most, self.drag_from = ui, most, None
        self.canvas = ui.canvas(self, width, 50, takefocus=0, yscrollincrement=1)
        self.canvas.pack(side='left', fill='both', expand=True)
        self.body = tk.Frame(self.canvas, bg=self['bg'])
        self.window = self.canvas.create_window(0, 0, window=self.body, anchor='nw')
        self.bar = ui.canvas(self, 8, 10, takefocus=0)
        self.canvas.configure(yscrollcommand=self.thumb)
        self.body.bind('<Configure>', self.fit)
        self.canvas.bind('<Configure>', self.fit)
        self.bar.bind('<ButtonPress-1>', self.grab)
        self.bar.bind('<B1-Motion>', self.pull)
        self.winfo_toplevel().scroller = self

    def fit(self, _=None):
        width, height = self.canvas.winfo_width(), self.body.winfo_reqheight()
        if width < 2:
            width = int(self.canvas['width'])
        self.canvas.itemconfigure(self.window, width=width)
        if self.most:
            self.canvas.configure(height=min(height, self.ui.px(self.most)))
        self.canvas.configure(scrollregion=(0, 0, width, max(height, self.canvas.winfo_height())))
        if height <= self.canvas.winfo_height():
            self.canvas.yview_moveto(0)

    def thumb(self, first, last):
        first, last = float(first), float(last)
        self.bar.delete('all')
        if last - first >= .999:
            self.bar.place_forget()
            return
        s = self.ui.px
        self.bar.place(relx=1, x=-s(4), y=0, anchor='ne', relheight=1)
        tk.Misc.lift(self.bar)
        height = self.bar.winfo_height() if self.bar.winfo_height() > 1 else self.canvas.winfo_height()
        rounded(self.bar, s(1), first*height, s(7), max(last*height, first*height + s(24)), s(3), '#c3cadb')

    def grab(self, event):
        self.drag_from = (event.y, self.canvas.yview()[0])

    def pull(self, event):
        start, first = self.drag_from
        self.canvas.yview_moveto(first + (event.y - start) / max(1, self.bar.winfo_height()))

    def scroll(self, pixels):
        if self.body.winfo_height() > self.canvas.winfo_height():
            self.canvas.yview_scroll(int(pixels), 'units')

    def reveal(self, widget):
        """Keep a control that got the focus by keyboard in view."""
        if not str(widget).startswith(str(self.body) + '.'):
            return
        top = widget.winfo_rooty() - self.body.winfo_rooty()
        view, height = self.canvas.canvasy(0), self.canvas.winfo_height()
        if top < view or top + widget.winfo_height() > view + height:
            self.canvas.yview_moveto(max(0, top - self.ui.px(40)) / max(1, self.body.winfo_height()))
