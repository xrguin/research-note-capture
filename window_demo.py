"""A service with fictional data for tests and pictures. It is not installed.

`python3 window_demo.py` opens the window with it. Nothing on this computer is read or changed, apart from one
small picture that it writes into a temporary folder.
"""
from datetime import date, timedelta
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib

# The fields of every request, besides `id` and `action`. The first set is required, the second may be there.
FIELDS = {
    'list': '', 'live': '', 'status': '', 'cancel': '', 'ready': '', 'picked': 'path', 'open': 'what key',
    'mode': 'key mode confirmed', 'interval': 'key minutes confirmed', 'send_now': 'key confirmed',
    'clear_text': 'key count confirmed', 'apps': 'key clients confirmed', 'add': 'key clients alias confirmed',
    'setup': 'key clients alias confirmed match', 'connect': 'key confirmed match', 'update': 'key confirmed',
    'forget': 'key confirmed', 'retry_chat': 'key chat confirmed', 'keep_chat': 'key chat confirmed',
    'preview_removal': 'key review whole', 'remove': 'key confirmed review purge phrase',
    'uninstall': 'confirmed review purge phrase clear approval',
    'computer_name': 'name confirmed',
    'research': 'day', 'save_figures': 'key day keep drop', 'halt': 'key confirmed',
}
OPTIONAL = {'mode': {'waiting'}, 'remove': {'approval'}, 'open': {'day', 'figure'}}
# Answered at once. All others answer "busy" and finish later.
DIRECT = {'computer_name', 'list', 'live', 'status', 'cancel', 'ready', 'open', 'preview_removal', 'research', 'halt'}
WHILE_BUSY = {'status', 'cancel', 'live', 'open', 'research', 'halt'}
CLIENTS = ('claude', 'codex', 'antigravity', 'claude,codex', 'claude,antigravity', 'codex,antigravity', 'claude,codex,antigravity')


class Problem(Exception):
    pass


def require(condition, message='Invalid operation.'):
    if not condition:
        raise Problem(message)


def plot(path, width=240, height=140):
    """A small error plot as a PNG file, written without any library."""
    pixels = bytearray(b'\xff' * (width * height * 3))

    def dot(x, y, color, thick=2):
        for a in range(thick):
            for b in range(thick):
                if 0 <= x + a < width and 0 <= y + b < height:
                    at = 3 * ((y + b) * width + x + a)
                    pixels[at:at+3] = color
    for y in range(12, height - 14):
        dot(18, y, b'\x88\x88\x88', 1)
    for x in range(18, width - 8):
        dot(x, height - 15, b'\x88\x88\x88', 1)
        t = (x - 18) / (width - 26)
        dot(x, int(height - 26 - (height - 50) * (1 - 2.71828 ** (-4*t))), b'\x1d\x9e\x75', 3)
        dot(x, int(30 + (height - 58) * 2.71828 ** (-3*t)), b'\x25\x7d\xe0', 3)

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    rows = b''.join(b'\0' + bytes(pixels[y*width*3:(y+1)*width*3]) for y in range(height))
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
                           + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


def picture(path, kind, width=320, height=200):
    """A small figure as a PNG file: 0 two curves, 1 a heat map, 2 bars."""
    if kind % 3 == 0:
        return plot(path, width, height)
    pixels = bytearray(b'\xff' * (width * height * 3))

    def fill(x1, y1, x2, y2, color):
        for y in range(max(0, y1), min(height, y2)):
            pixels[3*(y*width + x1):3*(y*width + x2)] = color * (x2 - x1)
    if kind % 3 == 1:
        for column in range(8):
            for line in range(5):
                strength = .12 + .85 * abs(((column * 3 + line * 5 + kind) % 11) / 10)
                color = bytes(round(255 + (c - 255) * strength) for c in (29, 158, 117))
                fill(24 + column*35, 12 + line*35, 24 + column*35 + 34, 12 + line*35 + 34, color)
    else:
        fill(24, height - 17, width - 10, height - 15, b'\x88\x88\x88')
        for column, part in enumerate((.55, .82, .4, .68, .3, .5)):
            fill(40 + column*45, int(height - 17 - part*(height - 40)), 68 + column*45, height - 17, b'\x25\x7d\xe0')

    def chunk(name, data):
        return struct.pack('>I', len(data)) + name + data + struct.pack('>I', zlib.crc32(name + data))
    rows = b''.join(b'\0' + bytes(pixels[y*width*3:(y+1)*width*3]) for y in range(height))
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
                           + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


