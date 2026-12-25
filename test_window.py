"""Tests of the window against the service with fictional data. No window is shown on the screen.

Every test that opens a window needs the helper design/picture/hidden.py (macOS) or a runner of GitHub, where nobody
looks at the screen. Without them those tests are skipped.

    python3 -I -B test_window.py
"""
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import traceback
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
PICTURE = HERE.parents[1] / 'design/picture'
sys.dont_write_bytecode = True
sys.path[:0] = [str(HERE), str(PICTURE)]

import _tkinter  # noqa: E402
import window  # noqa: E402
import window_demo  # noqa: E402
import window_style as style  # noqa: E402

# The helper comes before the first window: it makes every window transparent and lets real clicks through.
hidden = settle = None
if sys.platform == 'darwin':
    try:
        import hidden
        settle = hidden.settle
    except (ImportError, OSError):
        pass
if not hidden and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted':
    def settle(root, seconds=.15):
        end = time.time() + seconds
        while time.time() < end:
            root.update()
            time.sleep(.002)
NEEDS_WINDOW = unittest.skipUnless(settle, 'no window without design/picture/hidden.py')

# Written from SPEC.md 7 and from Session.handle of the service, apart from the table of the demo on purpose.
CONTRACT = {
    'list': [], 'live': [], 'status': [], 'cancel': [], 'ready': [], 'picked': ['path'], 'open': ['what', 'key'],
    'mode': ['key', 'mode', 'confirmed'], 'interval': ['key', 'minutes', 'confirmed'], 'send_now': ['key', 'confirmed'],
    'clear_text': ['key', 'count', 'confirmed'], 'apps': ['key', 'clients', 'confirmed'],
    'add': ['key', 'clients', 'alias', 'confirmed'], 'setup': ['key', 'clients', 'alias', 'confirmed', 'match'],
    'connect': ['key', 'confirmed', 'match'], 'update': ['key', 'confirmed'], 'forget': ['key', 'confirmed'],
    'retry_chat': ['key', 'chat', 'confirmed'], 'keep_chat': ['key', 'chat', 'confirmed'],
    'preview_removal': ['key', 'review', 'whole'], 'remove': ['key', 'confirmed', 'review', 'purge', 'phrase'],
    'uninstall': ['confirmed', 'review', 'purge', 'phrase', 'clear', 'approval'],
    'computer_name': ['name', 'confirmed'], 'halt': ['key', 'confirmed'],
}


class Link:
    """The pipe without a pipe. Answers to the actions in `hold` wait until release()."""

    def __init__(self, demo):
        self.demo, self.inbox, self.hold, self.held = demo, queue.Queue(), set(), []
        self.inbox.put(demo.hello())

    def send(self, message):
        message = json.loads(json.dumps(message))
        answer = json.loads(json.dumps(self.demo.answer(message)))
        if message['action'] in self.hold:
            self.held.append(answer)
        else:
            self.inbox.put(answer)

    def release(self):
        self.hold = set()
        for answer in self.held:
            self.inbox.put(answer)
        self.held = []


ROOT = None


def setUpModule():
    global ROOT
    if not settle:
        return
    ROOT = tk.Tk()
    ROOT.withdraw()


def tearDownModule():
    if settle:
        ROOT.destroy()
    if hidden:
        print(f'\n  the hidden window was the front window {hidden.front()} times', file=sys.stderr)


@NEEDS_WINDOW
class Case(unittest.TestCase):
    faulty = False      # True where a test makes faults on purpose and looks at them itself

    def setUp(self):
        self.folder = tempfile.mkdtemp(prefix='pm-window-test-')
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.app, self.errors = None, []
        ROOT.report_callback_exception = self.report
        self.addCleanup(delattr, ROOT, 'report_callback_exception')
        self.addCleanup(lambda: self.faulty or self.assertEqual(self.errors, []))
        self.addCleanup(self.stop)

    def report(self, kind, value, trace):
        """Tk only prints an error of a button or a timer and goes on. Here it fails the test."""
        self.errors.append(kind)
        if not self.faulty:
            traceback.print_exception(kind, value, trace)

    def stop(self):
        if self.app:
            self.app.stop()
            self.app.link.demo.requests.clear()
            if self.app.dialog:
                self.app.dialog.close()
            for child in ROOT.winfo_children():
                child.destroy()
            self.app = None

    def start(self, size='1040x760', chosen='/Users/demo/Research/new-study', **options):
        self.stop()     # the timers of an app from before would go on without its widgets
        self.demo = window_demo.Demo(folder=self.folder, **{'delay': .05, 'pair_seconds': 30, **options})
        self.link = Link(self.demo)
        ROOT.withdraw()
        self.app = window.App(ROOT, self.link, choose=lambda: chosen)
        self.menu = []
        self.app.popup = lambda anchor, entries: self.menu.__setitem__(slice(None), [e for e in entries if e])
        ROOT.geometry(size)
        ROOT.minsize(760, 560)
        ROOT.deiconify()
        self.wait(lambda: self.app.page)
        settle(ROOT, .3)
        return self.app

    def wait(self, condition, seconds=6):
        end = time.time() + seconds
        while not condition():
            settle(ROOT, .02)
            self.assertLess(time.time(), end, 'the window did not get there')

    def idle(self):
        self.wait(lambda: not self.app.task and not self.app.listing)
        settle(ROOT, .1)

    def sent(self, action):
        return [r for r in self.demo.requests if r['action'] == action]

    def check_contract(self):
        for request in self.demo.requests:
            action = request['action']
            expected = set(CONTRACT[action])
            if action == 'mode':
                expected |= {'waiting'} & set(request)
            if action == 'remove' and request['purge']:
                expected.add('approval')
            self.assertEqual(set(request) - {'action'}, expected, action)

    def folders(self, **options):
        app = self.start(**options)
        app.show_page('folders', True)
        self.idle()
        return app

    def card(self, key):
        return self.app.folder_cards[key]

    def pick(self, key, entry):
        self.card(key).more.invoke()
        dict(self.menu)[entry]()
        settle(ROOT, .1)
        return self.app.dialog

    def press(self, label):
        self.app.dialog.buttons[label].invoke()
        settle(ROOT, .05)

    def texts(self, widget):
        """Every text that a widget shows: labels, canvas items and buttons."""
        found = []
        if isinstance(widget, tk.Label):
            found.append(str(widget['text']))
        if isinstance(widget, tk.Canvas):
            found += [widget.itemcget(i, 'text') for i in widget.find_all() if widget.type(i) == 'text']
        for child in widget.winfo_children():
            found += self.texts(child)
        return found

    def shown(self, widget=None):
        return ' | '.join(self.texts(widget or (self.app.dialog.top if self.app.dialog else ROOT)))


