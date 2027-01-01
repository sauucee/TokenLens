"""Run with TOKENLENS_TEST_GUI=1 under a private display. Uses a synthetic cache."""
import os
import time
import unittest
import warnings
from datetime import date, timedelta
from unittest.mock import Mock, call, patch

from tests.helpers import TlTest


@unittest.skipUnless(os.getenv('TOKENLENS_TEST_GUI') == '1', 'requires a private GTK display')
class TestDashboard(TlTest):
    @classmethod
    def setUpClass(cls):
        import gi
        gi.require_version('Gtk', '4.0')
        gi.require_version('Adw', '1')
        from gi.repository import Adw, Gio
        Adw.init()
        cls.app = Adw.Application(application_id='io.github.sauucee.TokenLens.Test',
                                  flags=Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    def wait(self, ready):
        from gi.repository import GLib
        context = GLib.MainContext.default()
        # Dispatch pending events immediately. Sleeping between events lets
        # redraws starve the idle callback that delivers a finished report.
        timeout = GLib.timeout_source_new(10_000)
        timeout.set_priority(GLib.PRIORITY_HIGH)
        timeout.set_callback(lambda *_: GLib.SOURCE_REMOVE)
        timeout.attach(context)
        try:
            with warnings.catch_warnings():
                # PyGObject probes the deprecated asyncio policy on every iteration.
                warnings.filterwarnings('ignore', r"'asyncio.get_event_loop_policy' is deprecated",
                                        DeprecationWarning, r'gi.events$')
                while not timeout.is_destroyed():
                    if ready():
                        return
                    context.iteration(True)
        finally:
            timeout.destroy()
        self.fail('GTK did not reach the expected state')

    def setUp(self):
        super().setUp()
        from tl.ui import DashboardWindow
        patcher = patch.dict(os.environ, TOKENLENS_HOME=self.tmp.name,
                             TOKENLENS_CACHE=self.cache.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        today = date.today().isoformat()
        earlier = (date.today() - timedelta(days=4)).isoformat()
        self.cache.replace_usage('codex', '/fake', {
            ('s1', 'gpt-test', today): (3, 10, 100, 0, 2, 113, 1),
            ('s2', 'different', earlier): (20, 1, 0, 0, 0, 21, 1),
        }, hours={today + 'T00': (113, 1)})
        self.cache.replace_usage('hermes', '/fake', {
            ('s', 'model', today): (10, 4, 10, 0, 2, 24, 1),
        }, hours={today + 'T00': (24, 1)})
        root = os.path.join(self.tmp.name, '.codex')
        os.makedirs(os.path.join(root, 'sessions'))
        self.cache.mark_source('codex', root, time.time(), 1, 2)
        self.win = DashboardWindow(self.app, self.cache.path)
        self.addCleanup(self.win.close)
        self.addCleanup(self.close_dialog)
        self.win.present()
        self.wait(lambda: self.win.data and not self.win.loading)

    def close_dialog(self):
        if (dialog := self.win.get_visible_dialog()) is not None:
            dialog.force_close()

    def resize(self, width, height):
        # GTK's Win32 backend applies a new default size when mapping the window.
        if os.name == 'nt':
            self.win.set_visible(False)
        self.win.set_default_size(width, height)
        if os.name == 'nt':
            self.win.present()

    def widgets(self, kind, parent=None):
        def walk(widget):
            if not widget.get_visible():
                return
            if isinstance(widget, kind):
                yield widget
            child = widget.get_first_child()
            while child:
                yield from walk(child)
                child = child.get_next_sibling()
        return list(walk(parent or self.win.get_content()))

    def visible_text(self, parent=None):
        from gi.repository import Gtk
        return [item.get_text() for item in self.widgets(Gtk.Label, parent)]

    def timeline(self):
        from tl.plots import Timeline
        charts = self.widgets(Timeline)
        self.assertEqual(len(charts), 1)
        return charts[0]

    def test_period_agent_and_search_are_consistent(self):
        self.assertIn('Codex', self.visible_text())
        self.assertIn('158', self.visible_text())
        self.win.select_agent('codex')
        self.assertIn('134', self.visible_text())
        self.win.select_range(1)
        self.wait(lambda: not self.win.loading)
        self.assertIn('113', self.visible_text())
        self.win.select_page('Models')
        self.assertIn('gpt-test', self.visible_text())
        self.assertNotIn('different', self.visible_text())
        self.win.search.set_text('not present')
        self.wait(lambda: 'No matches' in self.visible_text())
        self.win.search.set_text('gpt')
        self.wait(lambda: 'gpt-test' in self.visible_text())
        self.win.reload()
        self.wait(lambda: not self.win.loading)
        self.assertEqual(self.win.search.get_text(), 'gpt')
        self.assertIn('gpt-test', self.visible_text())
        self.win.select_page('Sessions')
        self.assertIn('s1', self.visible_text())
        self.assertNotIn('s2', self.visible_text())

    def test_replacing_the_overview_releases_old_charts(self):
        import gc
        import weakref
        from tl.plots import Timeline
        old = []
        for agent in ('codex', None, 'hermes', None):
            chart = self.timeline()
            self.assertIsInstance(chart, Timeline)
            old.append(weakref.ref(chart))
            del chart
            self.win.select_agent(agent)
        gc.collect()
        self.assertEqual(sum(ref() is not None for ref in old), 0)

    def test_page_switches_reuse_the_snapshot_and_model_navigation_renders_once(self):
        from tl.report import summarize
        with patch('tl.ui.summarize', wraps=summarize) as aggregate:
            self.win.select_page('Sessions')
            self.win.select_page('Models')
            aggregate.assert_not_called()
            with patch.object(self.win, '_render', wraps=self.win._render) as render:
                self.win._model_sessions(self.win.view['models'][0])
                render.assert_called_once()
            self.assertEqual(aggregate.call_count, 1)
            self.win._clear_model()
            self.assertEqual(aggregate.call_count, 1)

    def test_one_model_overview_shows_meaningful_session_counts(self):
        from tl.ui import event_count, pct
        self.assertEqual(pct(99_999, 100_000), '>99.9%')
        self.assertEqual(pct(100, 100), '100.0%')
        self.assertEqual(pct(1, 100_000), '<0.1%')
        for agent, unit in (('hermes', 'batches'), ('opencode', 'updates'),
                            ('codex', 'requests'), ('zcode', 'requests')):
            self.assertEqual(event_count({'agent': agent, 'events': 3}), f'3 {unit}')
        self.win.select_agent('codex')
        self.win.select_range(1)
        self.wait(lambda: not self.win.loading)
        self.assertIn('1 request', self.visible_text())
        self.win._detail(self.win.view['sessions'][0])
        dialog = self.win.get_visible_dialog()
        self.assertIn('gpt-test', self.visible_text(dialog))
        self.assertIn('1 request', self.visible_text(dialog))
        dialog.force_close()

    def test_stale_snapshot_offers_a_scan_and_failed_sources_offer_details(self):
        self.win.data['stale'] = True
        self.win._status()
        self.assertEqual(self.win.banner.get_button_label(), 'Scan now')
        with patch.object(self.win, 'reload') as refresh:
            self.win.banner.emit('button-clicked')
            refresh.assert_called_once_with(scan=True)
        self.win.data['sources'][0]['state'] = 'missing'
        self.win._status()
        self.assertEqual(self.win.banner.get_button_label(), 'Data sources')

    def test_close_releases_window_and_data_even_in_a_long_running_application(self):
        import gc
        import weakref
        from tl.ui import DashboardWindow
        window = DashboardWindow(self.app, self.cache.path)
        try:
            window.present()
            self.wait(lambda: window.data and not window.loading)
            window.select_page('Sessions')
            window.select_page('Overview')
            ref = weakref.ref(window)
        finally:
            window.close()
        del window
        self.wait(lambda: len(self.app.get_windows()) == 1)
        gc.collect()
        self.assertIsNone(ref())

    def test_refresh_does_not_spawn_a_second_python_or_compute_unused_records(self):
        with patch('tl.dashboard._cli', side_effect=AssertionError('spawned CLI')), \
                patch('tl.cache.Cache.daily_totals_all', side_effect=AssertionError('queried history')):
            self.win.select_range(1)
            self.wait(lambda: not self.win.loading)
        self.assertEqual(self.win.data['detail']['days'], 1)
        self.assertEqual(self.win.view['total'], 137)

    def test_session_pages_bound_widget_count_and_reset_after_search(self):
        today = date.today().isoformat()
        self.cache.replace_usage('codex', '/more', {
            (f'example-{i:03d}', 'm', today): (i, 0, 0, 0, 0, i, 1)
            for i in range(100, 216)
        })
        self.win.reload()
        self.wait(lambda: not self.win.loading)
        self.win.select_page('Sessions')
        self.assertIn('1–50 of 119', self.visible_text())
        self.assertIn('example-215', self.visible_text())
        self.assertNotIn('example-101', self.visible_text())
        self.assertFalse(self.win.previous_page.get_sensitive())
        self.win.next_page.emit('clicked')
        self.assertIn('51–100 of 119', self.visible_text())
        self.assertNotIn('example-215', self.visible_text())
        self.win.next_page.emit('clicked')
        self.assertFalse(self.win.next_page.get_sensitive())
        self.assertIn('example-101', self.visible_text())
        self.win.previous_page.emit('clicked')
        self.assertIn('51–100 of 119', self.visible_text())
        self.win.search.set_text('example-201')
        self.wait(lambda: 'example-201' in self.visible_text())
        self.assertFalse(self.win.pager.get_visible())
        self.win.search.set_text('')
        self.wait(lambda: self.win.pager.get_visible())
        self.assertIn('1–50 of 119', self.visible_text())
        self.win.select_page('Overview')
        self.assertFalse(self.win.pager.get_visible())

    def test_previous_period_navigation_and_latest_request_win(self):
        yesterday = date.today() - timedelta(days=1)
        self.win.select_range(7, yesterday)
        self.win.select_range(1, yesterday)
        self.wait(lambda: not self.win.loading)
        self.assertEqual(self.win.data['detail']['days'], 1)
        self.assertEqual(self.win.data['detail']['end'], yesterday.isoformat())
        self.assertIn('No usage in this period', self.visible_text())
        self.win.select_range(7)
        self.wait(lambda: not self.win.loading)
        self.assertIn('158', self.visible_text())

    def test_paging_tracks_range_changes_with_identical_rows_and_failed_reads(self):
        today = date.today().isoformat()
        self.cache.replace_usage('codex', '/fake', {
            (f'example-{i}', 'gpt-test', today): (i, 0, 0, 0, 0, i, 1)
            for i in range(100, 215)
        })
        self.win.reload()
        self.wait(lambda: not self.win.loading)
        self.win._model_sessions(self.win.view['models'][0])
        self.win.next_page.emit('clicked')
        self.assertEqual(self.win.page_count.get_text(), '51–100 of 115')
        with patch('tl.dashboard.load_status', side_effect=RuntimeError('busy')), patch('sys.stderr'):
            self.win.select_range(7)
            self.wait(lambda: not self.win.loading)
        self.assertEqual(self.win.days, 30)
        self.assertEqual(self.win.offset, 50)
        self.assertIn('example-164', self.visible_text(self.win.rows.get_first_child()))
        self.win.select_range(1)
        self.wait(lambda: not self.win.loading)
        self.assertEqual(self.win.page_count.get_text(), '1–50 of 115')
        self.assertIn('example-214', self.visible_text(self.win.rows.get_first_child()))
        self.win.next_page.emit('clicked')
        self.assertEqual(self.win.page_count.get_text(), '51–100 of 115')
        self.assertIn('example-164', self.visible_text(self.win.rows.get_first_child()))

    def test_requested_period_never_exports_the_previous_snapshot(self):
        from threading import Event
        from tl import dashboard
        loaded = Event()
        original = dashboard.load_status
        def blocked(*args, **kwargs):
            loaded.wait(5)
            return original(*args, **kwargs)
        self.win.select_page('Models')
        with patch('tl.dashboard.load_status', side_effect=blocked):
            try:
                self.win.reload()
                self.win.select_range(1)
                self.assertFalse(self.win.body.get_sensitive())
                self.assertFalse(self.win.table_controls.get_sensitive())
                with patch.object(self.win, '_copy') as copy, patch('tl.dashboard.csv_data') as csv:
                    self.win._copy_summary()
                    self.win._export()
                    copy.assert_not_called()
                    csv.assert_not_called()
            finally:
                loaded.set()
                self.wait(lambda: not self.win.loading)
        self.assertTrue(self.win.table_controls.get_sensitive())
        self.assertEqual(self.win.view['total'], 137)

    def test_scanning_an_empty_source_changes_the_empty_state(self):
        self.win.select_range(1, date.today() - timedelta(days=2))
        self.wait(lambda: not self.win.loading)
        self.win.data['last_scan'] = None
        self.win._render()
        self.assertIn('No usage scanned yet', self.visible_text())
        self.win.reload()
        self.wait(lambda: not self.win.loading)
        self.assertIn('No usage in this period', self.visible_text())

    def test_layout_fits_a_narrow_window_and_readable_details(self):
        from gi.repository import Gtk
        self.resize(360, 710)
        self.wait(lambda: 0 < self.win.get_width() <= 360)
        minimum = self.win.root.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
        self.assertLessEqual(minimum, 350)
        self.win.select_page('Models')
        self.assertLessEqual(self.win.root.measure(Gtk.Orientation.HORIZONTAL, -1)[0], 350)
        self.resize(1152, 774)
        self.wait(lambda: self.win.get_width() > 1040)
        self.win._detail(self.win.view['models'][0])
        self.wait(lambda: self.win.get_visible_dialog() is not None and
                  self.win.get_visible_dialog().get_width() > 0)
        self.assertGreaterEqual(self.win.get_visible_dialog().get_width(), 380)
        self.win.get_visible_dialog().force_close()

    def test_large_text_fits_with_all_agents_and_the_comparison_enabled(self):
        from gi.repository import Gtk
        for i, agent in enumerate(('opencode', 'zcode')):
            self.cache.replace_usage(agent, '/more', {
                ('s', 'agent', str(date.today())): (i + 2, 0, 0, 0, 0, i + 2, 1),
            })
        self.cache.replace_usage('codex', '/older', {
            ('s', 'a', str(date.today() - timedelta(days=30))): (10, 0, 0, 0, 0, 10, 1),
        })
        settings = Gtk.Settings.get_default()
        font = settings.props.gtk_font_name
        try:
            settings.props.gtk_font_name = 'Adwaita Sans 13.75'
            self.win.reload()
            self.wait(lambda: not self.win.loading)
            self.win.bars_button.set_active(True)
            self.win.compare_button.set_active(True)
            for width in (550, 360):
                self.resize(width, 710)
                self.wait(lambda: width - 20 <= self.win.get_width() <= width)
                self.assertLessEqual(self.win.root.measure(Gtk.Orientation.HORIZONTAL, -1)[0],
                                     self.win.get_width())
        finally:
            settings.props.gtk_font_name = font

    def test_compact_sort_can_reverse_a_column_missing_from_the_header(self):
        self.resize(360, 710)
        self.wait(lambda: self.win.tiny)
        self.win.select_page('Models')
        self.win.sort_dropdown.set_selected(4)  # Fresh input
        self.assertEqual(self.win.sort, 'Fresh input')
        self.assertIn('different', self.visible_text(self.win.rows.get_first_child()))
        self.win.reverse_sort.emit('clicked')
        self.assertFalse(self.win.descending)
        self.assertIn('gpt-test', self.visible_text(self.win.rows.get_first_child()))
        self.win.sort_buttons['Tokens'].emit('clicked')
        self.assertTrue(self.win.descending)
        self.assertEqual(self.win.sort_dropdown.get_selected(), 0)

    def test_large_text_day_drilldown_keeps_title_and_request_count_readable(self):
        from gi.repository import Gtk
        settings = Gtk.Settings.get_default()
        font = settings.props.gtk_font_name
        self.addCleanup(setattr, settings.props, 'gtk_font_name', font)
        settings.props.gtk_font_name = 'Adwaita Sans 13.75'
        self.resize(360, 710)
        self.wait(lambda: self.win.tiny and self.win.get_width() <= 360)
        self.win.select_agent('codex')
        self.win._inspect_day(date.today() - timedelta(days=4))
        self.wait(lambda: not self.win.loading and self.win.timeline and self.win.timeline.get_width())
        labels = [item for item in self.widgets(Gtk.Label) if item.get_text() in ('Overview', '1 request')
                  and item.is_ancestor(self.win.root)]
        self.assertEqual(len(labels), 2)
        for item in labels:
            with self.subTest(label=item.get_text()):
                self.assertFalse(item.get_layout().is_ellipsized())

    def test_large_current_day_counts_fit_a_small_window(self):
        from gi.repository import Gtk
        settings = Gtk.Settings.get_default()
        self.addCleanup(setattr, settings.props, 'gtk_font_name', settings.props.gtk_font_name)
        settings.props.gtk_font_name = 'Adwaita Sans 13.75'
        today = str(date.today())
        yesterday = str(date.today() - timedelta(days=1))
        n = 623_000_000
        self.cache.replace_usage('codex', '/large', {
            ('s3', 'gpt-test', today): (n, 0, 0, 0, 0, n, 1),
            ('s3', 'gpt-test', yesterday): (1, 0, 0, 0, 0, 1, 1),
        }, hours={today + 'T00': (n, 1)}, minutes={yesterday + 'T00:00': (1, 1)})
        self.resize(360, 710)
        self.wait(lambda: self.win.tiny and self.win.get_width() <= 360)
        self.win.select_range(1)
        self.wait(lambda: not self.win.loading and self.win.timeline and self.win.timeline.get_width())
        self.assertTrue(self.win.compare_button.get_visible())
        self.assertLessEqual(self.win.root.measure(Gtk.Orientation.HORIZONTAL, -1)[0], 350)

    def test_menus_reopen_and_calendar_applies_the_selected_end_date(self):
        from gi.repository import GLib, Gtk
        self.win._layout(1)
        for menu in (self.win.agents, self.win.dates):
            for _ in range(2):
                menu.popup()
                self.wait(lambda: menu.get_popover() and menu.get_popover().get_mapped())
                menu.popdown()
                self.wait(lambda: not menu.get_popover())
        self.win.agents.popup()
        choices = self.win.agents.get_popover().get_child()
        codex, = [item for item in self.widgets(Gtk.Button, choices)
                  if 'Codex' in self.visible_text(item)]
        codex.emit('clicked')
        self.wait(lambda: self.win.agent == 'codex' and not self.win.agents.get_popover())
        self.win.dates.popup()
        container = self.win.dates.get_popover().get_child()
        past = date.today() - timedelta(days=4)
        container.get_first_child().select_day(GLib.DateTime.new_local(past.year, past.month, past.day, 12, 0, 0))
        container.get_last_child().get_last_child().emit('clicked')
        self.wait(lambda: not self.win.loading)
        self.assertEqual(self.win.end, past)
        self.assertEqual(self.win.view['total'], 21)
        self.win.home_button.emit('clicked')
        self.wait(lambda: not self.win.loading)
        self.assertEqual(self.win.view['total'], 134)

    def test_scan_failure_keeps_last_snapshot_and_allows_retry(self):
        with patch('tl.dashboard.scan', return_value='Scan failed') as scan:
            self.win.reload(scan=True, force=True)
            self.wait(lambda: not self.win.loading)
            scan.assert_called_once_with(self.cache.path, force=True)
        self.assertTrue(self.win.banner.get_revealed())
        self.assertEqual(self.win.banner.get_title(), 'Scan failed')
        self.assertIn('158', self.visible_text())
        self.assertTrue(self.win.refresh.get_sensitive())
        with patch('tl.dashboard.scan', return_value=None):
            self.win.reload(scan=True)
            self.wait(lambda: not self.win.loading)
        self.assertFalse(self.win.banner.get_revealed())

    def test_repeated_refresh_during_a_scan_keeps_the_latest_range_and_filter(self):
        for force in (False, True):
            with self.subTest(force=force), patch('tl.dashboard.scan', return_value=None) as scan:
                self.win.reload(scan=True, force=force)
                self.win.activate_action('win.refresh', None)
                self.win.select_range(7)
                self.win.select_agent('codex')
                self.win.select_range(1)
                self.win.reload(scan=True, force=force)
                self.wait(lambda: not self.win.loading)
                scan.assert_called_once_with(self.cache.path, force=force)
                self.assertEqual(self.win.data['detail']['days'], 1)
                self.assertEqual(self.win.view['total'], 113)
                self.assertTrue(self.win.refresh.get_sensitive())

    def test_full_rescan_upgrades_pending_work_only_once(self):
        for scanning in (False, True):
            with self.subTest(scanning=scanning), patch('tl.dashboard.scan', return_value=None) as scan:
                self.win.reload(scan=scanning)
                self.win.reload(scan=True, force=True)
                self.win.reload(scan=True, force=True)
                self.win.activate_action('win.refresh', None)
                self.win.select_range(7 if scanning else 1)
                self.wait(lambda: not self.win.loading)
                expected = [call(self.cache.path, force=False)] if scanning else []
                self.assertEqual(scan.call_args_list, [*expected, call(self.cache.path, force=True)])
                self.assertEqual(self.win.data['detail']['days'], 7 if scanning else 1)

    def test_linux_dashboard_takes_over_only_after_the_timer_has_had_time_to_run(self):
        from tl.dashboard import SCAN_S, REFRESH_S
        due = SCAN_S + REFRESH_S
        with patch('tl.ui.sys', platform='linux'), patch.object(self.win, 'reload') as reload:
            for state, age, expected in (
                    ('fresh', SCAN_S, False), ('fresh', due - 1, False), ('fresh', due, True),
                    ('missing', due, False), ('never scanned', 2, True), ('stale', 2, True)):
                with self.subTest(state=state, age=age):
                    reload.reset_mock()
                    self.win.data['last_scan_age_s'] = age
                    self.win.data['sources'][0]['state'] = state
                    self.win._loaded(self.win.data, None, False)
                    if expected:
                        reload.assert_called_once_with(scan=True, automatic=True)
                    else:
                        reload.assert_not_called()

    def test_linux_scan_failure_waits_before_retrying_empty_cache(self):
        from tl.dashboard import SCAN_S
        data = dict(self.win.data, last_scan=None, last_scan_age_s=None)
        data['sources'][0]['state'] = 'never scanned'
        with patch('tl.ui.sys', platform='linux'), patch('tl.ui.monotonic', return_value=10) as clock, \
                patch.object(self.win, 'reload') as reload:
            self.win._loaded(data, 'Scan failed', True)
            clock.return_value += SCAN_S - 1
            self.win._loaded(data, None, False)
            reload.assert_not_called()
            clock.return_value += 1
            self.win._loaded(data, None, False)
            reload.assert_called_once_with(scan=True, automatic=True)

    def test_overdue_source_is_visible_even_when_another_source_just_updated(self):
        from tl.ui import when_scanned
        self.win.data['sources'].append(dict(self.win.data['sources'][0], agent='hermes'))
        self.win.data['sources'][0]['state'] = 'stale'
        self.win.data['last_scan_age_s'] = 225
        self.win.data['stale'] = True
        self.assertEqual(when_scanned(self.win.data), 'Scan incomplete')
        self.win._sources()
        dialog = self.win.get_visible_dialog()
        self.assertTrue(any('Overdue' in t for t in self.visible_text(dialog)))
        dialog.force_close()

    @unittest.skipIf(os.name == 'nt', 'Linux standalone dashboard')
    def test_linux_timer_fallback_imports_real_events_without_recurring_toasts(self):
        import json
        from datetime import datetime
        from pathlib import Path
        log = Path(self.tmp.name) / '.codex/sessions/new.jsonl'
        event = {'timestamp': datetime.now().astimezone().isoformat(), 'type': 'event_msg',
                 'payload': {'type': 'token_count', 'info': {'total_token_usage': {'input_tokens': 101}}}}
        log.write_text(json.dumps(event) + '\n', encoding='utf-8')
        self.cache.con.execute('UPDATE sources SET scanned_at=?', (time.time() - 300,))
        self.cache.commit()
        with patch.object(self.win, 'notify_user') as notify:
            self.win._tick()
            self.wait(lambda: not self.win.loading)
            self.assertEqual(self.win.view['total'], 259)
            self.assertLess(self.win.data['last_scan_age_s'], 60)
            notify.assert_not_called()
            self.win.reload(scan=True)
            self.wait(lambda: not self.win.loading)
            notify.assert_called_once_with('Usage updated')
            self.assertEqual(self.win.view['total'], 259)

    def test_windows_dashboard_scans_only_available_sources_when_due(self):
        from tl.dashboard import SCAN_S
        api = Mock()
        with patch('tl.ui.sys', platform='win32'), patch.dict('sys.modules', {'tl.win32': api}), \
                patch.object(self.win, 'reload') as reload:
            for state, age, tray, due in (
                    ('missing', SCAN_S, False, False), ('fresh', SCAN_S - 1, False, False),
                    ('fresh', SCAN_S, True, False), ('fresh', SCAN_S, False, True),
                    ('never scanned', 1, True, False), ('never scanned', 1, False, True)):
                with self.subTest(state=state, age=age, tray=tray):
                    reload.reset_mock()
                    api.tray_running.return_value = tray
                    self.win.data['last_scan_age_s'] = age
                    self.win.data['sources'][0]['state'] = state
                    self.win._loaded(self.win.data, None, False)
                    if due:
                        reload.assert_called_once_with(scan=True, automatic=True)
                    else:
                        reload.assert_not_called()

    def test_windows_dashboard_waits_a_scan_interval_after_a_failure(self):
        from tl.dashboard import SCAN_S
        api = Mock()
        api.tray_running.return_value = False
        data = dict(self.win.data, last_scan=None, last_scan_age_s=None)
        data['sources'][0]['state'] = 'never scanned'
        with patch('tl.ui.sys', platform='win32'), patch.dict('sys.modules', {'tl.win32': api}), \
                patch('tl.ui.monotonic', return_value=10) as clock, \
                patch.object(self.win, 'reload') as reload:
            self.win._loaded(data, 'Scan failed', True)
            clock.return_value += SCAN_S - 1
            self.win._loaded(data, None, False)
            reload.assert_not_called()
            clock.return_value += 1
            self.win._loaded(data, None, False)
            reload.assert_called_once_with(scan=True, automatic=True)

    def test_windows_scan_notifies_the_tray_even_if_the_range_changed(self):
        api = Mock()
        with patch('tl.ui.sys', platform='win32'), patch.dict('sys.modules', {'tl.win32': api}), \
                patch('tl.dashboard.scan', return_value=None) as scan:
            self.win.reload(scan=True)
            self.win.select_range(1)
            self.wait(lambda: not self.win.loading)
            scan.assert_called_once_with(self.cache.path, force=False)
            api.refresh_tray.assert_called_once_with(self.cache.path)
            self.assertEqual(self.win.data['detail']['days'], 1)

    def test_error_loading_a_new_range_restores_the_previous_report(self):
        with patch('tl.dashboard.load_status', side_effect=RuntimeError('unreadable')), patch('sys.stderr'):
            self.win.select_range(1)
            self.wait(lambda: not self.win.loading)
        self.assertTrue(self.win.banner.get_revealed())
        self.assertEqual(self.win.days, 30)
        self.assertTrue(self.win.ranges[30].get_active())
        self.assertEqual(self.win.view['total'], 158)
        self.assertTrue(self.win.body.get_sensitive())

    def test_timeline_keyboard_and_return_to_chart(self):
        from gi.repository import Gdk
        timeline = self.timeline()
        timeline._key(None, Gdk.KEY_End, 0, 0)
        self.assertEqual(timeline.selected, 29)
        timeline._key(None, Gdk.KEY_Left, 0, 0)
        self.assertEqual(timeline.selected, 28)
        timeline._key(None, Gdk.KEY_Return, 0, 0)
        self.wait(lambda: not self.win.loading)
        self.assertEqual(self.win.days, 1)
        self.assertEqual(self.win.end, date.today() - timedelta(days=1))
        self.assertTrue(self.win.back_to_chart.get_visible())
        self.win.back_to_chart.emit('clicked')
        self.wait(lambda: not self.win.loading)
        self.assertEqual(self.win.days, 30)
        self.assertIsNone(self.win.end)
        self.assertEqual(self.win.view['total'], 158)

    def test_sidebar_keeps_period_totals_and_agent_scope_on_all_pages(self):
        self.assertTrue(hasattr(self.win, 'agent_buttons'))
        self.win.agent_buttons['codex'].emit('clicked')
        self.assertEqual(self.win.view['total'], 134)
        self.assertIn('24', self.visible_text(self.win.agent_buttons['hermes']))
        self.win.tab_buttons['Sessions'].emit('clicked')
        self.assertNotIn('model', self.visible_text(self.win.rows))
        self.win.agent_buttons['hermes'].emit('clicked')
        self.assertIn('model', self.visible_text(self.win.rows))
        self.win.agent_buttons[None].emit('clicked')
        self.assertEqual(self.win.view['total'], 158)
        self.win.select_range(1)
        self.wait(lambda: not self.win.loading)
        self.assertIn('113', self.visible_text(self.win.agent_buttons['codex']))

    def test_calendar_selects_exact_day_and_can_return_to_previous_range(self):
        from gi.repository import Gdk
        self.assertTrue(hasattr(self.win, 'activity'))
        self.win.select_agent('codex')
        calendar = self.win.activity
        calendar._key(None, Gdk.KEY_End, 0, 0)
        for _ in range(4):
            calendar._key(None, Gdk.KEY_Up, 0, 0)
        calendar._key(None, Gdk.KEY_Return, 0, 0)
        self.wait(lambda: not self.win.loading)
        self.assertEqual(self.win.end, date.today() - timedelta(days=4))
        self.assertEqual(self.win.view['total'], 21)
        self.win._return_to_chart()
        self.wait(lambda: not self.win.loading)
        self.assertEqual((self.win.days, self.win.view['total']), (30, 134))

    def test_compare_and_chart_style_survive_filters_and_only_compare_matching_periods(self):
        last = str(date.today() - timedelta(days=30))
        self.cache.replace_usage('codex', '/older', {
            ('older', 'gpt-test', last): (52, 0, 0, 0, 0, 52, 1),
        })
        self.win.reload()
        self.wait(lambda: not self.win.loading)
        self.assertTrue(hasattr(self.win, 'compare_button'))
        self.win.compare_button.set_active(True)
        self.assertEqual(self.timeline().comparison[-1]['total'], 52)
        self.assertTrue(self.win.prior_key.get_visible())
        self.win.bars_button.set_active(True)
        self.assertTrue(self.timeline().stacked)
        self.win.select_agent('hermes')
        self.assertTrue(self.timeline().stacked)
        self.assertFalse(self.timeline().comparison)
        self.win.select_agent('codex')
        self.assertEqual(self.timeline().comparison[-1]['total'], 52)
        self.win.compare_button.set_active(False)
        self.assertFalse(self.timeline().comparison)
        self.assertFalse(self.win.prior_key.get_visible())

    def test_session_ids_are_compact_but_search_and_details_keep_the_full_id(self):
        session = 'local-0123456789abcdefabcdef0123456789'
        self.cache.replace_usage('codex', '/example', {
            (session, 'gpt-test', str(date.today())): (403, 0, 0, 0, 0, 403, 1),
        })
        self.win.reload()
        self.wait(lambda: not self.win.loading)
        self.win.select_page('Sessions')
        self.assertNotIn(session, self.visible_text(self.win.rows))
        self.win.search.set_text('abcdefabcdef')
        self.wait(lambda: self.win.query == 'abcdefabcdef')
        self.assertIn('gpt-test', self.visible_text(self.win.rows))
        self.assertNotIn('s1', self.visible_text(self.win.rows))
        self.win.rows.get_last_child().emit('clicked')
        self.wait(lambda: self.win.get_visible_dialog() is not None)
        self.assertIn(session, self.visible_text(self.win.get_visible_dialog()))
        self.win.get_visible_dialog().force_close()

    def test_default_overview_fits_with_four_models_in_both_chart_modes(self):
        self.cache.replace_usage('codex', '/new', {
            ('session', 'fourth', str(date.today())): (33, 0, 0, 0, 0, 33, 1),
        })
        self.win.reload()
        self.wait(lambda: not self.win.loading and self.win.timeline.get_height() > 0)
        for bars in (False, True):
            self.win.bars_button.set_active(bars)
            minimum = self.win.body.measure(self.win.body.get_orientation(), self.win.body.get_width())[0]
            self.assertLessEqual(minimum, self.win.scroll.get_height())

    def test_table_search_and_headers_stay_accessible_and_sort_values_numerically(self):
        self.win.select_page('Models')
        self.assertFalse(self.win.search.is_ancestor(self.win.scroll))
        self.assertFalse(self.win.table_header.is_ancestor(self.win.scroll))
        self.win.sort_buttons['Fresh input'].emit('clicked')
        self.assertIn('different', self.visible_text(self.win.rows.get_first_child()))
        self.win.sort_buttons['Fresh input'].emit('clicked')
        self.assertIn('gpt-test', self.visible_text(self.win.rows.get_first_child()))
        self.win.sort_buttons['Output'].emit('clicked')
        self.assertIn('gpt-test', self.visible_text(self.win.rows.get_first_child()))

    def test_model_drill_down_filters_contributions_by_agent_and_exact_model(self):
        from gi.repository import Gtk
        self.cache.replace_usage('codex', '/multi', {
            ('s1', 'gpt-test-large', str(date.today())): (50, 0, 0, 0, 0, 50, 1),
        })
        self.cache.replace_usage('hermes', '/other', {
            ('other', 'gpt-test', str(date.today())): (40, 0, 0, 0, 0, 40, 1),
        })
        self.win.reload()
        self.wait(lambda: not self.win.loading)
        self.win.select_page('Models')
        self.win._detail(self.win.view['models'][0])
        self.wait(lambda: self.win.get_visible_dialog() is not None)
        buttons = self.widgets(Gtk.Button, self.win.get_visible_dialog())
        actions = [b for b in buttons if 'View sessions' in self.visible_text(b)]
        self.assertEqual(len(actions), 1)
        actions[0].emit('clicked')
        self.wait(lambda: not self.win.get_visible_dialog())
        self.assertEqual(self.win.page, 'Sessions')
        self.assertEqual(self.win.agent, 'codex')
        self.assertIn('113', self.visible_text(self.win.rows))
        self.assertNotIn('other', self.visible_text(self.win.rows))
        self.assertNotIn('s2', self.visible_text(self.win.rows))
        with patch.object(self.win, '_copy') as copy:
            self.win._copy_summary()
            self.assertIn('113 tokens · 1 session', copy.call_args.args[0])
            self.assertIn('codex · gpt-test', copy.call_args.args[0])
        self.win.clear_model.emit('clicked')
        self.assertIn('163', self.visible_text(self.win.rows))
        self.assertIn('s2', self.visible_text(self.win.rows))

    def test_choice_of_appearance_is_remembered(self):
        from gi.repository import Adw
        from tl.ui import preferred_theme
        with patch.dict(os.environ, XDG_CONFIG_HOME=self.tmp.name, LOCALAPPDATA=self.tmp.name):
            self.win._choose_theme('Dark')
            self.assertEqual(preferred_theme(), Adw.ColorScheme.FORCE_DARK)
            self.assertTrue(self.win.style.get_dark())
            self.win._choose_theme('Light')
            self.assertEqual(preferred_theme(), Adw.ColorScheme.FORCE_LIGHT)
            self.assertFalse(self.win.style.get_dark())
            self.win._choose_theme('System')
            self.assertEqual(preferred_theme(), Adw.ColorScheme.DEFAULT)

    def update_backend(self, comparison=1, command=None):
        from types import SimpleNamespace
        version = {1: '1.3.0', 0: '1.2.0', -1: '1.1.0'}[comparison]
        release = SimpleNamespace(
            version=version, tag='v' + version, installer_url=None, portable_url=None,
            page_url='https://github.com/sauucee/TokenLens/releases/tag/v' + version,
            compare_installed=lambda: comparison)
        upgrade = SimpleNamespace(
            label='View update instructions',
            url='https://github.com/sauucee/TokenLens/releases/tag/v1.3.0',
            instructions='Review your local changes before updating this source checkout.',
            command=command)
        return SimpleNamespace(
            RELEASES_URL='https://github.com/sauucee/TokenLens/releases',
            UpdateError=RuntimeError, check=Mock(return_value=release),
            upgrade_for=Mock(return_value=upgrade))

    def update_button(self, text, parent=None):
        from gi.repository import Gtk
        matches = [item for item in self.widgets(Gtk.Button, parent)
                   if text in self.visible_text(item)]
        self.assertEqual(len(matches), 1, f'Expected one {text!r} button')
        return matches[0]

    def test_update_menu_checks_in_background_and_repeated_requests_share_the_dialog(self):
        from threading import Event, get_ident
        backend = self.update_backend()
        release = backend.check.return_value
        finish = Event()
        threads = []
        def blocked():
            threads.append(get_ident())
            finish.wait(5)
            return release
        backend.check.side_effect = blocked
        with patch('tl.ui.updates', backend, create=True):
            dialog = None
            try:
                self.win.menu.popup()
                popover = self.win.menu.get_popover()
                self.update_button('Check for updates…', popover).emit('clicked')
                dialog = self.win.get_visible_dialog()
                self.assertIsNotNone(dialog)
                self.assertIn('Installed version: 1.2.0', self.visible_text(dialog))
                self.assertIn('Checking latest stable release…', self.visible_text(dialog))
                self.assertTrue(any('GitHub' in text and 'usage' in text
                                    for text in self.visible_text(dialog)))
                self.win.activate_action('win.check-updates', None)
                self.assertIs(self.win.get_visible_dialog(), dialog)
                self.win.select_page('Models')
                self.assertEqual(self.win.page, 'Models')
                self.assertIn('gpt-test', self.visible_text())
                self.assertEqual(backend.check.call_count, 1)
                self.assertEqual(len(threads), 1)
                self.assertNotEqual(threads[0], get_ident())
            finally:
                finish.set()
                if dialog is not None:
                    self.wait(lambda: 'Latest stable version: 1.3.0' in self.visible_text(dialog))
        self.assertIn('Update available', self.visible_text(dialog))

    def test_starting_a_window_does_not_check_for_updates(self):
        from tl.ui import DashboardWindow
        backend = self.update_backend()
        with patch('tl.ui.updates', backend, create=True):
            window = DashboardWindow(self.app, self.cache.path)
            try:
                window.present()
                self.wait(lambda: window.data and not window.loading)
                backend.check.assert_not_called()
            finally:
                window.close()

    def test_update_result_launches_upgrade_and_release_notes_and_copies_source_command(self):
        from gi.repository import Gtk
        backend = self.update_backend(command='git pull --ff-only')
        launcher = Mock()
        with patch('tl.ui.updates', backend, create=True), \
                patch.object(Gtk.UriLauncher, 'new', return_value=launcher) as launch:
            self.win._check_updates()
            dialog = self.win.get_visible_dialog()
            self.wait(lambda: 'Update available' in self.visible_text(dialog))
            self.assertIn('Latest stable version: 1.3.0', self.visible_text(dialog))
            self.assertIn('git pull --ff-only', self.visible_text(dialog))
            command, = [item for item in self.widgets(Gtk.Label, dialog)
                        if item.get_text() == 'git pull --ff-only']
            self.assertTrue(command.get_selectable())
            self.update_button('View update instructions', dialog).emit('clicked')
            launch.assert_called_with('https://github.com/sauucee/TokenLens/releases/tag/v1.3.0')
            self.assertIs(launcher.launch.call_args.args[0], self.win)
            self.update_button('Release notes and checksums', dialog).emit('clicked')
            self.assertEqual(launch.call_count, 2)
            clipboard = Mock()
            with patch.object(self.win, 'get_clipboard', return_value=clipboard):
                self.update_button('Copy command', dialog).emit('clicked')
                clipboard.set.assert_called_once_with('git pull --ff-only')

    def test_update_current_and_newer_installed_versions_do_not_offer_a_downgrade(self):
        from gi.repository import Gtk
        for comparison, version, state in ((0, '1.2.0', 'TokenLens is up to date'),
                                            (-1, '1.1.0', 'Your installed version is newer')):
            with self.subTest(comparison=comparison):
                backend = self.update_backend(comparison)
                with patch('tl.ui.updates', backend, create=True):
                    self.win._check_updates()
                    dialog = self.win.get_visible_dialog()
                    self.wait(lambda: state in self.visible_text(dialog))
                    self.assertIn('Installed version: 1.2.0', self.visible_text(dialog))
                    self.assertIn('Latest stable version: ' + version, self.visible_text(dialog))
                    self.assertFalse(any(item.get_text() == 'View update instructions'
                                         for item in self.widgets(Gtk.Label, dialog)))
                    backend.upgrade_for.assert_not_called()
                    dialog.force_close()
                    self.wait(lambda: not self.win.get_visible_dialog())

    def test_update_failures_offer_releases_and_retry_without_claiming_up_to_date(self):
        from gi.repository import Gtk
        for message in ('Could not reach GitHub. Check your connection and retry.',
                        'GitHub rate limit reached. Try again later.',
                        'GitHub returned an invalid release response.'):
            with self.subTest(message=message):
                backend = self.update_backend()
                backend.check.side_effect = [RuntimeError(message), backend.check.return_value]
                launcher = Mock()
                with patch('tl.ui.updates', backend, create=True), \
                        patch.object(Gtk.UriLauncher, 'new', return_value=launcher) as launch:
                    self.win._check_updates()
                    dialog = self.win.get_visible_dialog()
                    self.wait(lambda: message in self.visible_text(dialog))
                    self.assertNotIn('TokenLens is up to date', self.visible_text(dialog))
                    self.update_button('Open Releases', dialog).emit('clicked')
                    launch.assert_called_once_with('https://github.com/sauucee/TokenLens/releases')
                    self.update_button('Retry', dialog).emit('clicked')
                    self.wait(lambda: 'Update available' in self.visible_text(dialog))
                    self.assertEqual(backend.check.call_count, 2)
                    dialog.force_close()
                    self.wait(lambda: not self.win.get_visible_dialog())

    def test_update_browser_failure_is_reported(self):
        from gi.repository import GLib, Gtk
        backend = self.update_backend()
        launcher = Mock()
        launcher.launch_finish.side_effect = GLib.Error('Browser unavailable')
        with patch('tl.ui.updates', backend, create=True), \
                patch.object(Gtk.UriLauncher, 'new', return_value=launcher), \
                patch.object(self.win, 'notify_user') as notify:
            self.win._check_updates()
            dialog = self.win.get_visible_dialog()
            self.wait(lambda: 'Update available' in self.visible_text(dialog))
            self.update_button('View update instructions', dialog).emit('clicked')
            callback = launcher.launch.call_args.args[2]
            callback(launcher, object())
            notify.assert_called_once_with('Could not open your browser. Try again or open GitHub Releases manually.')

    def test_closing_and_reopening_update_dialog_reuses_pending_check(self):
        from threading import Event
        backend = self.update_backend()
        release = backend.check.return_value
        finish = Event()
        backend.check.side_effect = lambda: (finish.wait(5), release)[1]
        with patch('tl.ui.updates', backend, create=True):
            try:
                self.win._check_updates()
                first = self.win.get_visible_dialog()
                first.force_close()
                self.wait(lambda: not self.win.get_visible_dialog())
                self.win._check_updates()
                second = self.win.get_visible_dialog()
                self.assertIsNot(first, second)
                self.assertIn('Checking latest stable release…', self.visible_text(second))
                self.assertEqual(backend.check.call_count, 1)
            finally:
                finish.set()
                self.wait(lambda: 'Update available' in self.visible_text(second))

    def test_closing_window_during_update_ignores_pending_completion_and_releases_window(self):
        import gc
        import weakref
        from threading import Event
        from tl.ui import DashboardWindow
        backend = self.update_backend()
        release = backend.check.return_value
        finish = Event()
        done = Event()
        def blocked():
            finish.wait(5)
            done.set()
            return release
        backend.check.side_effect = blocked
        with patch('tl.ui.updates', backend, create=True):
            window = DashboardWindow(self.app, self.cache.path)
            try:
                window.present()
                self.wait(lambda: window.data and not window.loading)
                window._check_updates()
                ref = weakref.ref(window)
                # Adw first dismisses the active dialog, then closes its window.
                window.close()
                self.wait(lambda: not window.get_visible_dialog())
                window.close()
                del window
                self.wait(lambda: len(self.app.get_windows()) == 1)
                gc.collect()
                self.assertIsNone(ref())
            finally:
                finish.set()
                self.wait(done.is_set)
