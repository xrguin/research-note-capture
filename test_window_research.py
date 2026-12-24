"""Tests of the Research page against the service with fictional data. No window is shown on the screen.

    python3 -I -B test_window_research.py
"""
import gc
import os
from pathlib import Path
import sys
import time
import unittest

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))

import _tkinter  # noqa: E402
import tkinter as tk  # noqa: E402

import test_window as base  # noqa: E402  (it hides the windows and finds design/picture)
import window  # noqa: E402
import window_demo  # noqa: E402
import window_research  # noqa: E402

settle = base.settle
tearDownModule = base.tearDownModule


def setUpModule():
    # Without the helper a test window would lie on the screen and take real clicks, except on a runner of GitHub.
    if not base.settle:
        raise unittest.SkipTest('no window without design/picture/hidden.py')
    base.setUpModule()


class Research(base.Case):
    def research(self, figures=None, days=4, edit=None, size='1040x760', **options):
        """The window on the Research page. `edit` changes the fictional days before the first request."""
        original = window_demo.Demo.__init__

        def begin(demo, *a, **k):
            original(demo, *a, **k)
            demo.history(figures, days)
            if edit:
                edit(demo)
        window_demo.Demo.__init__ = begin
        try:
            app = self.start(size=size, **options)
        finally:
            window_demo.Demo.__init__ = original
        app.tab_buttons['research'].invoke()
        self.ready()
        return app

    def ready(self):
        self.wait(lambda: not self.app.research.busy() and not self.app.task and not self.app.listing, 15)
        settle(base.ROOT, .15)

    @property
    def page(self):
        return self.app.research

    def day(self, index):
        list(self.page.buttons.values())[index].invoke()
        self.ready()

    def card(self, key='k1'):
        return self.page.cards[key]

    def tile(self, name, key='k1'):
        return self.card(key).tiles[next(f['path'] for f in self.card(key).data['figures'] if f['name'] == name)]

    def ticked(self, key='k1'):
        return [f['name'] for f in self.card(key).data['figures'] if self.card(key).tiles[f['path']].ticked]

    def today_of(self, key='k1'):
        return next(p for p in self.demo.research_days[self.demo.today] if p['key'] == key)

    def check_requests(self):
        fields = {'research': {'day'}, 'save_figures': {'key', 'day', 'keep', 'drop'}}
        for request in self.demo.requests:
            action = request['action']
            if action in fields:
                self.assertEqual(set(request) - {'action'}, fields[action])
            if action == 'open' and request['what'] == 'selected':
                self.assertEqual(set(request) - {'action'}, {'what', 'key', 'day'})
            if action == 'open' and request['what'] == 'day_figure':
                self.assertEqual(set(request) - {'action'}, {'what', 'key', 'day', 'figure'})