class Bar(Case):
    def test_first_page(self):
        self.assertEqual(self.start().page, 'live')
        self.stop()
        self.assertEqual(self.start(rows=[window_demo.row('k', 'a', 'off')]).page, 'folders')

    def test_summary_acts_at_once_and_chat_asks_first(self):
        app = self.folders()
        self.card('k1').segments['summary'].invoke()
        self.assertIsNone(app.dialog)
        self.idle()
        self.assertEqual(self.sent('mode')[-1]['mode'], 'summary')
        self.assertTrue(self.card('k1').segments['summary'].selected)
        self.card('k1').segments['chat'].invoke()
        self.assertIn('Lab members can read new chats on the website and in ChatGPT.', self.shown())
        self.assertEqual(len(self.sent('mode')), 1)
        self.press('Cancel')
        self.assertEqual(len(self.sent('mode')), 1)
        self.card('k1').segments['chat'].invoke()
        self.press('Turn on Chat')
        self.idle()
        self.assertEqual(self.sent('mode')[-1]['mode'], 'chat')
        self.check_contract()

    def test_waiting_chats_send_delete_or_cancel(self):
        """Off ends the recording at once, so the bar says Off also after Cancel."""
        rows = [window_demo.row('k1', 'study', 'chat', waiting=3)]
        for label, value in (('Send first', 'send'), ('Delete', 'delete'), ('Cancel', None)):
            app = self.folders(rows=json.loads(json.dumps(rows)))
            self.card('k1').segments['off'].invoke()
            self.wait(lambda: app.dialog)
            self.assertIn('3 messages not sent yet', self.shown())
            self.press(label)
            self.idle()
            self.assertEqual(self.sent('mode')[-1].get('waiting'), value)
            self.assertEqual(app.row('k1')['mode'], 'off')
            self.assertTrue(self.card('k1').segments['off'].selected)
            self.assertEqual(self.card('k1').status()[0], '' if value else '3 messages waiting')
            self.check_contract()
            self.stop()

    def ask_about_waiting(self, mode, answer):
        self.card('k1').segments[mode].invoke()
        self.wait(lambda: self.app.dialog)
        self.press(answer)
        self.idle()

    def test_off_again_after_cancel_asks_again(self):
        app = self.folders(rows=[window_demo.row('k1', 'study', 'chat', waiting=3)])
        self.ask_about_waiting('off', 'Cancel')
        self.ask_about_waiting('off', 'Delete')
        self.assertEqual([r.get('waiting') for r in self.sent('mode')], [None, None, 'delete'])
        self.assertEqual((app.row('k1')['mode'], app.row('k1')['waiting']), ('off', 0))

    def test_summary_changes_nothing_before_the_answer(self):
        app = self.folders(rows=[window_demo.row('k1', 'study', 'chat', waiting=3)])
        self.ask_about_waiting('summary', 'Cancel')
        self.assertEqual(app.row('k1')['mode'], 'chat')
        self.assertTrue(self.card('k1').segments['chat'].selected)

    def test_send_first_without_success(self):
        for mode, kept, said in (('off', 'off', 'stays off.'), ('summary', 'chat', 'stays on Chat.')):
            app = self.folders(rows=[window_demo.row('k1', 'study', 'chat', waiting=3)])
            self.demo.fail['send'] = True
            self.ask_about_waiting(mode, 'Send first')
            self.assertEqual(app.note['text'], 'Could not send. The folder ' + said)
            self.assertEqual((app.row('k1')['mode'], app.row('k1')['waiting']), (kept, 3))
            self.stop()

    def test_bar_keeps_the_new_mode_when_the_next_list_fails(self):
        app = self.folders()
        self.demo.fail['list'] = 'The folders cannot be read. Try again.'
        self.card('k1').segments['summary'].invoke()
        self.idle()
        self.assertEqual(app.note['text'], self.demo.fail['list'])
        self.assertEqual(app.row('k1')['mode'], 'summary')
        self.assertTrue(self.card('k1').segments['summary'].selected)

    def test_older_list_does_not_replace_a_newer_one(self):
        app = self.folders()
        drawn, draw = [], app.draw_folders
        app.draw_folders = lambda: (drawn.append([r['alias'] for r in app.rows]), draw())
        self.link.hold = {'list'}
        app.refresh()
        self.demo.rows[0]['alias'] = 'renamed'
        after = []
        app.refresh(lambda error: after.append(app.row('k1')['alias']))    # asked for while the first is out
        self.link.release()
        self.idle()
        self.assertEqual([names[0] for names in drawn], ['renamed'])
        self.assertEqual(after, ['renamed'])

    def test_unreadable_folder_says_why(self):
        issue = 'Folder cannot be read'
        for modes in ([], ['off']):     # as the service says it for an unreadable folder and for an old helper
            app = self.folders(rows=[window_demo.row('k1', 'a', '', issue=issue, connected=False, modes=modes)])
            self.card('k1').segments['summary'].invoke()
            self.assertEqual(app.note['text'], issue)
            self.assertFalse(self.sent('mode'))
            self.stop()

    def test_choice_that_is_not_allowed_sends_nothing(self):
        app = self.folders()
        self.card('k4').segments['chat'].invoke()
        self.assertFalse(self.sent('mode'))
        self.assertIsNone(app.dialog)
        self.assertIn('Connect this folder first', app.note['text'])

    def test_current_choice_sends_nothing_but_a_cut_off_one_can_be_chosen_again(self):
        self.folders(rows=[window_demo.row('k1', 'a', 'off', pending='recording')])
        self.card('k1').segments['off'].invoke()
        self.idle()
        self.assertEqual(len(self.sent('mode')), 1)
        self.card('k1').segments['off'].invoke()
        self.idle()
        self.assertEqual(len(self.sent('mode')), 2)     # Off again is always asked: it finishes a cut-off Off

    def test_status_line_priority(self):
        row = window_demo.row
        chat = [dict(chat=1, client='claude', asked=None, reason='x', text='')]
        rows = [row('a', 'a', 'chat', issue='Broken.', site='paused', pending='website', aside=chat),
                row('b', 'b', 'chat', site='paused', pending='website', aside=chat),
                row('c', 'c', 'chat', site='lowered', pending='website'),
                row('d', 'd', 'chat', pending='website', aside=chat),
                row('e', 'e', 'summary', pending='recording', aside=chat),
                row('f', 'f', 'chat', aside=chat * 2, connected=False),
                row('g', 'g', 'summary', connected=False, observed=[]),
                row('h', 'h', 'summary', observed=['claude']),
                row('h2', 'h2', 'summary', clients='claude,codex,antigravity', observed=[]),
                row('h3', 'h3', 'summary', clients='codex,antigravity', observed=['codex']),
                row('i', 'i', 'off', connected=False, observed=[]),
                row('j', 'j', 'summary', site='unknown'),
                row('k', 'k', 'chat', waiting=2)]
        self.folders(rows=rows)
        expected = ['Broken.', 'Paused on the website', 'Chats stopped on the website', 'Waiting for the website',
                    'Still recording. Choose Off.', '2 messages set aside', 'Not connected',
                    'Approve the hooks in Codex: /hooks', 'Approve the hooks in Claude Code and Codex: /hooks',
                    'Open and trust the folder in Antigravity', '', 'Not known to the website yet', '2 messages waiting']
        self.assertEqual([self.card(r['key']).status()[0] for r in rows], expected)
        self.assertTrue(self.card('c').segments['chat'].selected)

    def test_interval(self):
        app = self.folders(rows=[window_demo.row('k1', 'a', 'summary', minutes=45)])
        self.card('k1').interval.invoke()
        labels = [label.strip() for label, _ in self.menu]
        self.assertEqual(labels, ['Every 5 minutes', 'Every 15 minutes', 'Every 30 minutes', '✓ Every 45 minutes',
                                  'Every 1 hour', 'Every 3 hours', 'Every 6 hours', 'Every 12 hours', 'Every 1 day'])
        dict(self.menu)['    Every 3 hours']()
        self.idle()
        self.assertEqual(self.sent('interval')[-1]['minutes'], 180)
        self.assertEqual(app.row('k1')['minutes'], 180)
        self.check_contract()

    def test_error_of_the_service_is_shown(self):
        app = self.folders()
        self.demo.fail['mode'] = 'The chats could not be sent now. The folder stays on Chat.'
        self.card('k1').segments['off'].invoke()
        self.idle()
        self.assertEqual(app.note['text'], self.demo.fail['mode'])
        self.assertTrue(self.card('k1').segments['chat'].selected)


