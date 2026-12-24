"""The dialogs of the window. The owner wants few words: a title and at most one sentence."""
from datetime import datetime
from pathlib import Path
import re
import tkinter as tk

import window_style as style
from window_style import BAD, GRAY, INK, PAPER, SOFT, WARN

WIDTH = 540
# Why a chat could not be sent. The other chats of the folder go on.
REASONS = {
    'invalid_upload': 'Refused by the website',
    'relay_limit': 'Too long for the website',
    'markdown_limit': 'Too long for the website',
    'payload_limit': 'Too long for the website',
    'upload_conflict': 'Conflict on the website',
    'content_filter': 'Private mark or possible password',
    'seal_changed': 'Changed after it ended',
    'receipt_conflict': 'Its receipt does not match',
}
GROUP = 'Group with other copies of this GitHub repository'
APP_NAMES = {'claude': 'Claude Code', 'codex': 'Codex', 'antigravity': 'Antigravity'}     # in the order of `clients`


class Dialog:
    """One dialog at a time: a heading, a scrolling body and the buttons at the bottom."""

    def __init__(self, app, heading, path='', text='', kind='', on_close=None):
        if app.dialog:
            app.dialog.close()
        app.dialog = self
        self.app, self.ui, self.kind, self.on_close = app, app.ui, kind, on_close or self.close
        s = self.ui.px
        self.before, self.first = app.root.focus_get(), None
        self.top = top = tk.Toplevel(app.root)
        top.withdraw()
        top.title(heading)
        style.prepare(top)
        top.configure(bg=PAPER)
        top.resizable(False, False)
        top.transient(app.root)
        head = tk.Frame(top, bg=PAPER)
        head.pack(fill='x', padx=s(24), pady=(s(20), s(8)))
        self.ui.label(head, heading, 17, True, wrap=WIDTH - 50).pack(fill='x')
        if path:
            shown = style.short(style.tilde(path), self.ui.face(12), s(WIDTH - 50), True)
            self.ui.label(head, shown, 12, fg=GRAY).pack(fill='x', pady=(s(4), 0))
        self.foot = tk.Frame(top, bg=PAPER)
        self.foot.pack(side='bottom', fill='x', padx=s(20), pady=(s(10), s(16)))
        self.status = self.ui.label(top, '', 13, fg=BAD[1], wrap=WIDTH - 50)
        most = max(220, min(430, int((top.winfo_screenheight() - 300) / self.ui.scale)))
        area = style.Scroller(top, self.ui, WIDTH, most)
        area.pack(fill='both', expand=True)
        self.body = tk.Frame(area.body, bg=PAPER)
        self.body.pack(fill='x', padx=s(24))
        if text:
            self.text(text)
        self.buttons = {}
        top.protocol('WM_DELETE_WINDOW', lambda: self.on_close())
        top.bind('<Escape>', lambda _: self.on_close())
        x = app.root.winfo_rootx() + (app.root.winfo_width() - s(WIDTH)) // 2
        y = app.root.winfo_rooty() + s(80)
        top.geometry(f'+{x}+{y}')       # below zero on a display at the left of the main one or above it
        top.bind('<Map>', self.grab, add='+')
        top.deiconify()

    def grab(self, event):
        if event.widget is self.top:
            try:
                self.top.grab_set()
            except tk.TclError:
                pass
            # The control that was given the focus keeps it, and the dialog gets the keyboard.
            first, self.first = self.first, None
            (first or self.top.focus_lastfor()).focus_set()

    def focus(self, control):
        """Give a control the keyboard. macOS shows the dialog before this, Windows and Linux only after it."""
        if not self.top.winfo_ismapped():
            self.first = control
        control.focus_set()

    def text(self, value, color=INK, size=13, bold=False, pady=(4, 6)):
        label = self.ui.label(self.body, value, size, bold, color, wrap=WIDTH - 50)
        label.pack(fill='x', pady=tuple(map(self.ui.px, pady)))
        return label

    def note(self, value, colors=WARN):
        box = tk.Frame(self.body, bg=colors[0], padx=self.ui.px(12), pady=self.ui.px(9))
        box.pack(fill='x', pady=self.ui.px(5))
        self.ui.label(box, value, 13, fg=colors[1], wrap=WIDTH - 76).pack(fill='x')
        return box

    def check(self, text, checked=False, command=None):
        box = style.Check(self.body, self.ui, text, checked, command, WIDTH - 90)
        box.pack(fill='x', pady=self.ui.px(4))
        return box

    def field(self, label, value='', **kw):
        self.ui.label(self.body, label, 13, True).pack(fill='x', pady=(self.ui.px(10), self.ui.px(4)))
        field = style.Field(self.body, self.ui, value, **kw)
        field.pack(fill='x', pady=(0, self.ui.px(2)))
        return field

    def button(self, label, action, kind='secondary', side='right'):
        button = style.Button(self.foot, self.ui, label, action, kind, height=36)
        button.pack(side=side, padx=self.ui.px(3))
        self.buttons[label] = button
        return button

    def say(self, message, color=BAD[1]):
        self.status.configure(text=message, fg=color)
        if message:
            self.status.pack(side='bottom', fill='x', padx=self.ui.px(24), pady=(self.ui.px(6), 0))
        else:
            self.status.pack_forget()

    def close(self):
        if self.app.dialog is not self:
            return
        self.app.dialog = None
        self.top.grab_release()
        self.top.destroy()
        if self.before and self.before.winfo_exists():
            self.before.focus_set()
        if self.app.later:
            self.app.schedule('later', 1, self.app.go_on)   # after what this dialog starts itself