class Page(Research):
    def test_third_tab_between_the_others_and_live_still_opens_first(self):
        app = self.start()
        self.assertEqual(app.page, 'live')
        self.assertFalse(self.sent('research'))
        order = sorted(app.tab_buttons, key=lambda name: app.tab_buttons[name].winfo_x())
        self.assertEqual(order, ['live', 'research', 'folders'])
        app.tab_buttons['research'].invoke()
        self.ready()
        self.assertEqual((app.page, self.sent('research')[-1]['day']), ('research', ''))

    def test_what_a_day_shows(self):
        self.research()
        text = self.shown(self.card())
        for part in ('pendulum-demo', 'Chat', '4 chats · 3 computers', '09:40', 'Linux lab',
                     'Compared three grid sizes', 'Next step', 'Repeat the test with a longer horizon.',
                     'Decision needed', 'Keep the coarse grid', 'Figures',
                     'pendulum-demo/selected_figures/'):
            self.assertIn(part, text)
        self.assertIn('Changed since', self.shown(self.tile('phase_map.png')))
        third = self.shown(self.card('k3'))
        self.assertIn('Nothing on this day', third)
        self.assertNotIn('Figures', third)
        second = self.shown(self.card('k2'))
        self.assertIn('No figures', second)
        self.assertNotIn('Next step', third)
        self.assertFalse(self.card('k3').tiles)
        self.assertNotIn('k4', self.page.cards, 'a folder that is Off is shown')
        buttons = list(self.page.buttons.values())
        self.assertEqual((buttons[0].head, buttons[0].under, buttons[0].work, buttons[0].selected),
                         ('Today', '5 chats', True, True))
        self.day(1)
        self.assertIn('Deleted since', self.shown(self.tile('old_mesh.png')))
        self.assertNotIn('k2', [k for k, c in self.page.cards.items() if c.data['entries']])

    def test_reading_until_the_first_answer(self):
        app = self.start()
        self.link.hold = {'research'}
        app.tab_buttons['research'].invoke()
        settle(base.ROOT, .2)
        self.assertTrue(self.page.waiting.winfo_ismapped())
        self.assertEqual(self.page.waiting['text'], 'Loading…')
        self.link.release()
        self.ready()
        self.assertFalse(self.page.waiting.winfo_ismapped())

    def test_no_folder_to_show_and_an_empty_today(self):
        self.research(rows=[window_demo.row('k4', 'old', 'off')])
        self.assertTrue(self.page.nothing.winfo_ismapped())
        self.stop()
        self.research(edit=lambda d: d.research_days.pop(d.today))
        first = list(self.page.buttons.values())[0]
        self.assertEqual((first.head, first.under, first.work), ('Today', 'No chats', False))
        self.assertIn('Nothing on this day', self.shown(self.card()))

    def test_an_error_is_shown_and_can_be_tried_again(self):
        self.research()
        self.demo.fail['research'] = 'This day could not be read.'
        self.day(1)
        self.assertTrue(self.page.problem.winfo_ismapped())
        self.assertEqual(self.page.problem_text['text'], 'This day could not be read.')
        self.demo.fail.clear()
        self.page.retry.invoke()
        self.ready()
        self.assertFalse(self.page.problem.winfo_ismapped())
        self.assertIn('old_mesh.png', self.shown(self.tile('old_mesh.png')))

    def test_a_late_answer_for_another_day_is_dropped(self):
        self.research()
        buttons = list(self.page.buttons.values())
        self.link.hold = {'research'}
        buttons[1].invoke()
        buttons[2].invoke()
        self.link.held.reverse()                # The older answer arrives last.
        self.link.release()
        self.ready()
        self.assertEqual(self.page.day(), buttons[2].day)
        self.assertEqual(list(self.page.data)[-1], buttons[2].day)
        self.assertNotIn(buttons[1].day, self.page.data)

    def test_asks_again_only_while_today_is_shown(self):
        self.research()
        asked = len(self.sent('research'))
        self.page.periodic()
        self.ready()
        self.assertEqual(len(self.sent('research')), asked + 1)
        self.day(1)
        asked = len(self.sent('research'))
        self.page.periodic()
        self.ready()
        self.assertEqual(len(self.sent('research')), asked)
        self.day(0)
        self.app.show_page('live', True)
        asked = len(self.sent('research'))
        self.page.periodic()
        self.assertEqual(len(self.sent('research')), asked)
        self.assertIn('research', self.app.timers)
        self.assertEqual(window_research.REFRESH_MS, 30000)

    def test_same_data_redraws_nothing_and_the_scroll_position_stays(self):
        self.research(size='1040x640')
        self.page.area.scroll(500)
        settle(base.ROOT)
        top = self.page.area.canvas.canvasy(0)
        self.assertGreater(top, 300)
        card = self.card()
        draws, items = card.draws, card.find_all()
        tiles = dict(card.tiles)
        pieces = [tile.find_all() for tile in tiles.values()]
        self.page.ask()
        self.ready()
        self.assertEqual((card.draws, card.find_all()), (draws, items))
        self.assertEqual(card.tiles, tiles)
        self.assertEqual([tile.find_all() for tile in tiles.values()], pieces)
        self.assertEqual(self.page.area.canvas.canvasy(0), top)
        self.today_of()['entries'].pop()
        self.page.ask()
        self.ready()
        self.assertGreater(card.draws, draws)
        self.assertEqual(card.tiles, tiles, 'the controls of the figures were made again')