class Menus(Case):
    def test_only_entries_that_apply(self):
        self.folders()
        names = {}
        for key in ('k1', 'k3', 'k4'):
            self.card(key).more.invoke()
            names[key] = [label for label, _ in self.menu]
        self.assertEqual(names['k1'], ['Show folder', 'Open on the website', 'Send now', 'Recording apps…',
                                       'Update helper…', 'Remove project…'])
        self.assertIn('Review messages…', names['k3'])
        self.assertEqual(names['k4'], ['Show folder', 'Connect…', 'Recording apps…', 'Update helper…',
                                       'Remove project…'])

    def test_every_entry_and_open(self):
        app = self.folders()
        self.pick('k1', 'Show folder')
        self.pick('k1', 'Open on the website')
        app.open('website')
        app.open('setup')
        self.pick('k1', 'Send now')
        self.idle()
        self.pick('k1', 'Recording apps…')
        self.assertEqual({name: box.checked for name, box in app.dialog.apps.items()},
                         {'claude': True, 'codex': True, 'antigravity': True})
        for box in app.dialog.apps.values():
            box.toggle()
        self.press('Save')
        self.assertFalse(self.sent('apps'))
        # Every choice arrives in the same order, whatever was ticked first.
        for name in ('antigravity', 'codex', 'claude'):
            app.dialog.apps[name].toggle()
        self.press('Save')
        self.idle()
        self.assertEqual(self.sent('apps')[-1]['clients'], 'claude,codex,antigravity')
        self.pick('k1', 'Recording apps…')
        app.dialog.apps['claude'].toggle()
        app.dialog.apps['codex'].toggle()
        self.press('Save')
        self.idle()
        self.assertEqual(self.sent('apps')[-1]['clients'], 'antigravity')
        self.pick('k1', 'Update helper…')
        self.press('Update')
        self.idle()
        self.pick('k4', 'Connect…')
        app.dialog.match.toggle()
        self.demo.paired = True
        self.press('Connect')
        self.idle()
        self.assertTrue(self.sent('connect')[-1]['match'])
        self.demo.rows[0].update(registered=False, clients='')
        app.refresh()
        self.idle()
        self.pick('k1', 'Remove from list…')
        self.press('Remove')
        self.idle()
        self.assertEqual(self.sent('forget')[-1]['key'], 'k1')
        self.assertEqual(self.demo.opened, [('folder', 'k1'), ('website', 'k1'), ('website', ''), ('setup', '')])
        self.check_contract()

    def test_old_chat_text(self):
        app = self.folders()
        self.card('k2').clear.invoke()
        self.assertIn('For good, on this computer only.', self.shown())
        settle(ROOT, .3)
        self.assertEqual(app.dialog.top.focus_lastfor(), app.dialog.buttons['Cancel'])
        self.press('Delete')
        self.idle()
        self.assertEqual(self.sent('clear_text')[-1]['count'], 12)
        self.assertNotIn(self.card('k2').clear, self.card('k2').placed)
        self.check_contract()

    def test_a_dialog_opens_with_the_keyboard_where_it_belongs(self):
        """macOS shows a dialog while it is made, Windows and Linux afterwards. There Return did nothing and a name could
        not be typed without a click. Both orders are tried on every system."""
        app = self.folders()
        show = tk.Toplevel.deiconify
        for order in (show, lambda top: top.after(1, show, top)):
            with patch.object(tk.Toplevel, 'deiconify', order):
                for opened, control in ((self.card('k2').clear.invoke, lambda dialog: dialog.buttons['Cancel']),
                                        (lambda: self.pick('k1', 'Recording apps…'), lambda dialog: dialog.buttons['Save']),
                                        (app.add.invoke, lambda dialog: dialog.alias.entry)):
                    opened()
                    self.wait(lambda: app.dialog)
                    settle(ROOT, .3)
                    self.assertEqual(app.dialog.top.focus_lastfor(), control(app.dialog))
                    app.dialog.close()

    def test_chats_set_aside(self):
        app = self.folders()
        self.card('k3').aside.invoke()
        self.assertIn('Too long for the website', self.shown())
        app.dialog.chats[4][0].invoke()
        self.wait(lambda: app.dialog and len(app.dialog.chats) == 1)
        app.dialog.chats[7][1].invoke()
        self.assertIn('It will never be sent.', self.shown())
        self.assertFalse(self.sent('keep_chat'))
        self.press('Keep here')
        self.idle()
        self.assertEqual((self.sent('retry_chat')[0]['chat'], self.sent('keep_chat')[0]['chat']), (4, 7))
        self.assertIsNone(app.dialog)
        self.check_contract()


class Adding(Case):
    def open_add(self):
        app = self.folders()
        app.add.invoke()
        self.wait(lambda: app.dialog)
        return app

    def test_add_stays_on_this_computer(self):
        app = self.open_add()
        self.assertEqual(app.dialog.alias.get(), 'new-study')
        app.dialog.alias.value.set('bad name')
        self.press('Add')
        self.assertIn('Use letters, numbers, - or _.', app.dialog.status['text'])
        app.dialog.alias.value.set('study')
        for box in app.dialog.apps.values():
            box.toggle()
        self.press('Add')
        self.assertIn('Choose at least one app.', app.dialog.status['text'])
        app.dialog.apps['claude'].toggle()
        self.press('Add')
        self.idle()
        self.assertEqual(self.sent('add')[-1]['clients'], 'claude')
        self.assertFalse(self.sent('setup'))
        self.assertIn('study', [r['alias'] for r in app.rows])
        self.check_contract()

    def test_folder_dialog_cancelled_sends_nothing(self):
        app = self.folders(chosen='')
        app.add.invoke()
        self.assertFalse(self.sent('picked'))

    def test_add_and_connect_pairs(self):
        app = self.open_add()
        app.dialog.match.toggle()
        self.press('Add and connect')
        self.wait(lambda: app.dialog and app.dialog.kind == 'pairing')
        self.assertEqual(app.dialog.code.get(), 'PM-DEMO-7K4Q-92XD')
        self.assertIn('within 15 minutes', self.shown())
        self.press('Copy code')
        self.assertEqual(ROOT.clipboard_get(), 'PM-DEMO-7K4Q-92XD')
        ROOT.clipboard_clear()
        self.press('Open website ↗')
        self.wait(lambda: ('setup', '') in self.demo.opened)
        self.demo.delay, self.demo.approved = 1.5, True
        self.wait(lambda: app.dialog.state['text'] == 'Approved. Connecting…')
        self.idle()
        self.assertIsNone(app.dialog)
        self.assertIn('connected', app.note['text'])
        self.assertTrue(self.sent('setup')[-1]['match'])
        self.check_contract()

    def test_cancel_pairing(self):
        app = self.open_add()
        self.press('Add and connect')
        self.wait(lambda: app.dialog and app.dialog.kind == 'pairing')
        self.press('Cancel')
        self.idle()
        self.assertEqual(len(self.sent('cancel')), 1)
        self.assertIsNone(app.dialog)
        self.assertIn('Connection cancelled', app.note['text'])
        self.check_contract()


class Dialogs(Case):
    def test_a_dialog_opens_over_a_window_at_negative_positions(self):
        app = self.folders()
        places, geometry = [], tk.Toplevel.geometry

        def record(top, place=None):
            if place:
                places.append(place)
            return geometry(top, place)
        with patch.object(ROOT, 'winfo_rootx', lambda: -1900), patch.object(ROOT, 'winfo_rooty', lambda: -1000), \
                patch.object(tk.Toplevel, 'geometry', record):
            window.dialogs.help(app)
        left = -1900 + (ROOT.winfo_width() - app.ui.px(window.dialogs.WIDTH)) // 2
        self.assertEqual(places, [f'+{left}+{-1000 + app.ui.px(80)}'])

    def test_a_dialog_holds_the_clicks_until_it_closes(self):
        app = self.folders()
        window.dialogs.help(app)
        self.wait(lambda: ROOT.grab_current() is app.dialog.top, 3)
        app.dialog.close()
        self.assertIsNone(ROOT.grab_current())