def ask(app, heading, path, text, label, action, kind='primary', focus=True):
    """A plain question before a change."""
    dialog = Dialog(app, heading, path, text)

    def done():
        dialog.close()
        action()
    go = dialog.button(label, done, kind)
    cancel = dialog.button('Cancel', dialog.close)
    # What cannot be undone must not happen with a single press of Return.
    dialog.focus(go if focus else cancel)
    return dialog


def chat(app, row):
    dialog = ask(app, f'Send chats of {row["alias"]}?', row['path'],
                 'Lab members can read new chats on the website and in ChatGPT.', 'Turn on Chat',
                 lambda: app.set_mode(row, 'chat'))
    dialog.text('[private] in a message keeps it here.', GRAY)
    return dialog


def waiting(app, row, mode, number):
    dialog = Dialog(app, f'{number} message{"" if number == 1 else "s"} not sent yet', row['path'],
                    'Send first, or delete for good?')

    def choose(value):
        dialog.close()
        app.set_mode(row, mode, waiting=value)
    dialog.focus(dialog.button('Send first', lambda: choose('send'), 'primary'))
    dialog.button('Delete', lambda: choose('delete'), 'danger')
    dialog.button('Cancel', dialog.close)


def connect(app, row):
    dialog = Dialog(app, f'Connect {row["alias"]}', row['path'], 'Links this folder to the website.')
    match = dialog.check(GROUP)

    def done():
        dialog.close()
        app.run(f'Connecting {row["alias"]}', 'connect', key=row['key'], confirmed=True, match=match.checked)
    dialog.match = match
    dialog.focus(dialog.button('Connect', done, 'primary'))
    dialog.button('Cancel', dialog.close)


def apps(app, row):
    dialog = Dialog(app, 'Recording apps', row['path'])
    boxes = {name: dialog.check(text, name in row.get('clients', '').split(',')) for name, text in APP_NAMES.items()}
    dialog.text('Then approve the hooks: /hooks. In Antigravity: Trust.', GRAY)

    def done():
        clients = ','.join(name for name, box in boxes.items() if box.checked)
        if not clients:
            return dialog.say('Choose at least one app.')
        dialog.close()
        app.run(f'Changing the apps of {row["alias"]}', 'apps', key=row['key'], clients=clients, confirmed=True)
    dialog.apps = boxes
    dialog.focus(dialog.button('Save', done, 'primary'))
    dialog.button('Cancel', dialog.close)