class Saving(Research):
    def test_all_ticked_and_nothing_written_before_save(self):
        self.research()
        names = [f['name'] for f in self.card().data['figures']]
        self.assertEqual(self.ticked(), names)
        self.assertEqual(self.card().save.caption, 'Save (6)')
        self.assertTrue(self.card().save.enabled)
        self.assertFalse(self.card().folder.enabled)
        self.card().toggle(self.tile('phase_map.png'))
        self.assertEqual(self.card().save.caption, 'Save (5)')
        self.assertFalse(self.sent('save_figures'))
        self.card().save.invoke()
        self.ready()
        sent = self.sent('save_figures')[-1]
        ids = [f['id'] for f in self.card().data['figures'] if f['name'] != 'phase_map.png']
        self.assertEqual((sent['key'], sent['day'], sent['keep']), ('k1', self.demo.today, ids))
        self.assertEqual(sent['drop'], [f['id'] for f in self.card().data['figures'] if f['name'] == 'phase_map.png'])
        self.assertIn('5 saved', self.app.note['text'])
        self.assertFalse(self.card().save.enabled)
        self.assertNotIn('phase_map.png', self.ticked())
        self.assertIn('Saved', self.shown(self.tile('grid_error.png')))
        self.assertNotIn('Saved', self.shown(self.tile('phase_map.png')))
        self.card().folder.invoke()
        self.wait(lambda: self.demo.opened)
        self.assertEqual(self.demo.opened[-1], ('selected', 'k1', self.demo.today))
        self.check_requests()

    def test_untick_all_that_was_saved(self):
        self.research()
        self.day(1)
        self.assertEqual(self.ticked(), ['grid_error.png', 'old_mesh.png'])
        self.assertFalse(self.card().save.enabled, 'nothing differs from what is saved')
        for name in ('grid_error.png', 'old_mesh.png'):
            self.card().toggle(self.tile(name))
        self.assertEqual(self.card().save.caption, 'Save (0)')
        self.card().save.invoke()
        self.ready()
        self.assertEqual(self.sent('save_figures')[-1]['keep'], [])
        self.assertEqual(self.ticked(), [], 'the figures were ticked again after saving none')
        self.assertFalse(self.card().save.enabled)

    def test_ticks_stay_over_a_refresh_another_day_and_another_page(self):
        self.research()
        self.card().toggle(self.tile('grid_error.png'))
        want = self.ticked()
        self.assertNotIn('grid_error.png', want)
        self.today_of()['entries'].pop()
        self.today_of()['figures'][1]['picture'] = None
        self.page.ask()
        self.ready()
        self.assertEqual(self.ticked(), want)
        self.day(1)
        self.day(0)
        self.assertEqual(self.ticked(), want)
        self.app.show_page('folders', True)
        self.app.show_page('research', True)
        self.ready()
        self.assertEqual(self.ticked(), want)
        # The same file drawn again gets another id, and the choice stays.
        self.today_of()['figures'][0].update(id='new-id', picture=None)
        self.page.ask()
        self.ready()
        self.assertEqual(self.ticked(), want)

    def test_a_failed_save_keeps_the_ticks(self):
        self.research()
        self.card().toggle(self.tile('grid_error.png'))
        want = self.ticked()
        self.assertNotIn('grid_error.png', want)
        self.demo.fail['save_figures'] = 'The disk is full.'
        self.card().save.invoke()
        self.ready()
        self.assertEqual(self.app.note['text'], 'The disk is full.')
        self.assertEqual(self.ticked(), want)
        self.assertTrue(self.card().save.enabled)
        self.assertFalse(self.card().save.pending)

    def test_one_save_at_a_time_and_ticks_made_meanwhile_stay(self):
        self.research(delay=.6)
        self.card().save.invoke()
        self.assertTrue(self.card().save.pending)
        self.assertFalse(self.card().save.enabled)
        self.card().save.invoke()
        self.card().toggle(self.tile('grid_error.png'))
        self.assertFalse(self.card().save.enabled)
        self.ready()
        self.assertEqual(len(self.sent('save_figures')), 1)
        self.assertNotIn('grid_error.png', self.ticked())
        self.assertTrue(self.card().save.enabled)

    def test_a_save_that_ends_on_another_day(self):
        self.research(delay=.3)
        today = self.demo.today
        self.card().save.invoke()
        list(self.page.buttons.values())[1].invoke()
        self.ready()
        self.assertNotIn(today, self.page.data, 'the saved day would show its old state')
        self.day(0)
        self.assertFalse(self.card().save.enabled)

    def test_left_out_figures_stay_unticked_in_a_new_window(self):
        def saved_none(demo):
            for figure in demo.research_days[demo.today][0]['figures']:
                figure['left_out'] = True
            demo.research_days[demo.today][0]['figures'].append(window_demo.figure_of('new.png', demo.now))
        self.research(edit=saved_none)
        self.assertEqual(self.ticked(), ['new.png'])
        self.assertTrue(self.card().save.enabled)

    def test_a_figure_that_comes_after_a_save_is_ticked(self):
        self.research()
        self.card().toggle(self.tile('grid_error.png'))
        self.card().save.invoke()
        self.ready()
        self.today_of()['figures'].append(window_demo.figure_of('later.png', time.time()))
        self.page.ask()
        self.ready()
        self.assertIn('later.png', self.ticked())
        self.assertNotIn('grid_error.png', self.ticked())