class Removing(Case):
    def test_remove_keeps_history_after_the_typed_word(self):
        app = self.folders()
        dialog = self.pick('k1', 'Remove project…')
        self.idle()
        self.assertFalse(dialog.submit.enabled)
        dialog.confirm.value.set('remove')
        self.assertFalse(dialog.submit.enabled)
        dialog.confirm.value.set('REMOVE')
        self.assertTrue(dialog.submit.enabled)
        self.assertFalse(self.sent('preview_removal'))
        dialog.submit.invoke()
        self.idle()
        self.assertFalse(self.sent('remove')[-1]['purge'])
        self.assertNotIn('k1', app.folder_cards)
        self.check_contract()

    def test_delete_needs_counts_tick_and_word(self):
        self.folders()
        dialog = self.pick('k1', 'Remove project…')
        self.idle()
        dialog.purge.toggle()
        self.wait(lambda: dialog.warning.enabled)
        self.assertIn('63 without a verified backup', self.shown())
        dialog.confirm.value.set('REMOVE')
        self.assertFalse(dialog.submit.enabled)
        dialog.warning.toggle()
        self.assertTrue(dialog.submit.enabled)
        dialog.submit.invoke()
        self.idle()
        self.assertTrue(self.sent('remove')[-1]['purge'])
        self.check_contract()

    def test_incomplete_preview_approves_nothing(self):
        app = self.folders()
        whole = self.demo.do_preview_removal
        self.demo.do_preview_removal = lambda data: dict(whole(data), history={})
        app.uninstall.invoke()
        dialog = app.dialog
        self.wait(lambda: 'Incomplete preview' in self.shown())
        dialog.confirm.value.set('UNINSTALL')
        dialog.warning.set(checked=True)
        dialog.confirm.value.set('UNINSTALL')
        self.assertFalse(dialog.submit.enabled)
        self.demo.do_preview_removal = whole
        dialog.retry.invoke()
        self.wait(lambda: dialog.warning.enabled)
        self.assertEqual(dialog.confirm.get(), '')

    def test_counts_of_an_older_list_remove_nothing(self):
        app = self.folders()
        dialog = self.pick('k1', 'Remove project…')
        self.idle()
        app.refresh()               # the service takes only the newest review
        self.idle()
        dialog.confirm.value.set('REMOVE')
        self.assertFalse(dialog.submit.enabled)

    def test_a_press_after_a_newer_list_asks_again(self):
        app = self.folders()
        dialog = self.pick('k1', 'Remove project…')
        self.idle()
        dialog.confirm.value.set('REMOVE')
        app.refresh()               # as after an action that ended behind the dialog
        self.idle()
        dialog.submit.invoke()
        self.idle()
        self.assertFalse(self.sent('remove'))
        self.assertIs(app.dialog, dialog)
        self.assertEqual((dialog.confirm.get(), dialog.submit.enabled), ('', False))
        dialog.confirm.value.set('REMOVE')
        dialog.submit.invoke()
        self.idle()
        self.assertEqual(len(self.sent('remove')), 1)
        self.assertNotIn('k1', app.folder_cards)

    def test_a_late_preview_is_dropped(self):
        app = self.folders()
        dialog = self.pick('k1', 'Remove project…')
        self.idle()
        self.link.hold = {'preview_removal'}
        for number in (1, 2):
            dialog.purge.toggle()
            self.wait(lambda: len(self.link.held) == number)
            if number == 1:
                dialog.purge.toggle()
                self.idle()
        newest = self.link.held[-1]['data']['approval']
        self.link.held.reverse()                # the older answer arrives last
        self.link.release()
        self.wait(lambda: dialog.warning.enabled)
        settle(ROOT, .1)
        dialog.warning.toggle()
        dialog.confirm.value.set('REMOVE')
        dialog.submit.invoke()
        self.idle()
        self.assertEqual(self.sent('remove')[-1]['approval'], newest)

    def test_uninstall(self):
        app = self.folders()
        app.uninstall.invoke()
        dialog = app.dialog
        self.wait(lambda: dialog.warning.enabled)
        for fact in ('Your files and the website stay.', '303 without a verified backup', 'research-notes.md'):
            self.assertIn(fact, self.shown())
        dialog.warning.toggle()
        dialog.confirm.value.set('UNINSTALL')
        dialog.submit.invoke()
        self.wait(lambda: app.ended)
        self.assertIn('was uninstalled', self.shown(ROOT))
        self.check_contract()


class Exchange(Case):
    def test_the_name_of_this_computer_is_asked_once(self):
        self.folders()
        self.assertFalse(self.app.name_line.winfo_manager(), 'already answered')
        self.demo.named = {'name': 'Mac of a researcher', 'asked': False}
        self.app.refresh()
        self.wait(self.app.name_line.winfo_manager)
        self.app.name_button.invoke()
        dialog = self.app.dialog
        self.assertEqual(dialog.name.get(), 'Mac of a researcher')
        dialog.name.entry.delete(0, 'end')
        dialog.name.entry.insert(0, 'Desk Mac')
        self.press('Save')
        self.wait(lambda: not self.app.name_line.winfo_manager())
        self.assertEqual(self.sent('computer_name')[-1]['name'], 'Desk Mac')
        self.check_contract()

    def test_no_line_without_a_connected_folder(self):
        self.folders(rows=[])
        self.demo.named = {'name': 'X', 'asked': False}
        self.app.refresh()
        self.idle()
        self.assertFalse(self.app.name_line.winfo_manager())

    def test_each_app_has_its_own_name_and_colour(self):
        self.start()
        self.wait(lambda: self.app.live_cards)
        card = self.app.live_cards['k1']
        now = time.time()
        card.delete('draw')
        card.lanes = []
        card.timeline(0, 20, 900, [dict(app=app, computer=computer, busy=False, at=now, other=other,
                                        spans=[[now - 60, now]])
                                   for app in ('claude', 'codex', 'antigravity')
                                   for computer, other in (('Desk Mac', False), ('Lab PC', True))])
        # Filled for every computer, in the colour of the app.
        self.assertEqual([(card.itemcget(piece, 'fill'), card.itemcget(piece, 'outline')) for piece, _ in card.lanes],
                         [(colour, '') for colour in (style.CLAUDE, style.CODEX, '#4a3aa7')] * 2)
        said = [card.itemcget(item, 'text') for item in card.find_all() if card.type(item) == 'text']
        for name in ('Claude Code', 'Codex', 'Antigravity'):
            self.assertEqual(said.count(name), 1)