def aside(app, row):
    chats = row.get('aside') or []
    number = len(chats)
    dialog = Dialog(app, f'{number} message{"" if number == 1 else "s"} set aside', row['path'])
    ui, s = app.ui, app.ui.px

    def decide(action, chat):
        dialog.close()
        app.run('Retrying the message' if action == 'retry_chat' else 'Keeping the message here', action,
                key=row['key'], chat=chat, confirmed=True)

    def keep(chat):
        ask(app, 'Keep this message here?', row['path'], 'It will never be sent.', 'Keep here',
            lambda: decide('keep_chat', chat), focus=False)
    dialog.chats = {}
    for chat_row in chats[:20]:
        box = tk.Frame(dialog.body, bg=SOFT, padx=s(12), pady=s(10))
        box.pack(fill='x', pady=s(4))
        asked = chat_row.get('asked')
        if asked:
            when = datetime.fromisoformat(asked.replace('Z', '+00:00')).astimezone()
            head = f'{when:%d %b %H:%M} · {APP_NAMES.get(chat_row.get("client"), "")}'
        else:
            head = 'Local record gone'
        ui.label(box, head, 12, fg=GRAY).pack(fill='x')
        ui.label(box, style.short(chat_row.get('text') or 'Text hidden', ui.face(13, True),
                                  s(WIDTH - 76)), 13, True).pack(fill='x', pady=s(2))
        ui.label(box, REASONS.get(chat_row.get('reason'), 'Could not be sent'), 12, fg=WARN[1],
                 wrap=WIDTH - 76).pack(fill='x')
        line = tk.Frame(box, bg=SOFT)
        line.pack(fill='x', pady=(s(6), 0))
        retry = style.Button(line, ui, 'Retry', lambda c=chat_row['chat']: decide('retry_chat', c), height=30)
        retry.pack(side='left')
        kept = style.Button(line, ui, 'Keep here', lambda c=chat_row['chat']: keep(c), height=30)
        kept.pack(side='left', padx=s(4))
        dialog.chats[chat_row['chat']] = (retry, kept)
    if number > 20:
        dialog.text(f'{number - 20} more…', GRAY)
    dialog.focus(dialog.button('Close', dialog.close))


def clear_text(app, row):
    number = row.get('old_text', 0)
    ask(app, f'Delete {number} old chat text{"" if number == 1 else "s"}?', row['path'],
        'For good, on this computer only.', 'Delete',
        lambda: app.run('Deleting old chat text', 'clear_text', key=row['key'], count=number, confirmed=True),
        'danger', focus=False)


def confirm(app, row, action):
    heading, text, label = {
        'update': ('Update helper', 'Updates the Project Monitor files in this folder.', 'Update'),
        'forget': ('Remove from list', 'Its files stay.', 'Remove'),
    }[action]
    ask(app, heading, row['path'], text, label,
        lambda: app.run(f'{heading}: {row["alias"]}', action, key=row['key'], confirmed=True))


def computer_name(app, name):
    dialog = Dialog(app, 'Name this computer', text='Other computers see this name.')
    field = dialog.field('Name', name)
    field.entry.configure(validate='key', validatecommand=(field.register(lambda value: len(value) <= 40), '%P'))

    def done():
        if not field.get().strip():
            return dialog.say('Enter a name.')
        dialog.close()
        app.run('Saving the name', 'computer_name', name=field.get().strip(), confirmed=True)
    dialog.name = field
    dialog.button('Save', done, 'primary')
    dialog.button('Cancel', dialog.close)
    dialog.focus(field.entry)


def add_folder(app, picked):
    dialog = Dialog(app, 'Add folder', picked['path'], 'Starts at Off: nothing is recorded or sent.')
    alias = dialog.field('Project ID', picked.get('alias', ''))
    alias.entry.configure(validate='key', validatecommand=(alias.register(lambda value: len(value) <= 40), '%P'))
    app.ui.label(dialog.body, 'Record', 13, True).pack(fill='x', pady=(app.ui.px(10), app.ui.px(2)))
    detected = (picked.get('detected') or '').split(',')
    boxes = {name: dialog.check(text, name in detected) for name, text in APP_NAMES.items()}
    match = dialog.check(GROUP) if picked.get('github') else None
    if match:       # not one more app
        match.pack_configure(pady=(app.ui.px(16), app.ui.px(4)))
    connectable = not any(row.get('protected') for row in app.rows)

    def done(connecting):
        clients = ','.join(name for name, box in boxes.items() if box.checked)
        if not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_-]{0,39}', alias.get()):
            dialog.focus(alias.entry)
            return dialog.say('Use letters, numbers, - or _.')
        if not clients:
            return dialog.say('Choose at least one app.')
        dialog.close()
        fields = dict(key=picked['key'], clients=clients, alias=alias.get(), confirmed=True)
        if connecting:
            app.run(f'Adding and connecting {alias.get()}', 'setup', match=bool(match and match.checked), **fields)
        else:
            app.run(f'Adding {alias.get()}', 'add', **fields)

    def change():
        dialog.close()
        app.add_folder()
    dialog.alias, dialog.apps, dialog.match = alias, boxes, match
    if connectable:
        dialog.button('Add and connect', lambda: done(True), 'primary')
    dialog.button('Add', lambda: done(False), 'secondary' if connectable else 'primary')
    dialog.button('Cancel', dialog.close)
    dialog.button('Change folder', change, 'link', 'left')
    dialog.focus(alias.entry)