class Fixes(Research):
    def test_a_card_keeps_its_day_until_it_shows_another(self):
        self.research()
        today, yesterday = list(self.page.buttons)[:2]
        self.day(1)
        self.day(0)
        card, tile = self.card(), self.tile('grid_error.png')
        list(self.page.buttons.values())[1].invoke()
        # The click is taken, the card is not drawn again yet.
        self.assertEqual((self.page.day(), card.day), (yesterday, today))
        card.toggle(tile)
        card.open_figure(tile.figure)
        card.save.invoke()
        self.assertEqual(self.sent('save_figures')[-1]['day'], today)
        self.assertEqual(len(self.sent('save_figures')[-1]['drop']), 1)
        self.wait(lambda: self.demo.opened)
        self.assertEqual(self.demo.opened[-1][2], today)
        self.ready()

    def test_a_picture_stays_when_the_store_is_emptied(self):
        self.research()
        tile = self.tile('grid_error.png')
        item = next(i for i in tile.find_all() if tile.type(i) == 'image')
        image = tile.itemcget(item, 'image')
        self.page.pictures.update({('full', n): None for n in range(400)})
        other = self.tile('phase_map.png')
        self.page.pictures.pop((other.figure['id'], other.figure['picture']), None)
        self.page.read_picture(other)           # the 401st picture empties the store
        gc.collect()
        self.assertEqual(len(self.page.pictures), 1)
        self.assertIn(image, base.ROOT.tk.splitlist(base.ROOT.tk.call('image', 'names')))

    def test_a_fault_in_one_card_leaves_the_others(self):
        app = self.start()
        errors = []
        base.ROOT.report_callback_exception = lambda kind, value, trace: errors.append(kind)
        self.addCleanup(delattr, base.ROOT, 'report_callback_exception')
        draw = self.page.draw_card

        def broken(card, key):
            if key == 'k1':
                self.page.later = lambda *job: None     # no new answer may start the work again
                raise RuntimeError('one fault')
            draw(card, key)
        self.page.draw_card = broken
        app.tab_buttons['research'].invoke()
        self.wait(lambda: 'k2' in self.page.cards and self.page.cards['k2'].data)
        self.assertEqual(errors, [RuntimeError])