class Monitor(Case):
    """One row for each computer, a track in it for each app, whatever the number of chats."""

    def chat(self, app, *hours, computer='This Mac', last=60, busy=False, doing='', other=False):
        return dict(app=app, computer=computer, busy=busy, doing=doing, at=self.now - last, other=other,
                    spans=[[self.now + a*3600, self.now + b*3600] for a, b in hours])

    def drawn(self, chats, size='1040x760'):
        app = self.start(size=size)
        self.wait(lambda: app.live_cards)
        app.schedule('live', 60000, app.again_live)
        card = app.live_cards['k1']
        self.now = time.time()
        card.show(dict(card.data, chats=chats(), goal=None, figure=None, latest=None), card.day_end)
        settle(ROOT, .1)
        return card

    def said(self, card):
        """The texts of the timeline from top to bottom, without the header and the hours."""
        items = [i for i in card.find_withtag('draw') if card.type(i) == 'text' and card.coords(i)[1] > card.ui.px(58)]
        items.sort(key=lambda i: (card.coords(i)[1], card.coords(i)[0]))
        return [t for t in (card.itemcget(i, 'text') for i in items) if not re.fullmatch(r'\d\d:\d\d', t)]

    def dots(self, card):
        return [card.itemcget(i, 'fill') == style.WORKING for i in card.find_withtag('draw') if card.type(i) == 'oval']

    def tracks(self, card):
        """The height of every track, from top to bottom, and the pieces on each."""
        lines = sorted(card.coords(i)[1] for i in card.find_withtag('lane'))
        on = [[] for _ in lines]
        for piece, text in card.lanes:
            _, y1, _, y2 = card.coords(piece)
            on[min(range(len(lines)), key=lambda n: abs(lines[n] - (y1 + y2) / 2))].append(
                (card.itemcget(piece, 'fill'), text))
        return lines, on

    def test_the_chats_of_one_computer_are_one_row_with_a_track_for_each_app(self):
        self.now = time.time()
        card = self.drawn(lambda: [
            self.chat('codex', (-3, -2.8), last=1500), self.chat('codex', (-2, -1.8), last=8000),
            self.chat('codex', (-1.5, -1.0), last=9000),
            # Overlaps the third one, and one that follows it after a minute.
            self.chat('codex', (-1.2, -.8), (-.8 + 1/60, -.6), last=9500),
            self.chat('claude', (-3.5, -3.2), last=9000), self.chat('claude', (-.5, -.4), last=9000)])
        said = self.said(card)
        self.assertEqual(said, ['Claude Code', 'Codex', '6 chats', 'This Mac', '25 min ago'])
        lines, on = self.tracks(card)
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[1] - lines[0], card.ui.px(10))
        self.assertEqual([[colour for colour, _ in track] for track in on], [[style.CLAUDE] * 2, [style.CODEX] * 3])
        # The box at a piece counts the chats of this piece, not those of the day.
        self.assertEqual(on[1][2][1], f'Codex · 2 chats · {window.clock(self.now - 5400)} – '
                                      f'{window.clock(self.now - 2160)}')
        self.assertTrue(on[1][0][1].startswith('Codex · 1 chat · '))
        self.assertTrue(on[0][0][1].startswith('Claude Code · 1 chat · '))
        self.assertEqual(self.dots(card), [False])

    def test_two_minutes_between_two_pieces_keep_them_apart(self):
        self.assertEqual(window.pieces([dict(spans=[[1000, 1100]]), dict(spans=[[1219, 1300]])]), [(1000, 1300, 2)])
        self.assertEqual(window.pieces([dict(spans=[[1220, 1300]]), dict(spans=[[1000, 1100]])]),
                         [(1000, 1100, 1), (1220, 1300, 1)])
        # A chat with two spans in one piece is one chat.
        self.assertEqual(window.pieces([dict(spans=[[1000, 1100], [1150, 1200]])]), [(1000, 1200, 1)])

    def test_three_computers_are_three_rows_whose_tracks_line_up(self):
        self.now = time.time()
        card = self.drawn(lambda: [
            self.chat('codex', (-1, -.9), computer='Linux lab', last=3000, other=True),
            self.chat('codex', (-2, -1.9), computer='This Mac', last=10, other=True),
            self.chat('antigravity', (-3, -2.9), last=7000),
            self.chat('claude', (-1, -.9), computer='Linux lab', last=9000, other=True)])
        # This computer first, though it is the oldest. Another one with its name is its own row, the latest.
        self.assertEqual([t for t in self.said(card) if t in ('This Mac', 'Linux lab')],
                         ['This Mac', 'This Mac', 'Linux lab'])
        lines, on = self.tracks(card)
        self.assertEqual(len(lines), 9)
        rows = [on[0:3], on[3:6], on[6:9]]
        self.assertEqual([[[colour for colour, _ in track] for track in row] for row in rows],
                         [[[], [], ['#4a3aa7']], [[], [style.CODEX], []], [[style.CLAUDE], [style.CODEX], []]])
        for number in (1, 2):
            self.assertEqual(lines[number * 3 + 1] - lines[number * 3], lines[1] - lines[0])
        self.assertEqual(len({(card.coords(i)[0], card.coords(i)[2]) for i in card.find_withtag('lane')}), 1)
        self.assertEqual(len(self.dots(card)), 3)
        self.assertNotIn('computer', self.shown(card))

    def test_the_numbers_the_working_dot_and_what_is_being_done(self):
        self.now = time.time()
        card = self.drawn(lambda: [
            self.chat('claude', (-3, -2.9), last=7200, doing='finished its turn'),
            self.chat('claude', (-1, 0), last=90, busy=True, doing='read notes'),
            self.chat('codex', (-1, 0), last=20, busy=True, doing='ran tests'),
            self.chat('codex', (-1, 0), computer='Linux lab', last=20, busy=True, doing='working', other=True),
            self.chat('codex', (-2, -1.9), computer='Desk PC', last=3700, doing='changed a.py', other=True)])
        self.assertEqual(self.said(card)[2:], ['3 chats', 'This Mac', 'ran tests', '1 chat', 'Linux lab', 'working',
                                               '1 chat', 'Desk PC', '1 h ago'])
        self.assertEqual(self.dots(card), [True, True, False])

    def test_the_age_of_a_row_keeps_running(self):
        self.now = time.time()
        card = self.drawn(lambda: [self.chat('codex', (-3, -2.9), last=7200), self.chat('codex', (-1, -.9), last=30)])
        self.assertIn('30 s ago', self.said(card))
        card.tick(self.now + 270)
        self.assertIn('5 min ago', self.said(card))

    def test_another_computer_sends_at_most_twenty_chats(self):
        self.now = time.time()
        card = self.drawn(lambda: [self.chat('codex', (-1, -.9), computer=name, last=30, other=other)
                                   for name, other, number in (('This Mac', False, 21), ('Linux lab', True, 20),
                                                               ('Desk PC', True, 19)) for _ in range(number)])
        self.assertEqual([t for t in self.said(card) if 'chats' in t], ['21 chats', '19 chats', '20+ chats'])

    def test_the_usual_names_have_room_and_a_cut_one_tells_all_of_it(self):
        self.now = time.time()
        # The letters of Linux are wider: there the longest usual name is cut in the smallest window.
        for size in ('760x560', '1040x640')[sys.platform.startswith('linux'):]:
            names = ['This Windows PC', 'This Linux computer', 'Lab workstation 1']
            card = self.drawn(lambda: [self.chat('claude', (-1, 0), computer=name, last=30, other=bool(n))
                                       for n, name in enumerate([*names, 'Lab workstation number 2 with Windows and two screens'])],
                              size=size)
            said = self.said(card)
            for name in names:
                self.assertIn(name, said, size)
            cut = [text for item, text in card.lanes if card.type(item) == 'text']
            self.assertEqual(cut, ['Lab workstation number 2 with Windows and two screens'], size)

    def test_long_computer_names_and_long_work_are_cut(self):
        self.now = time.time()
        card = self.drawn(lambda: [self.chat('claude', (-1, 0), computer='A-computer-with-a-very-long-name-%d.local' % n,
                                             busy=True, doing='changed a_file_with_a_really_long_name.py', other=True)
                                   for n in (1, 2)], size='760x560')
        self.assertEqual(sum('…' in t for t in self.said(card)), 4)
        lane = card.coords(card.find_withtag('lane')[0])
        for item in card.find_withtag('draw'):
            if card.type(item) == 'text' and card.coords(item)[1] > card.ui.px(70):
                box = card.bbox(item)
                self.assertLessEqual(box[2], card.winfo_width())
                if not re.fullmatch(r'\d\d:\d\d', card.itemcget(item, 'text')):
                    self.assertTrue(box[2] <= lane[0] or box[0] >= lane[2], card.itemcget(item, 'text'))