LONG_FIGURE = 'error_of_the_coarse_grid_against_step_size_run_042_final.png'
NOTES = ('Compared three grid sizes and kept the middle one.',
         'Fixed the axis units and redrew the error plot.',
         'Ran the sweep over five step sizes. The error stops falling below 0.02 s, so the finer grid adds '
         'computing time and nothing else.',
         'Checked the baseline against last week\u2019s result. They agree to the third digit.',
         'Wrote the first half of the methods section.')


def figure_of(name, at, **other):
    stem = os.path.splitext(name)[0]
    result = dict(id=f'{zlib.crc32(name.encode()):08x}-{int(at)}', name=name, path=f'results/{stem}{name[len(stem):]}',
                  at=at, origin='here', saved=False, new=False, picture=None, state='', kind=0)
    result.update(other)
    return result


def row(key, name, mode, **other):
    home = os.path.expanduser('~')
    result = dict(key=key, path=os.path.join(home, 'Research', name), name=name, alias=name, clients='claude,codex',
                  observed=['claude', 'codex'], registered=True, connected=True, stopped=False, paused=mode == 'off',
                  protected=False, aside=[], issue='', mode=mode, pending='', minutes=60, waiting=0, old_text=0, site='')
    result.update(other)
    return result


def sample_rows():
    aside = [dict(chat=4, client='claude', asked='2026-12-23T09:12:00.000Z', reason='relay_limit',
                  text='Compare the three grid sizes and write the table for the report'),
             dict(chat=7, client='codex', asked='2026-12-23T11:40:00.000Z', reason='content_filter', text='')]
    return [row('k1', 'pendulum-demo', 'chat', clients='claude,codex,antigravity', observed=['claude', 'codex', 'antigravity']),
            row('k2', 'paper-demo', 'summary', minutes=180, old_text=12),
            row('k3', 'grid-study', 'chat', aside=aside, clients='claude', observed=['claude']),
            row('k5', 'review-notes', 'chat', site='lowered'),
            row('k4', 'old-tests', 'off', connected=False, registered=False, clients='codex', observed=[])]