class Figures(Research):
    def test_pictures_wrong_file_and_no_picture(self):
        self.research()
        for name, kind in (('broken_export.png', 'PNG'), ('report_tables.pdf', 'PDF')):
            self.assertIn(kind, self.texts(self.tile(name)))
        tile = self.tile('grid_error.png')
        images = [i for i in tile.find_all() if tile.type(i) == 'image']
        self.assertEqual(len(images), 1)
        box = tile.bbox(images[0])
        self.assertLessEqual(box[2] - box[0], tile.winfo_width())
        self.assertGreaterEqual(box[2] - box[0], self.app.ui.px(150))
        read = dict(self.page.pictures)
        self.page.ask()
        self.ready()
        self.assertEqual(self.page.pictures, read)

    def test_one_picture_in_each_step(self):
        read, steps = [], []
        small, step = window_research.style.small_picture, window_research.ResearchPage.step

        def counted(*args):
            if 'small-' in str(args[1]):        # The Live Monitor reads a figure of its own.
                read.append(args[1])
            return small(*args)

        def one(page):
            before = len(read)
            step(page)
            steps.append(len(read) - before)
        window_research.style.small_picture, window_research.ResearchPage.step = counted, one
        self.addCleanup(setattr, window_research.style, 'small_picture', small)
        self.addCleanup(setattr, window_research.ResearchPage, 'step', step)
        self.research(figures=12)
        self.assertEqual((len(read), max(steps)), (12, 1))
        self.assertEqual(sum(steps), len(read), 'a picture was read outside the idle steps')

    def test_click_on_the_picture_opens_and_below_it_ticks(self):
        self.research()
        tile = self.tile('grid_error.png')
        figure = tile.figure

        def press(x, y, to=None):
            tile.event_generate('<ButtonPress-1>', x=x, y=y)
            tile.event_generate('<ButtonRelease-1>', x=(to or (x, y))[0], y=(to or (x, y))[1])
            settle(base.ROOT, .05)
        press(40, 40)
        self.assertEqual(self.demo.opened, [('day_figure', 'k1', self.demo.today, figure['id'])])
        self.assertTrue(tile.ticked)
        press(20, self.app.ui.px(120))
        self.assertFalse(tile.ticked)
        press(20, self.app.ui.px(120), to=(-30, 5))
        press(40, 40, to=(20, self.app.ui.px(120)))
        self.assertFalse(tile.ticked)
        self.assertEqual(len(self.demo.opened), 1)
        self.check_requests()

    def test_two_figures_of_one_name_show_their_paths(self):
        def twice(demo):
            figures = demo.research_days[demo.today][0]['figures']
            figures[1].update(name='grid_error.png', path='old/grid_error.png')
        self.research(edit=twice)
        card = self.card()
        for path in ('results/grid_error.png', 'old/grid_error.png'):
            self.assertIn(path, self.texts(card.tiles[path]))

    def test_none_one_twelve_and_sixty_with_sixty_days(self):
        for number, days in ((0, 4), (1, 4), (12, 4), (60, 60)):
            self.research(figures=number, days=days)
            self.assertEqual(len(self.card().tiles), number)
            self.assertEqual(len(self.page.buttons), days)
            if number:
                self.assertEqual(self.card().save.caption, f'Save ({number})')
                self.assertGreater(self.card().save.winfo_y(),
                                   max(t.winfo_y() + t.winfo_height() for t in self.card().tiles.values()) - 1)
            else:
                self.assertIn('No figures', self.shown(self.card()))
                self.assertFalse(self.card().save.winfo_ismapped())
            self.stop()

    def test_long_names_stay_inside_at_both_widths(self):
        def long(demo):
            demo.rows[0]['alias'] = 'a-very-long-folder-name-of-40-characters'
            project = demo.research_days[demo.today][0]
            project['figures'] = [window_demo.figure_of(f'figure_{n}_{"x"*47}.png', demo.now + n) for n in range(5)]
            project['entries'][0].update(computer='A-computer-with-a-very-long-name.local', text='word' * 80)
        self.assertGreaterEqual(len(window_demo.figure_of(f'figure_0_{"x"*47}.png', 0)['name']), 60)
        for size in ('760x560', '1100x800'):
            self.research(edit=long, size=size)
            card = self.card()
            for widget in (card, *card.tiles.values()):
                for item in widget.find_all():
                    if widget.type(item) == 'text':
                        box = widget.bbox(item)
                        self.assertLessEqual(box[2], widget.winfo_width(), widget.itemcget(item, 'text'))
                        self.assertGreaterEqual(box[0], 0)
            for child in (card.save, card.folder, *card.tiles.values()):
                self.assertLessEqual(child.winfo_x() + child.winfo_width(), card.winfo_width())
            self.assertIn('…', self.shown(card))
            self.stop()


class Keyboard(Research):
    def key(self, widget, name):
        widget.focus_force()
        settle(base.ROOT, .05)
        widget.event_generate(f'<{name}>')
        settle(base.ROOT, .05)

    def test_days_figures_and_buttons(self):
        self.research()
        buttons = list(self.page.buttons.values())
        card = self.card()
        tiles = [card.tiles[f['path']] for f in card.data['figures']]
        order = [*tiles, card.save]
        for before, after in zip(order, order[1:]):
            self.assertEqual(str(before.tk_focusNext()), str(after))
        self.assertEqual(str(buttons[0].tk_focusNext()), str(buttons[1]))
        self.key(tiles[0], 'space')
        self.assertFalse(tiles[0].ticked)
        self.key(tiles[0], 'Return')
        self.assertEqual(self.demo.opened[-1][0], 'day_figure')
        self.key(card.save, 'Return')
        self.ready()
        self.assertEqual(len(self.sent('save_figures')), 1)
        self.key(buttons[0], 'Down')
        self.assertIs(base.ROOT.focus_get(), buttons[1])
        self.key(buttons[1], 'space')
        self.ready()
        self.assertEqual(self.page.day(), buttons[1].day)

    def test_focus_shows_and_is_scrolled_into_view(self):
        self.research(figures=24, days=30, size='760x560')
        for widget, area in ((list(self.card().tiles.values())[-1], self.page.area),
                             (list(self.page.buttons.values())[-1], self.page.list)):
            rings = len(widget.find_all())
            self.key(widget, 'FocusIn')
            self.assertTrue(widget.focused)
            self.assertGreater(len(widget.find_all()), rings)
            self.assertGreater(area.canvas.canvasy(0), 0)

    def test_wheel_scrolls_the_list_under_the_pointer(self):
        self.research(figures=24, days=30, size='760x560')
        self.app.scroll(list(self.page.buttons.values())[3], 100)
        settle(base.ROOT)
        self.assertGreater(self.page.list.canvas.canvasy(0), 0)
        self.assertEqual(self.page.area.canvas.canvasy(0), 0)
        self.app.scroll(self.card(), 100)
        settle(base.ROOT)
        self.assertGreater(self.page.area.canvas.canvasy(0), 0)

    def test_lost_pipe(self):
        app = self.research()
        self.link.inbox.put(None)
        self.wait(lambda: app.ended)
        self.page.periodic()
        self.assertFalse(app.tab_buttons['research'].winfo_ismapped())