class Live(Case):
    def test_same_data_redraws_nothing_and_one_change_one_card(self):
        app = self.start(size='1040x640')
        self.wait(lambda: len(app.live_cards) == 4)
        settle(ROOT, .2)
        app.live_list.scroll(300)
        settle(ROOT)
        top = app.live_list.canvas.canvasy(0)
        self.assertGreater(top, 200)
        draws = {k: c.draws for k, c in app.live_cards.items()}
        items = app.live_cards['k1'].find_all()
        asked = len(self.sent('live'))
        self.wait(lambda: len(self.sent('live')) >= asked + 2)
        self.assertEqual({k: c.draws for k, c in app.live_cards.items()}, draws)
        self.assertEqual(app.live_cards['k1'].find_all(), items)
        button = app.live_cards['k2'].buttons[0, 'send_now']
        self.demo.issues['k2'] = [dict(text='Not sent since 12:00.', do='send_now')]
        self.wait(lambda: app.live_cards['k2'].draws > draws['k2'])
        self.assertEqual({k: c.draws - draws[k] for k, c in app.live_cards.items()},
                         {'k1': 0, 'k2': 1, 'k3': 0, 'k5': 0})
        self.assertIs(app.live_cards['k2'].buttons[0, 'send_now'], button)
        self.assertEqual(app.live_list.canvas.canvasy(0), top)
        self.check_contract()

    def test_times_count_up_without_new_data(self):
        app = self.start()
        card = app.live_cards['k1']
        app.schedule('live', 60000, app.again_live)
        at = next(c['at'] for c in card.data['chats'] if c['computer'] == 'Windows PC')
        card.tick(at + 30)
        self.assertIn('30 s ago', self.shown(card))
        card.tick(at + 300)
        self.assertIn('5 min ago', self.shown(card))

    def test_content_and_hover(self):
        app = self.start()
        text = self.shown(app.live_cards['k1'])
        for part in ('Goal: Compare three grid sizes', '2/5 steps', '3 chats', 'changed control.py', '0 issues',
                     'grid_error.png', 'Linux lab · '):
            self.assertIn(part, text)
        third = self.shown(app.live_cards['k3'])
        # The legend names the apps with a chat of today: three in the first card, one in this one.
        self.assertEqual([text.count(name) for name in ('Claude Code', 'Codex', 'Antigravity')], [1, 1, 1])
        self.assertEqual([third.count(name) for name in ('Claude Code', 'Codex', 'Antigravity')], [1, 0, 0])
        self.assertNotIn('steps', third)
        self.assertRegex(third, r'This Mac · \d+ \w{3} \d\d:\d\d')
        self.assertIn('Off: old-tests', app.off_line['text'])
        card = app.live_cards['k1']
        card.tip(*card.lanes[0])
        self.assertRegex(card.itemcget(card.find_withtag('tip')[-1], 'text'), r'^Claude Code · [12] chats? · \d\d:\d\d – \d\d:\d\d$')

    def test_figure_is_read_once(self):
        app = self.start()
        self.assertEqual(len(app.pictures), 1)
        image = next(iter(app.pictures.values()))
        self.assertLessEqual(image.width(), window.FIGURE[0])
        self.assertLessEqual(image.height(), window.FIGURE[1])
        os.remove(Path(self.folder) / 'grid_error.png')
        app.live_cards['k1'].render()
        self.assertEqual(list(app.pictures.values()), [image])
        app.live_cards['k1'].figure_button.invoke()
        self.wait(lambda: ('figure', 'k1') in self.demo.opened)

    def test_small_pictures(self):
        """Lines that are thinner than the pixels left out must stay visible. Nothing that is not a picture is read."""
        root = self.start().root
        full = tk.PhotoImage(master=root, width=1200, height=800)      # transparent
        full.put('#000000', to=(0, 401, 1200, 403))
        small = style.averaged(root, full, 124, 84)
        self.assertTrue(100 < small.width() <= 124 and 60 < small.height() <= 84, (small.width(), small.height()))
        column = [sum(small.get(50, y)) for y in range(small.height())]
        self.assertEqual(column.count(3 * 255), small.height() - 1)
        folder = Path(self.folder)
        window_demo.plot(folder / 'wide.png', 900, 300)
        (folder / 'torn.png').write_bytes(b'\x89PNG\r\n\x1a\n' + bytes(5))
        (folder / 'text.png').write_text('no picture')
        (folder / 'data.csv').write_text('1,2')
        image = style.small_picture(root, folder / 'wide.png', 124, 84)
        self.assertTrue(100 < image.width() <= 124 and image.height() <= 84)
        for name in ('torn.png', 'text.png', 'data.csv', 'missing.png'):
            self.assertIsNone(style.small_picture(root, folder / name, 124, 84), name)
        with patch.object(style, 'PICTURE_BYTES', 10):
            self.assertIsNone(style.small_picture(root, folder / 'wide.png', 124, 84))

    def test_issue_buttons(self):
        app = self.start()
        app.live_cards['k2'].buttons[0, 'send_now'].invoke()
        self.idle()
        self.assertEqual(self.sent('send_now')[-1]['key'], 'k2')
        app.issue('k3', 'aside')
        self.wait(lambda: app.dialog)
        self.assertIn('2 messages set aside', self.shown())
        app.dialog.close()
        app.issue('k3', 'mode')
        self.assertEqual(app.page, 'folders')


class Fault(BaseException):
    """Passes `except Exception`, as a fault would that nothing expects."""


class Faults(Case):
    """An error while one answer is drawn must not stop the window."""
    faulty = True

    def once(self, owner, name, error=RuntimeError):
        real = getattr(owner, name)

        def broken(*args, **kwargs):
            setattr(owner, name, real)
            raise error('one fault')
        setattr(owner, name, broken)
        self.addCleanup(setattr, owner, name, real)

    def test_the_answers_behind_a_faulty_one_are_still_taken(self):
        app = self.folders()
        app.stop()                      # no timers: pump() is called by hand
        app.closed = False
        got = []

        def broken(data, error):
            raise RuntimeError('one fault')
        app.pending = {901: broken, 902: lambda data, error: got.append(data)}
        for number in (901, 902):
            self.link.inbox.put({'id': number, 'data': {'n': number}})
        app.pump()
        self.assertEqual((got, self.errors), ([{'n': 902}], [RuntimeError]))

    def test_live_monitor_goes_on(self):
        app = self.start()
        self.wait(lambda: app.live_cards)
        self.once(app, 'draw_live', Fault)
        self.wait(lambda: self.errors)
        draws = app.live_cards['k2'].draws
        self.demo.issues['k2'] = [dict(text='Not sent since 12:00.', do='send_now')]
        self.wait(lambda: app.live_cards['k2'].draws > draws)
        self.assertEqual(self.errors, [Fault])

    def test_list_goes_on(self):
        app = self.folders()
        self.once(app, 'draw_folders', Fault)
        app.refresh()
        self.wait(lambda: self.errors)
        self.demo.rows[0]['alias'] = 'renamed'
        app.refresh()
        self.wait(lambda: app.row('k1')['alias'] == 'renamed' and not app.listing)
        self.assertIn('renamed', self.shown(self.card('k1')))
        self.assertEqual(self.errors, [Fault])

    def test_status_goes_on(self):
        app = self.folders()
        app.add.invoke()
        self.wait(lambda: app.dialog)
        self.once(window.dialogs, 'pairing', Fault)
        self.press('Add and connect')
        self.wait(lambda: self.errors)
        self.wait(lambda: app.dialog and app.dialog.kind == 'pairing')
        self.assertEqual(self.errors, [Fault])

    def test_late_answer_to_cancel_of_a_pairing_that_was_approved(self):
        app = self.folders()
        app.add.invoke()
        self.wait(lambda: app.dialog)
        self.press('Add and connect')
        self.wait(lambda: app.dialog and app.dialog.kind == 'pairing')
        self.link.hold = {'cancel'}
        self.demo.fail['cancel'] = 'No pairing is open.'
        self.press('Cancel')
        self.demo.approved, self.demo.cancelled = True, False
        self.idle()
        self.assertIsNone(app.dialog)
        self.link.release()
        settle(ROOT, .2)
        self.assertEqual(self.errors, [])