class Demo:
    def __init__(self, rows=None, delay=.5, pair_seconds=8, computer='This Mac', setup=False, folder=None):
        self.rows = sample_rows() if rows is None else rows
        self.delay, self.pair_seconds, self.computer, self.setup = delay, pair_seconds, computer, setup
        self.folder = Path(folder or tempfile.mkdtemp(prefix='pm-window-demo-'))
        plot(self.folder / 'grid_error.png')
        self.now = time.time()
        self.task, self.review, self.approval, self.pick = None, 0, None, None
        self.paired, self.approved, self.cancelled, self.ready = False, False, False, False
        self.requests, self.opened, self.issues = [], [], {'k2': [dict(
            text='Offline, not sent since 11:20', do='send_now')]}
        self.fail = {}      # action -> error sentence, for tests
        self.named = {'name': 'Desk Mac', 'asked': True}
        self.research_days, self.kept = None, {}

    def hello(self):
        return {'hello': {'version': '24', 'computer': self.computer, 'setup': self.setup, 'tk_old': False}}

    def answer(self, message):
        try:
            return {'id': message.get('id'), 'data': self.handle({k: v for k, v in message.items() if k != 'id'})}
        except Problem as exc:
            return {'id': message.get('id'), 'error': str(exc)}

    def find(self, key):
        found = next((item for item in self.rows if item['key'] == key), None)
        require(found, 'Refresh and select an authorized folder.')
        return found

    def busy(self):
        return bool(self.task and self.task['state'] == 'busy')

    def handle(self, data):
        self.requests.append(data)
        action = data.get('action')
        require(action in FIELDS, 'Unknown operation.')
        given = set(data) - {'action'}
        required = set(FIELDS[action].split())
        require(required <= given <= required | OPTIONAL.get(action, set()),
                f'Wrong fields for {action}: {sorted(given)}')
        require(data.get('confirmed', True) is True, 'Review this change first.')
        require(not self.busy() or action in WHILE_BUSY, 'Wait for the current operation to finish.')
        if action in self.fail and action in DIRECT:
            raise Problem(self.fail[action])
        if action in DIRECT:
            return getattr(self, 'do_' + action)(data)
        self.check(action, data)
        self.task = dict(state='busy', action=action, data=data, started=time.monotonic())
        self.approved, self.cancelled = False, False
        return dict(state='busy', action=action)

    def check(self, action, data):
        if action == 'picked':
            require(isinstance(data['path'], str) and data['path'])
        elif action in ('add', 'setup'):
            require(self.pick and data['key'] == self.pick['key'], 'Choose the folder again.')
            require(re.fullmatch('[A-Za-z0-9][A-Za-z0-9_-]{0,39}', data['alias']),
                    'Use a project ID of up to 40 letters, digits, underscores or dashes.')
            require(data['clients'] in CLIENTS, 'Choose a recording client.')
        elif action != 'uninstall':
            self.find(data['key'])
        if action == 'mode':
            require(data['mode'] in ('off', 'summary', 'chat') and data.get('waiting', 'send') in ('send', 'delete'))
        if action == 'interval':
            require(type(data['minutes']) is int and 5 <= data['minutes'] <= 10080)
        if action == 'apps':
            require(data['clients'] in CLIENTS, 'Choose a recording client.')
        if action in ('retry_chat', 'keep_chat'):
            require(type(data['chat']) is int, 'Choose a chat from the list.')
        if action in ('remove', 'uninstall'):
            require(data['review'] == f'review-{self.review}' and
                    data['phrase'] == ('REMOVE' if action == 'remove' else 'UNINSTALL'),
                    'Review the current list and confirm removal.')
            require(not data['purge'] or data.get('approval') == self.approval,
                    'Review the current deletion counts before confirming.')
            if action == 'uninstall':
                require(data['clear'] is True and data['purge'] is True, 'Review the uninstall preview first.')

    # ---- answered at once ----
    def do_list(self, _):
        self.review += 1
        self.approval = None
        rows = []
        for item in self.rows:
            modes = ['off', 'summary', 'chat'] if item['connected'] else ['off', 'summary']
            rows.append(dict(item, modes=[] if item['protected'] else item.get('modes', modes)))
        return json.loads(json.dumps(dict(rows=rows, platform=sys.platform, review=f'review-{self.review}',
                                          setupProbe=self.setup and not self.ready, computer=self.named)))

    def do_computer_name(self, data):
        require(isinstance(data['name'], str) and 0 < len(data['name']) <= 40,
                '1 to 40 characters, no links or paths.')
        self.named = {'name': data['name'], 'asked': True}
        return {'message': 'Saved'}

    def do_ready(self, _):
        require(self.setup, 'Setup confirmation is unavailable.')
        self.ready = True
        return {}

    def do_open(self, data):
        require(data['what'] in ('folder', 'website', 'figure', 'setup', 'selected', 'day_figure'))
        if data['what'] not in ('website', 'setup'):
            self.find(data['key'])
        extra = ()
        if data['what'] in ('selected', 'day_figure'):
            require(data.get('day'))
            extra = (data['day'],) + ((data['figure'],) if data['what'] == 'day_figure' else ())
        self.opened.append((data['what'], data['key'], *extra))
        return {}

    def do_halt(self, data):
        """Recording is off. The window asks for the rest with `mode`."""
        self.find(data['key']).update(mode='off', paused=True, pending='')
        return {}

    def do_cancel(self, _):
        require(self.busy() and self.task['action'] in ('setup', 'connect'), 'No pairing is open.')
        self.cancelled = True
        return {}

    def do_preview_removal(self, data):
        require(data['review'] == f'review-{self.review}', 'Refresh the folder list and review removal again.')
        whole = data['whole']
        require(data['key'] == '' if whole else self.find(data['key']))
        self.approval = f'approval-{self.review}-{data["key"]}'
        number = len(self.rows) if whole else 1
        history = dict(folders=number, turns=46 * number, summaries=9 * number, versions=14 * number,
                       drafts=2, pending=1, unverified=60 * number + 3)
        paths = [item['path'] for item in (self.rows if whole else [self.find(data['key'])])]
        assets = dict(backups=2, checkouts=1, environment=True, retained=['research-notes.md']) if whole else {}
        return dict(approval=self.approval, paths=paths, history=history, assets=assets)

    def do_status(self, _):
        task = self.task
        if not task:
            return {'state': 'idle'}
        if task['state'] == 'done':
            return task['result']
        action, now = task['action'], time.monotonic()
        busy = dict(state='busy', action=action)
        if self.cancelled:
            return self.done(error='Connection cancelled. Retry Connect without changing the folder registration.')
        if action in ('setup', 'connect') and not self.paired:
            if not self.approved and now - task['started'] < self.pair_seconds:
                return dict(busy, pair='PM-DEMO-7K4Q-92XD') if now - task['started'] >= self.delay / 2 else busy
            if not task.get('approved'):
                task['approved'] = now
            if now - task['approved'] < self.delay:
                return dict(busy, enrolling=True)
            self.paired = True
        elif now - task['started'] < self.delay:
            return busy
        if action in self.fail:
            return self.done(error=self.fail[action])
        try:
            return self.done(**getattr(self, 'do_' + action)(task['data']))
        except Problem as exc:
            return self.done(error=str(exc))

    def done(self, **result):
        self.task = dict(state='done', result=dict(state='done', **result))
        return self.task['result']

    def do_live(self, _):
        now = self.now
        midnight = time.mktime(time.localtime(now)[:3] + (0, 0, 0, 0, 0, -1))

        def spans(*hours):
            return [[max(midnight, now + a*3600), max(midnight + 60, now + b*3600)] for a, b in hours]
        folders = []
        for item in self.rows:
            if item['mode'] == 'off' or item['protected']:
                continue
            chats = [dict(app='claude', computer='This Mac', busy=True, doing='changed control.py', at=now - 12,
                          spans=spans((-6.2, -5.3), (-4.1, -2.7), (-.9, 0))),
                     dict(app='claude', computer='This Mac', busy=False, doing='finished its turn', at=now - 2400,
                          spans=spans((-2.3, -1.6), (-1.1, -.66))),
                     dict(app='antigravity', computer='This Mac', busy=False, doing='finished its turn', at=now - 480,
                          spans=spans((-5, -4.6), (-1.4, -.13))),
                     dict(app='claude', computer='Linux lab', busy=True, doing='', at=now - 180, other=True,
                          spans=spans((-5.6, -3.9), (-2.2, -.05))),
                     dict(app='codex', computer='Windows PC', busy=False, doing='', at=now - 7200, other=True,
                          spans=spans((-3.3, -2.6)))]
            first, second = item['key'] == 'k1', item['key'] == 'k3'
            earlier = dict(text='Set up the grid study.', at=now - 2*86400, computer='This Mac')
            folders.append(dict(
                key=item['key'], name=item['alias'], mode=item['mode'], pending=item['pending'],
                sent=now - 1500, next=now - 1500 + item['minutes']*60,
                goal=dict(text='Compare three grid sizes', done=2, of=5) if first else
                dict(text='Find a stable step size', done=0, of=0) if second else None,
                chats=chats if first else chats[:1] if second else [],
                figure=dict(name='grid_error.png', path=str(self.folder / 'grid_error.png'), at=now - 240) if first else None,
                latest=dict(text='Fixed the axis units and redrew the error plot.', at=now - 900,
                            computer='Linux lab') if first else earlier if second else None,
                issues=self.issues.get(item['key'], [])))
        off = [item['alias'] for item in self.rows if item['mode'] == 'off']
        return dict(at=time.time(), day=time.strftime('%Y-%m-%d', time.localtime(now)), folders=folders, off=off)

    # ---- the Research page ----
    def history(self, figures=None, days=4):
        """The fictional days of the Research page. Tests change the result of this or call it again."""
        today = date.fromtimestamp(self.now)

        def noon(back):
            return time.mktime((today - timedelta(back)).timetuple()) + 12*3600

        def entry(at, computer, app, text):
            return dict(at=at, computer=computer, app=app, text=text)

        def project(row_key, at, entries=(), chats=0, shown=(), after=None, decision=None):
            computers = list(dict.fromkeys(e['computer'] for e in entries))
            return dict(key=row_key, chats=chats, computers=computers, entries=list(entries),
                        next=after and dict(text=after, at=at, computer='This Mac'),
                        decision=decision and dict(text=decision, at=at, computer='Linux lab'), figures=list(shown))
        result = {}
        at = noon(0)
        entries = [entry(at - 8400, 'This Mac', 'claude', NOTES[0]), entry(at - 1200, 'Linux lab', 'claude', NOTES[1]),
                   entry(at + 3600, 'Windows PC', 'codex', NOTES[2]), entry(at + 7200, 'This Mac', 'codex', NOTES[3])]
        if figures is None:
            shown = [figure_of('grid_error.png', at + 660), figure_of('phase_map.png', at + 1500, kind=1, state='changed'),
                     figure_of('cost_by_size.png', at + 2400, kind=2), figure_of(LONG_FIGURE, at + 3100, kind=1),
                     figure_of('report_tables.pdf', at + 3600, kind=None),
                     figure_of('broken_export.png', at + 3900, kind='broken')]
        else:
            shown = [figure_of(f'sweep_{n:02d}.png', at + 60*n, kind=n) for n in range(1, figures + 1)]
        result[0] = [project('k1', at, entries, 4, shown, 'Repeat the test with a longer horizon.',
                             'Keep the coarse grid as a baseline?'),
                     project('k2', at, [entry(at - 3000, 'This Mac', 'claude', NOTES[4])], 1),
                     project('k3', at)]
        at = noon(1)
        result[1] = [project('k1', at, [entry(at, 'This Mac', 'claude', NOTES[0])], 2,
                             [figure_of('grid_error.png', at + 300, saved=True),
                              figure_of('old_mesh.png', at + 900, kind=2, saved=True, state='gone'),
                              figure_of('scratch.png', at + 1500, kind=1)])]
        for back in range(2, days):
            at = noon(back)
            result[back] = [project('k1', at, [entry(at, 'Linux lab', 'claude', NOTES[back % len(NOTES)])],
                                    1 + back % 3, [figure_of('grid_error.png', at + 100)] if back % 2 else [])]
        self.research_days = {(today - timedelta(back)).isoformat(): projects for back, projects in result.items()}
        self.today = today.isoformat()
        return self.research_days

    def made(self, figure):
        """The small picture of a figure, made when it is first asked for."""
        kind = figure.pop('kind', None)
        if kind is None:
            return
        path = self.folder / f'small-{figure["id"]}.png'
        if kind == 'broken':
            path.write_bytes(b'this is not a picture')
        elif not path.exists():
            same = self.folder / f'kind-{kind % 3}.png'
            if not same.exists():
                picture(same, kind % 3)
            path.write_bytes(same.read_bytes())
        figure['picture'] = str(path)

    def do_research(self, data):
        if self.research_days is None:
            self.history()
        day = data['day'] or self.today
        watched = {item['key']: item for item in self.rows if item['mode'] != 'off' and not item['protected']}
        projects = []
        found = {project['key']: project for project in self.research_days.get(day, [])}
        for key, item in watched.items():     # Every watched folder has its place, also on a day without work.
            project = found.get(key) or dict(key=key, chats=0, computers=[], entries=[], next=None, decision=None,
                                             figures=[])
            for figure in project['figures']:
                self.made(figure)
            projects.append(dict(project, name=item['alias'], mode=item['mode'],
                                 folder=f'{item["name"]}/selected_figures/{day}'))
        days = []
        for name in sorted(set(self.research_days) | {self.today}, reverse=True):
            found = [p for p in self.research_days.get(name, []) if p['key'] in watched]
            known = [p['chats'] for p in found if p['chats'] is not None]
            days.append(dict(day=name, chats=sum(known) if known or not found else None,
                             entries=sum(len(p['entries']) for p in found),
                             figures=sum(len(p['figures']) for p in found)))
        days = [d for d in days if d['day'] == self.today or d['chats'] or d['entries'] or d['figures']][:60]
        return json.loads(json.dumps(dict(day=day, today=self.today, days=days, projects=projects)))

    def do_save_figures(self, data):
        item = self.find(data['key'])
        project = next(p for p in self.research_days[data['day']] if p['key'] == data['key'])
        known = {f['id'] for f in project['figures']}
        require(set(data['keep'] + data['drop']) <= known, 'The figures changed. Look at the day again.')
        for figure in project['figures']:
            if figure['id'] in data['keep'] + data['drop']:
                figure['saved'] = figure['id'] in data['keep']
        number = len(data['keep'])
        return dict(message=f'{number} saved' if number else 'None saved')

    # ---- long actions, run when their time is over ----
    def do_picked(self, data):
        name = Path(data['path']).name or 'folder'
        self.pick = dict(key=f'pick-{len(self.requests)}', path=data['path'], name=name)
        alias = re.sub('[^A-Za-z0-9_-]+', '-', name).lstrip('-_')[:40]
        return dict(picked=dict(self.pick, alias=alias, detected='claude,codex,antigravity', github=True, retained=False))

    def do_add(self, data, connected=False):
        item = row(data['key'], self.pick['name'], 'off', alias=data['alias'], path=self.pick['path'],
                   clients=data['clients'], observed=[], connected=connected, registered=connected)
        self.rows.append(item)
        if connected:
            return dict(message=f'{data["alias"]} connected')
        return dict(message=f'{data["alias"]} added')

    def do_setup(self, data):
        return self.do_add(data, True)

    def do_connect(self, data):
        item = self.find(data['key'])
        item.update(connected=True, registered=True)
        return dict(message=f'{item["alias"]} connected')

    def do_mode(self, data):
        item, mode = self.find(data['key']), data['mode']
        # Chats wait while their consent lasts: on Chat, and after an Off whose question is still open.
        leaving = mode != 'chat' and (item['mode'] == 'chat' or item['mode'] == 'off' and item['waiting'] > 0)
        send = data.get('waiting') == 'send'
        if leaving and item['waiting'] and ('waiting' not in data or send and self.fail.get('send')):
            if mode == 'off':       # Recording ends at once, also when the rest is still open or fails.
                item.update(mode='off', paused=True, pending='')
            if send:
                return dict(error=f'Could not send. The folder stays {"off" if item["mode"] == "off" else "on Chat"}.')
            return dict(ask=dict(waiting=item['waiting']))
        item.update(mode=mode, paused=mode == 'off', pending='', waiting=0 if leaving else item['waiting'])
        return dict(message=f'{item["alias"]}: {mode.capitalize()}')

    def do_interval(self, data):
        item = self.find(data['key'])
        item['minutes'] = data['minutes']
        return dict(message='Interval changed')

    def do_send_now(self, data):
        item = self.find(data['key'])
        self.issues.pop(data['key'], None)
        item.update(issue='', waiting=0)
        return dict(message='Sent')

    def do_clear_text(self, data):
        item = self.find(data['key'])
        require(data['count'] == item['old_text'], 'The number of old chat texts changed. Check it again.')
        item['old_text'] = 0
        return dict(message='Old chat text deleted')

    def do_apps(self, data):
        item = self.find(data['key'])
        require(not item['waiting'], 'Some chats still wait. Use Send now first.')
        item['clients'] = data['clients']
        return dict(message='Recording apps changed')

    def do_update(self, _):
        return dict(message='Helper updated')

    def do_forget(self, data):
        self.rows.remove(self.find(data['key']))
        return dict(message='Removed from the list')

    def do_retry_chat(self, data):
        item = self.find(data['key'])
        item['aside'] = [chat for chat in item['aside'] if chat['chat'] != data['chat']]
        return dict(message='Queued again')

    def do_keep_chat(self, data):
        self.do_retry_chat(data)
        return dict(message='Kept here')

    def do_remove(self, data):
        item = self.find(data['key'])
        self.rows.remove(item)
        return dict(message=f'{item["alias"]} removed')

    def do_uninstall(self, _):
        self.rows.clear()
        return dict(message='Project Monitor was uninstalled.', uninstalled=True)


def serve(demo, source, target):
    """Speak the protocol over two file descriptors until the window closes its end."""
    def send(message):
        data = json.dumps(message).encode() + b'\n'
        while data:
            data = data[os.write(target, data):]
    send(demo.hello())
    rest = b''
    while chunk := os.read(source, 65536):
        *lines, rest = (rest + chunk).split(b'\n')
        for line in lines:
            send(demo.answer(json.loads(line)))


def main():
    window = Path(__file__).resolve().with_name('window.py')
    child = subprocess.Popen([sys.executable, '-I', '-B', '-S', str(window)],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    demo = Demo()
    threading.Thread(target=serve, args=(demo, child.stdout.fileno(), child.stdin.fileno()), daemon=True).start()
    return child.wait()


if __name__ == '__main__':
    sys.exit(main())