def pairing(app, code):
    """Shown while a connection waits for the pairing of this computer."""
    dialog = app.dialog
    if dialog and dialog.kind == 'busy':
        return
    if not dialog or dialog.kind != 'pairing':
        if not code:
            return

        def cancel():
            wait = Dialog(app, 'Cancelling', text='One moment…', kind='busy',
                          on_close=lambda: None)
            app.call('cancel', lambda data, error: error and app.dialog is wait and wait.say(error))
        dialog = Dialog(app, 'Pair this computer', text=
                        'Paste this code on the website within 15 minutes. Keep this window open.',
                        kind='pairing', on_close=cancel)
        dialog.code = dialog.field('Private code', code, readonly=True, size=15)
        dialog.state = dialog.text('Waiting for approval…', GRAY, pady=(10, 4))

        def copy():
            app.root.clipboard_clear()
            app.root.clipboard_append(dialog.code.get())
            dialog.say('Copied', style.ACCENT)
        dialog.button('Open website ↗', lambda: app.open('setup'), 'primary')
        dialog.focus(dialog.button('Copy code', copy))
        dialog.button('Cancel', cancel, side='left')
    if code:
        dialog.code.value.set(code)
    else:
        dialog.state.configure(text='Approved. Connecting…')


def removal(app, row=None):
    """Remove one project, or uninstall. Counts first, then the tick and the typed word."""
    whole = row is None
    word, action = ('UNINSTALL', 'uninstall') if whole else ('REMOVE', 'remove')
    dialog = Dialog(
        app, 'Uninstall Project Monitor' if whole else 'Remove project',
        '' if whole else row['path'],
        'Removes the app and its local records. Your files and the website stay.' if whole else
        'Stops recording and sending. Your files stay.')
    ui, s = app.ui, app.ui.px
    state = dict(approval='', generation=0, review=None)
    key = '' if whole else row['key']

    def destructive():
        return whole or dialog.purge.checked

    def ready():
        return (state['review'] is not None and state['review'] == app.review and dialog.confirm.get() == word
                and (not destructive() or bool(state['approval']) and dialog.warning.checked))

    def update(*_):
        dialog.submit.set(enabled=ready())

    def submit():
        if app.dialog is not dialog:
            return
        if state['review'] not in (None, app.review):
            return load()       # A newer list came meanwhile: show its counts.
        if not ready():
            return
        fields = dict(confirmed=True, review=state['review'], purge=destructive(), phrase=word)
        if destructive():
            fields['approval'] = state['approval']
        if whole:
            fields['clear'] = True
        else:
            fields['key'] = key
        dialog.close()
        app.run('Uninstalling' if whole else f'Removing {row["alias"]}', action, **fields)

    dialog.purge = None if whole else dialog.check('Also delete its local history')
    summary = tk.Frame(dialog.body, bg=PAPER)
    summary.pack(fill='x')
    rest = tk.Frame(dialog.body, bg=PAPER)
    rest.pack(fill='x')
    dialog.warning = style.Check(rest, ui, 'Delete these records for good', False, update, WIDTH - 90)
    typed = ui.label(rest, f'Type {word} to confirm', 13, True)
    typed.pack(side='bottom', fill='x')
    dialog.confirm = style.Field(dialog.body, ui, '')
    dialog.confirm.pack(fill='x', pady=(s(4), s(6)))
    dialog.confirm.value.trace_add('write', update)

    def line(text, color=INK, bold=False):
        ui.label(summary, text, 13, bold, color, wrap=WIDTH - 50).pack(fill='x', pady=s(1))

    def clear_summary():
        for child in summary.winfo_children():
            child.destroy()
        summary.configure(height=1)     # An emptied frame would keep its old height.

    def preview(data):
        """The counts of what would be deleted. An incomplete answer approves nothing."""
        history, assets, paths = data.get('history') or {}, data.get('assets') or {}, data.get('paths')
        labels = (('folders', 'Folders'), ('turns', 'Chat records'), ('summaries', 'Summaries'), ('drafts', 'Drafts'))

        def count(value):
            return type(value) is int and value >= 0
        complete = (isinstance(data.get('approval'), str) and data['approval']
                    and all(count(history.get(k)) for k in [k for k, _ in labels] + ['versions', 'unverified'])
                    and isinstance(paths, list) and all(isinstance(p, str) for p in paths))
        if whole:
            complete = complete and (count(assets.get('backups')) and count(assets.get('checkouts'))
                                     and isinstance(assets.get('environment'), bool)
                                     and isinstance(assets.get('retained'), list))
        if not complete:
            return False
        numbers = [(label, history[name]) for name, label in labels]
        if whole:
            numbers.append(('Copies of the app', assets['checkouts'] + assets['backups']))
        grid = tk.Frame(summary, bg=SOFT, padx=s(12), pady=s(8))
        grid.pack(fill='x', pady=s(5))
        grid.grid_columnconfigure(0, weight=1)
        for number, (label, value) in enumerate(numbers):
            ui.label(grid, label).grid(row=number, column=0, sticky='w')
            ui.label(grid, str(value), 13, True).grid(row=number, column=1, sticky='e')
        if history['unverified']:
            line(f'{history["unverified"]} without a verified backup', WARN[1], True)
        if whole:
            line(', '.join(Path(path).name for path in paths), GRAY)
            if assets['retained']:
                line('Stays: ' + ', '.join(assets['retained']), GRAY)
        return True

    def failed(message):
        clear_summary()
        ui.label(summary, message, 13, fg=BAD[1], wrap=WIDTH - 50).pack(fill='x', pady=s(4))
        dialog.retry = style.Button(summary, ui, 'Retry', load, height=30)
        dialog.retry.pack(anchor='w', pady=s(4))

    def load():
        """Ask for a fresh list, so that the counts belong to what is there now."""
        state['generation'] += 1
        version = state['generation']
        state.update(approval='', review=None)
        dialog.warning.set(checked=False, enabled=False)
        dialog.confirm.value.set('')
        dialog.confirm.entry.configure(state='disabled')
        if destructive():
            dialog.warning.pack(fill='x', pady=s(6), side='top')
        else:
            dialog.warning.pack_forget()
        clear_summary()
        line('Checking…', GRAY)
        update()

        def current():
            return version == state['generation'] and app.dialog is dialog

        def previewed(data, error):
            if not current():
                return
            clear_summary()
            if error or not preview(data):
                return failed(error or 'Incomplete preview. Try again.')
            state['approval'] = data['approval']
            dialog.warning.set(enabled=True)
            dialog.confirm.entry.configure(state='normal')
            update()

        def listed(error):
            if not current():
                return
            if error or (not whole and not app.row(key)):
                return failed(error or 'This folder is not in the list any more.')
            state['review'] = app.review
            if destructive():
                return app.call('preview_removal', previewed, key=key, review=app.review, whole=whole)
            clear_summary()
            dialog.confirm.entry.configure(state='normal')
            dialog.focus(dialog.confirm.entry)
            update()
        app.refresh(listed)

    if dialog.purge:
        dialog.purge.command = load
    dialog.submit = dialog.button('Uninstall' if whole else 'Remove project', submit, 'danger')
    dialog.focus(dialog.button('Cancel', dialog.close))
    dialog.load = load
    load()
    return dialog


def help(app):
    dialog = Dialog(app, 'Help')
    grid = tk.Frame(dialog.body, bg=PAPER)
    grid.pack(fill='x', pady=app.ui.px(4))
    for number, (name, text) in enumerate((
            ('Off', 'Nothing recorded, nothing sent'), ('Summary', 'Notes only'), ('Chat', 'Chats and notes'),
            ('[private]', 'Keeps that message here'), ('Window closed', 'Sending goes on'))):
        app.ui.label(grid, name, 13, True).grid(row=number, column=0, sticky='w', pady=app.ui.px(4))
        app.ui.label(grid, text, 13, fg=GRAY).grid(row=number, column=1, sticky='w', padx=app.ui.px(18))
    dialog.focus(dialog.button('Close', dialog.close, 'primary'))