class Waiting(Case):
    def test_live_monitor_asks_for_the_list_again(self):
        app = self.start()
        self.idle()
        self.assertEqual((app.page, window.LIST_MS), ('live', 20000))
        asked = len(self.sent('list'))
        for _ in range(4):          # every fourth round of 20 s
            app.periodic()
            self.idle()
        self.assertEqual(len(self.sent('list')), asked + 1)


    def test_slow_action_leaves_the_pages_usable(self):
        app = self.folders(delay=30)
        self.card('k1').segments['summary'].invoke()
        settle(ROOT, .2)
        self.assertTrue(self.card('k1').segments['summary'].pending)
        self.assertFalse(self.card('k1').more.enabled)
        self.assertTrue(self.card('k2').more.enabled)
        app.tab_buttons['live'].invoke()
        self.wait(lambda: len(app.live_cards) == 4)
        app.tab_buttons['folders'].invoke()
        self.assertEqual(app.page, 'folders')
        self.card('k3').segments['summary'].invoke()
        self.assertIn('Still working', app.note['text'])
        self.assertEqual(len(self.sent('mode')), 1)
        self.wait(lambda: len(self.sent('status')) >= 2)

    def asked(self):
        """What was asked for the bar, in order: `halt` ends a recording at once, `mode` does all of a choice."""
        return [(r['key'], r.get('mode', 'halt')) for r in self.demo.requests if r['action'] in ('mode', 'halt')]

    def test_off_does_not_wait_for_another_action(self):
        app = self.folders(delay=1)
        app.send_now('k1')
        settle(ROOT, .1)
        card, other = self.card('k1'), self.card('k2')
        self.assertEqual({mode: part.enabled for mode, part in card.segments.items()},
                         {'off': True, 'summary': False, 'chat': False})
        card.segments['off'].invoke()
        other.segments['off'].invoke()
        settle(ROOT, .1)
        # Recording is off while the first action still runs. The bars show it, and the work goes on.
        self.assertTrue(self.demo.busy())
        self.assertEqual([self.demo.find(key)['mode'] for key in ('k1', 'k2')], ['off', 'off'])
        for shown in (card, other):
            self.assertTrue(shown.segments['off'].pending)
            self.assertFalse(shown.segments['off'].enabled)
        self.assertIn('Setting pendulum-demo to Off…', self.texts(card))
        self.assertIn('Sending', app.note['text'])
        # The rest of each Off comes afterwards, one after the other.
        self.wait(lambda: len(self.sent('mode')) == 2 and not app.task)
        self.idle()
        self.assertEqual(self.asked(), [('k1', 'halt'), ('k2', 'halt'), ('k1', 'off'), ('k2', 'off')])
        self.assertEqual((app.later, app.row('k1')['mode'], app.row('k2')['mode']), ({}, 'off', 'off'))
        self.assertTrue(card.segments['off'].selected and card.segments['chat'].enabled)

    def test_off_when_the_other_action_has_just_ended(self):
        """The window asks every 0.4 s how the action stands, so it can end before Off arrives."""
        app = self.folders(delay=.05)
        self.demo.find('k1')['waiting'] = 2
        with patch.object(window, 'STATUS_MS', 700):
            app.run('Changing the interval of paper-demo', 'interval', key='k2', minutes=60, confirmed=True)
            settle(ROOT, .3)
            self.assertEqual(self.demo.do_status(None)['state'], 'done')
            self.card('k1').segments['off'].invoke()
            self.wait(lambda: app.dialog)
        self.assertIn('2 messages not sent yet', self.shown())
        self.assertEqual(self.asked(), [('k1', 'halt'), ('k1', 'off')])
        self.assertEqual(app.row('k2')['minutes'], 60)
        self.press('Cancel')

    def test_off_asks_its_question_after_the_other_action(self):
        app = self.folders(delay=.4)
        self.demo.find('k1')['waiting'] = 2
        app.run('Changing the interval of paper-demo', 'interval', key='k2', minutes=60, confirmed=True)
        self.card('k1').segments['off'].invoke()
        self.wait(lambda: app.dialog)
        self.assertIn('2 messages not sent yet', self.shown())
        self.assertEqual(self.asked(), [('k1', 'halt'), ('k1', 'off')])
        self.press('Delete')
        self.idle()
        self.assertEqual((self.sent('mode')[-1]['waiting'], self.demo.find('k1')['waiting']), ('delete', 0))

    def test_off_waits_for_the_dialog_of_the_other_action(self):
        app = self.folders(delay=.4)
        self.demo.find('k3').update(aside=[], waiting=1)
        self.card('k3').segments['summary'].invoke()
        settle(ROOT, .1)
        self.card('k2').segments['off'].invoke()
        self.wait(lambda: app.dialog)
        settle(ROOT, .3)
        self.assertEqual((list(app.later), len(self.sent('mode'))), (['k2'], 1))
        self.press('Send first')        # what the dialog starts goes first
        self.wait(lambda: not app.later and not app.task)
        self.idle()
        self.assertEqual(self.asked(), [('k3', 'summary'), ('k2', 'halt'), ('k3', 'summary'), ('k2', 'off')])

    def test_off_takes_the_place_of_an_older_choice_for_the_folder(self):
        for problem in ('', 'The folder is off'):       # the older choice asks its question, or is refused
            with self.subTest(problem):
                app = self.folders(delay=.4)
                self.demo.find('k5')['waiting'] = 1
                self.card('k5').segments['summary'].invoke()
                settle(ROOT, .1)
                self.card('k5').segments['off'].invoke()
                self.demo.fail.update({'mode': problem} if problem else {})
                self.wait(lambda: len(self.sent('mode')) == 2)
                self.demo.fail.clear()
                self.assertEqual((app.note['text'], bool(app.dialog)), ('Setting review-notes to Off…', False))
                self.wait(lambda: app.dialog)
                self.press('Cancel')
                self.idle()
                self.assertEqual(self.asked(), [('k5', 'summary'), ('k5', 'halt'), ('k5', 'off')])
                self.stop()

    def test_an_error_stays_visible_when_off_follows(self):
        app = self.folders(delay=.4)
        self.demo.fail['send_now'] = 'Not everything was sent.'
        for others, shown in ((('k2', 'k3'), 'Not everything was sent.'), (('k1', 'k2'), 'paper-demo: Off')):
            with self.subTest(others):      # sending for a folder that is off now has nothing to say any more
                self.demo.requests.clear()
                app.send_now('k1')
                settle(ROOT, .1)
                for key in others:
                    self.card(key).segments['off'].invoke()
                self.wait(lambda: len(self.sent('mode')) == 2 and not app.task)
                self.idle()
                self.assertEqual(app.note['text'], shown)

    def test_another_action_of_the_folder_does_not_take_the_place_of_off(self):
        app = self.folders(delay=.4)
        app.send_now('k2')
        settle(ROOT, .1)
        self.card('k3').segments['off'].invoke()
        self.card('k3').aside.invoke()
        self.wait(lambda: not app.task)
        self.assertEqual(list(app.later), ['k3'])       # waits for the dialog
        app.dialog.chats[4][0].invoke()
        self.wait(lambda: self.sent('retry_chat') and not app.task and not app.later)
        self.idle()
        self.assertEqual(self.asked(), [('k3', 'halt'), ('k3', 'off')])

    def test_off_is_repeated_while_something_holds_the_folder(self):
        app = self.folders(delay=2)
        self.demo.fail['halt'] = 'That did not work. Try again.'
        app.send_now('k1')
        settle(ROOT, .1)
        self.card('k2').segments['off'].invoke()
        settle(ROOT, .1)
        self.assertEqual((self.asked(), self.demo.find('k2')['mode']), ([('k2', 'halt')], 'summary'))
        self.assertTrue(self.card('k2').segments['off'].pending)
        self.demo.fail.clear()
        self.wait(lambda: self.demo.find('k2')['mode'] == 'off')
        self.assertTrue(self.demo.busy())
        self.wait(lambda: self.sent('mode') and not app.task)
        self.idle()
        self.assertEqual(self.asked(), [('k2', 'halt'), ('k2', 'halt'), ('k2', 'off')])

    def test_a_folder_that_is_being_removed_is_not_touched(self):
        for about in (dict(action='remove', key='k1'), dict(action='forget', key='k1'), dict(action='uninstall')):
            with self.subTest(about):
                app = self.folders()
                app.task, app.asked = dict(about='Removing', key=about.get('key'), mode=None), about
                app.set_mode(app.row('k1'), 'off')
                self.assertEqual((self.asked(), app.later, app.note['text']), ([], {}, 'Still working. Please wait.'))
                app.set_mode(app.row('k2'), 'off')
                self.assertEqual(self.asked(), [] if about['action'] == 'uninstall' else [('k2', 'halt')])
                app.task = None
                self.stop()

    def test_slow_list_and_the_first_page(self):
        self.demo = window_demo.Demo(folder=self.folder)
        self.link = Link(self.demo)
        self.link.hold = {'list'}
        self.app = app = window.App(ROOT, self.link)
        ROOT.deiconify()
        settle(ROOT, .3)
        self.assertIsNone(app.page)
        self.assertIsNone(app.page)
        self.assertTrue(app.loading.winfo_ismapped())
        app.tab_buttons['folders'].invoke()
        self.link.release()
        self.wait(lambda: app.rows)
        self.assertEqual(app.page, 'folders')

    def test_setup_is_told_once_after_the_first_list(self):
        app = self.start(setup=True)
        self.wait(lambda: self.demo.ready)
        app.refresh()
        self.idle()
        settle(ROOT, .2)
        actions = [r['action'] for r in self.demo.requests]
        self.assertEqual(actions.count('ready'), 1)
        self.assertLess(actions.index('list'), actions.index('ready'))

    def test_lost_pipe(self):
        app = self.folders()
        self.pick('k1', 'Recording apps…')
        self.link.inbox.put(None)
        self.wait(lambda: app.ended)
        self.assertIsNone(app.dialog)
        self.assertIn('Project Monitor stopped. Open it again.', self.shown(ROOT))
        self.assertEqual(app.close_button['takefocus'], '1')

    def test_the_service_closes_the_window_without_a_word(self):
        app = self.start()
        with patch.object(ROOT, 'destroy') as destroy:
            self.link.inbox.put({'event': 'close'})
            self.link.inbox.put(None)       # the end of the pipe, which would show the last page
            self.wait(lambda: app.closed)
            settle(ROOT, .2)
        destroy.assert_called_once_with()
        self.assertFalse(app.ended)

    def test_old_tk_line_and_raise(self):
        app = self.start()
        self.link.inbox.put({'hello': {'computer': 'Lab PC', 'tk_old': True}})
        ROOT.withdraw()
        forced = []
        ROOT.focus_force = lambda: forced.append(True)     # The real one would take the keyboard from the person.
        self.addCleanup(delattr, ROOT, 'focus_force')
        self.link.inbox.put({'event': 'raise'})
        settle(ROOT, .2)
        self.assertEqual((ROOT.state(), forced), ('normal', [True]))
        self.assertIn('Clicks may get lost', app.warning['text'])
        self.assertTrue(app.warning.winfo_manager())