@unittest.skipIf(tk.TkVersion < 9, 'Tk 8.6.12 on this Mac redraws many controls in up to 0.2 s')
class Speed(Research):
    """R8: the window never waits. No single step of the Tk thread takes 50 ms."""

    def longest(self, action):
        action()
        worst, quiet, end = 0, None, time.perf_counter() + 20
        while time.perf_counter() < end and not (quiet and time.perf_counter() - quiet > .4):
            began = time.perf_counter()
            if not base.ROOT.tk.dooneevent(_tkinter.DONT_WAIT):
                time.sleep(.001)
            worst = max(worst, time.perf_counter() - began)
            if not quiet and not self.page.busy() and not self.app.task:
                quiet = time.perf_counter()
        return worst

    def test_sixty_figures(self):
        def own_files(demo):
            for number, figure in enumerate(demo.research_days[demo.today][0]['figures']):
                path = demo.folder / f'small-{figure["id"]}.png'
                window_demo.picture(path, number)
                figure.pop('kind')
                figure['picture'] = str(path)
        app = self.start()
        self.demo.history(60, 60)
        own_files(self.demo)
        for projects in self.demo.research_days.values():
            for project in projects:
                for figure in project['figures']:
                    self.demo.made(figure)
        times = {'open': self.longest(app.tab_buttons['research'].invoke)}
        self.assertEqual(sum(v is not None for v in self.page.pictures.values()), 60)
        times['yesterday'] = self.longest(list(self.page.buttons.values())[1].invoke)
        times['back'] = self.longest(list(self.page.buttons.values())[0].invoke)
        times['save'] = self.longest(self.card().save.invoke)
        print('\n  longest step of the Tk thread: ' + ', '.join(f'{k} {v*1000:.0f} ms' for k, v in times.items()),
              file=sys.stderr)
        self.assertLess(max(times.values()), .05, times)


@unittest.skipUnless(base.hidden, 'posted clicks need macOS and design/picture/build')
@unittest.skipIf(tk.TkVersion < 9, 'Tk 8.6.12 loses clicks, see feasibility/clicks.md')
class Clicks(Research):
    def click(self, widget, y=None):
        base.hidden.click(base.ROOT, widget.winfo_rootx() + widget.winfo_width()/2,
                          widget.winfo_rooty() + (widget.winfo_height()/2 if y is None else y))

    def series(self):
        done, tile = 0, self.tile('grid_error.png')
        for _ in range(10):
            before = tile.ticked
            self.click(tile, self.app.ui.px(120))
            done += tile.ticked != before
        return done

    def test_ten_of_ten_after_each_pointer_event(self):
        self.research()
        hidden, tile = base.hidden, self.tile('grid_error.png')
        x, y = tile.winfo_rootx() + 20, tile.winfo_rooty() + 10
        counts = [self.series()]
        hidden.pointer(hidden.ENTER, x, y)
        settle(base.ROOT, .1)
        counts.append(self.series())
        hidden.pointer(hidden.MOVED, x, y - 900)
        hidden.pointer(hidden.EXIT, x, y - 900)
        settle(base.ROOT, .1)
        counts.append(self.series())
        self.assertEqual(counts, [10, 10, 10])
        self.click(list(self.page.buttons.values())[1])
        self.ready()
        self.assertEqual(self.page.day(), list(self.page.buttons)[1])


if __name__ == '__main__':
    unittest.main()