class Controls(Case):
    def key(self, widget, name):
        if tk.TkVersion >= 9:
            for _ in range(40):
                widget.focus_force()
                settle(ROOT, .05)
                if ROOT.focus_get() == widget:
                    break
        widget.event_generate(f'<{name}>')
        settle(ROOT, .05)

    @unittest.skipIf(tk.TkVersion < 9, 'with Tk 8.6 a window gets keys only if it comes to the front')
    def test_keyboard(self):
        app = self.folders()
        self.key(app.tab_buttons['live'], 'space')
        self.assertEqual(app.page, 'live')
        self.key(app.tab_buttons['folders'], 'Return')
        self.assertEqual(app.page, 'folders')
        card = self.card('k2')
        order = [card.segments['off'], card.segments['summary'], card.segments['chat'], card.interval, card.more]
        for before, after in zip(order, order[1:]):
            self.assertEqual(str(before.tk_focusNext()), str(after))
        self.key(card.segments['chat'], 'space')
        dialog = app.dialog
        self.assertIsNotNone(dialog)
        self.key(dialog.top, 'Escape')
        self.assertIsNone(app.dialog)
        self.key(card.segments['off'], 'space')
        self.idle()
        self.assertEqual(self.sent('mode')[-1]['mode'], 'off')

    def test_focus_shows_and_is_scrolled_into_view(self):
        app = self.folders(size='760x560')
        last = self.card('k4').more
        rings = len(last.find_all())
        self.key(last, 'FocusIn')
        self.assertTrue(last.focused)
        self.assertGreater(len(last.find_all()), rings)
        self.assertGreater(app.folder_list.canvas.canvasy(0), 0)

    def test_pressed_at_once_and_release_outside_does_nothing(self):
        app = self.folders()
        button = app.add
        plain = button.look()
        button.event_generate('<ButtonPress-1>', x=5, y=5)
        self.assertNotEqual(button.look(), plain)
        button.event_generate('<ButtonRelease-1>', x=-20, y=5)
        self.assertEqual(button.look()[1:], plain[1:])
        self.assertFalse(self.sent('picked'))

    def test_wheel_scrolls_and_text_is_never_below_11_points(self):
        app = self.folders(size='760x560')
        app.scroll(self.card('k1'), 120)
        settle(ROOT)
        self.assertGreater(app.folder_list.canvas.canvasy(0), 0)
        app.show_page('live', True)
        settle(ROOT, .3)
        self.assertGreaterEqual(min(size for size, _ in app.ui.faces), 11)

    def test_long_names_stay_inside_their_card(self):
        name = 'a-very-long-folder-name-of-40-characters'
        rows = [window_demo.row('k1', name, 'chat', issue='Folder unavailable. ' * 6)]
        self.folders(rows=rows, size='760x560', computer='A-computer-with-a-very-long-name.local')
        card = self.card('k1')
        for item in card.find_all():
            if card.type(item) == 'text':
                self.assertLessEqual(card.bbox(item)[2], card.winfo_width())
        self.assertIn('…', self.shown(card))


@unittest.skipUnless(hidden, 'posted clicks need macOS and design/picture/build')
@unittest.skipIf(tk.TkVersion < 9, 'Tk 8.6.12 loses clicks, see feasibility/clicks.md')
class Clicks(Case):
    def click(self, widget):
        hidden.click(ROOT, widget.winfo_rootx() + widget.winfo_width()/2, widget.winfo_rooty() + widget.winfo_height()/2)

    def series(self):
        done = 0
        for _ in range(10):
            target = 'folders' if self.app.page == 'live' else 'live'
            self.click(self.app.tab_buttons[target])
            done += self.app.page == target
        return done

    def test_ten_of_ten_after_each_pointer_event(self):
        app = self.folders()
        button = app.tab_buttons['live']
        x, y = button.winfo_rootx() + 20, button.winfo_rooty() + 10
        counts = [self.series()]
        hidden.pointer(hidden.ENTER, x, y)
        settle(ROOT, .1)
        counts.append(self.series())
        hidden.pointer(hidden.MOVED, x, y - 400)
        hidden.pointer(hidden.EXIT, x, y - 400)
        settle(ROOT, .1)
        counts.append(self.series())
        self.assertEqual(counts, [10, 10, 10])
        app.show_page('folders', True)
        self.idle()
        self.click(self.card('k1').segments['summary'])
        self.idle()
        self.assertEqual(self.sent('mode')[-1]['mode'], 'summary')


class Pipe(unittest.TestCase):
    """window.py as a process of its own, started as the service starts it."""

    def test_lines_are_read_however_they_arrive(self):
        source, target = os.pipe()
        link = window.Link(source, os.open(os.devnull, os.O_WRONLY))
        for part in (b'{"id": 1, "da', b'ta": {}}\nnot json\n[1]\n{"event": "raise"}\n'):
            os.write(target, part)
            time.sleep(.02)
        os.close(target)
        got = [link.inbox.get(timeout=2) for _ in range(3)]
        self.assertEqual(got, [{'id': 1, 'data': {}}, {'event': 'raise'}, None])
        link.close()

    @NEEDS_WINDOW
    def test_real_process(self):
        wrapper = f'''
import sys
sys.path[:0] = [{str(HERE)!r}, {str(PICTURE)!r}]
{'import hidden' if hidden else ''}
import window
start = window.App.__init__
def begin(self, root, link):
    start(self, root, link)
    root.after(2500, self.close)
window.App.__init__ = begin
window.main()
'''
        folder = tempfile.mkdtemp(prefix='pm-window-test-')
        self.addCleanup(shutil.rmtree, folder, True)
        demo = window_demo.Demo(folder=folder, setup=True)
        began = time.perf_counter()
        child = subprocess.Popen([sys.executable, '-I', '-B', '-S', '-c', wrapper],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        ready = []
        real = demo.do_ready
        demo.do_ready = lambda data: (ready.append(time.perf_counter() - began), real(data))[1]
        service = threading.Thread(target=window_demo.serve,
                                   args=(demo, child.stdout.fileno(), child.stdin.fileno()), daemon=True)
        service.start()
        try:
            self.assertEqual(child.wait(20), 0, child.stderr.read().decode())
        finally:
            child.kill()
        service.join(5)
        self.assertFalse(service.is_alive(), 'the service did not see the end of the pipe')
        errors = child.stderr.read().decode()
        self.assertNotIn('Traceback', errors)
        actions = [r['action'] for r in demo.requests]
        self.assertEqual(actions[:1], ['list'])
        self.assertIn('live', actions)
        self.assertTrue(ready, 'Setup got no ready signal')
        print(f'\n  start until the first list is drawn: {ready[0]*1000:.0f} ms', file=sys.stderr)
        for pipe in (child.stdin, child.stdout, child.stderr):
            pipe.close()


if __name__ == '__main__':
    unittest.main()
