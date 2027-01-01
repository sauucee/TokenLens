"""The chart, selected agent, tables and exported totals must describe one range."""
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import Mock, patch

from tests.helpers import TlTest
from tl import dashboard
from tl.cli import main


class TestDesktopLaunch(unittest.TestCase):
    def test_dashboard_defaults_to_cairo_and_respects_explicit_renderer(self):
        # Keep the test independent of a running desktop. Importing the real
        # Win32 bindings under patch.dict(sys.modules) also unloads ctypes
        # afterwards and invalidates its structure types on Python 3.14.
        for requested in (None, 'vulkan', 'gl'):
            ui = Mock()
            ui.launch.side_effect = lambda *_args, **_kwargs: os.environ.get('GSK_RENDERER')
            with self.subTest(requested=requested), patch.dict(os.environ), \
                    patch.dict(sys.modules, {'tl.ui': ui, 'tl.win32': Mock(activate_dashboard=lambda *_: False)}):
                os.environ.pop('GSK_RENDERER', None)
                if requested:
                    os.environ['GSK_RENDERER'] = requested
                self.assertEqual(dashboard.run(days=7, agent='codex'), requested or 'cairo')
                ui.launch.assert_called_once_with(None, days=7, agent='codex')


class TestUnknownDateAudit(TlTest):
    def seed(self, *, hours=None, minutes=None, unknown_total=9):
        self.cache.replace_usage('cline', '/editor', {
            ('undated', '(unknown)', '(unknown)'): (7, 2, 0, 0, 0, unknown_total, 1),
            ('dated', 'model', '2026-04-01'): (10, 2, 0, 0, 0, 12, 1),
        }, hours=hours, minutes=minutes)

    def audit(self):
        output = io.StringIO()
        with redirect_stdout(output):
            result = dashboard.audit(self.cache.path)
        return result, output.getvalue()

    def test_undated_totals_do_not_require_invented_time_buckets(self):
        self.seed(hours={'2026-04-01T12': (12, 1)},
                  minutes={'2026-04-01T12:34': (12, 1)})
        result, output = self.audit()
        self.assertEqual(result, 0, output)
        self.assertIn('audit: all PASS', output)

    def test_undated_totals_still_require_consistent_counters(self):
        self.seed(hours={'2026-04-01T12': (12, 1)},
                  minutes={'2026-04-01T12:34': (12, 1)}, unknown_total=10)
        result, output = self.audit()
        self.assertEqual(result, 1)
        self.assertIn('FAIL  Rows with inconsistent counters', output)

    def test_undated_totals_do_not_hide_missing_dated_buckets(self):
        self.seed()
        result, output = self.audit()
        self.assertEqual(result, 1)
        for bucket in ('hour', 'minute'):
            self.assertIn(f'FAIL  Source days with inconsistent {bucket} totals', output)

    def test_undated_totals_do_not_hide_orphan_buckets(self):
        self.seed(hours={'2026-04-01T12': (12, 1), '2026-04-02T12': (9, 1)},
                  minutes={'2026-04-01T12:34': (12, 1), '2026-04-02T12:34': (9, 1)})
        result, output = self.audit()
        self.assertEqual(result, 1)
        for bucket in ('hour', 'minute'):
            self.assertIn(f'FAIL  Source days with inconsistent {bucket} totals', output)


class TestReports(TlTest):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, TOKENLENS_CACHE=self.cache.path, TOKENLENS_HOME=self.tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.cache.replace_usage('codex', '/log', {
            ('s1', 'a', '2026-03-25'): (150, 10, 300, 0, 5, 460, 1),
            ('s1', 'a', '2026-03-26'): (10, 2, 20, 0, 1, 32, 1),
            ('s1', 'b', '2026-04-01'): (100, 20, 80, 0, 2, 200, 1),
            ('s2', 'a', '2026-04-01'): (40, 2, 1, 0, 1, 43, 1),
            ('s2', 'a', '2026-04-02'): (30, 20, 0, 0, 1, 50, 1),
        }, hours={'2026-04-01T09': (200, 1), '2026-04-01T10': (43, 1)})
        self.cache.replace_usage('opencode', '/db', {
            ('s1', 'a', '2026-04-01'): (90, 20, 60, 10, 30, 210, 1),
        }, hours={'2026-04-01T10': (210, 1)})

    def report(self, days=7, end='2026-04-01'):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            try:
                rc = main(['status', '--json', '--details', '--days', str(days), '--end', end])
            except SystemExit as e:
                rc = e.code
        self.assertEqual(rc, 0, output.getvalue())
        return json.loads(output.getvalue())['detail']

    def test_rolling_period_and_daily_series(self):
        d = self.report()
        self.assertEqual((d['start'], d['end']), ('2026-03-26', '2026-04-01'))
        self.assertEqual(d['previous'], {'codex': 460})
        self.assertEqual(len(d['points']), 7)
        self.assertEqual(d['points'][0], {'at': '2026-03-26', 'values': {'codex': 32}})
        self.assertEqual(d['points'][3]['values'], {})
        self.assertEqual(d['points'][-1]['values'], {'codex': 243, 'opencode': 210})
        self.assertEqual(sum(r['total'] for r in d['rows']), 485)

    def test_day_detail_uses_hour_buckets_in_local_time(self):
        d = self.report(1)
        self.assertEqual(len(d['points']), 24)
        self.assertEqual(d['points'][10], {'at':'2026-04-01T10',
                                         'values':{'codex':43, 'opencode':210}})
        self.assertEqual(sum(r['total'] for r in d['rows']), 453)

    def test_comparison_aligns_previous_dates_and_respects_agent(self):
        self.cache.replace_usage('hermes', '/other', {
            ('s', 'test', '2026-03-19'): (10, 0, 0, 0, 0, 10, 1),
        })
        detail = self.report()
        self.assertIn('previous_points', detail)
        points = dashboard.summarize(detail, 'codex')['previous_points']
        self.assertEqual(len(points), 7)
        self.assertEqual((points[0]['at'], points[0]['total']), ('2026-03-19', 0))
        self.assertEqual((points[-1]['at'], points[-1]['total']), ('2026-03-25', 460))
        self.assertEqual(sum(p['total'] for p in dashboard.summarize(detail)['previous_points']), 470)

    def test_activity_calendar_uses_only_thirteen_calendar_weeks_of_daily_data(self):
        from datetime import date, timedelta
        today = date.today()
        monday = today - timedelta(days=today.weekday() + 84)
        self.cache.replace_usage('codex', '/activity', {
            ('s1', 'm', str(monday - timedelta(days=1))): (10, 0, 0, 0, 0, 10, 1),
            ('s1', 'm', str(monday)): (11, 0, 0, 0, 0, 11, 1),
            ('s2', 'm', str(monday)): (20, 0, 0, 0, 0, 20, 1),
            ('s2', 'm', str(today)): (10, 0, 0, 0, 0, 10, 1),
            ('s3', 'm', str(today + timedelta(days=1))): (42, 0, 0, 0, 0, 42, 1),
        })
        status = dashboard.load_status(self.cache.path, days=1, compact=True)
        self.assertIn('calendar', status)
        cal = status['calendar']
        self.assertEqual(list(cal)[0], str(monday))
        self.assertEqual(list(cal)[-1], str(today))
        self.assertEqual(cal[str(monday)]['codex'], 31)
        self.assertEqual(cal[str(today)]['codex'], 10)
        self.assertEqual(len(cal), 85 + today.weekday())

    def test_short_values_roll_over_to_the_next_unit(self):
        for amount, shown in ((999, '999'), (999_999, '1.0M'), (999_999_999, '1.00B'),
                              (999_999_999_999, '1.00T')):
            self.assertEqual(dashboard.fmt(amount), shown)

    def test_filtered_totals_and_multi_model_sessions(self):
        detail = self.report()
        view = dashboard.summarize(detail, 'codex')
        self.assertEqual(view['total'], 275)
        self.assertEqual(view['previous'], 460)
        self.assertEqual([r['total'] for r in view['models']], [200, 75])
        self.assertEqual([r['sessions'] for r in view['models']], [1, 2])
        self.assertEqual(len(view['sessions']), 2)
        self.assertEqual(view['sessions'][0]['total'], 232)
        self.assertEqual(view['sessions'][0]['models'], ['b', 'a'])
        self.assertEqual(sum(p['total'] for p in view['points']), 275)
        self.assertEqual(view['split'], {'input': 150, 'cache_read': 101,
                                         'cache_write': 0, 'output': 24})
        both = dashboard.summarize(detail)
        self.assertEqual(len(both['sessions']), 3)
        self.assertEqual(len(both['models']), 3)
        self.assertEqual(both['total'], 485)
        self.assertEqual(both['split']['output'], 74)  # only OpenCode reasoning adds
        self.assertEqual(sum(both['split'].values()), 485)
        self.assertEqual(both['agents'][0]['sessions'], 2)

    def test_session_overview_includes_source_event_count_and_exact_model_filter(self):
        detail = self.report()
        session = dashboard.summarize(detail, 'codex')['sessions'][0]
        self.assertEqual(session.get('events'), 2)
        from tl.report import model_sessions
        rows = model_sessions(detail, 'codex', 'a')
        self.assertEqual([(r['session_id'], r['total'], r['events']) for r in rows],
                         [('s2', 43, 1), ('s1', 32, 1)])
        self.assertEqual(rows[1]['models'], ['a'])

    def test_empty_window(self):
        d = self.report(30, '2026-02-01')
        self.assertEqual(len(d['points']), 30)
        view = dashboard.summarize(d)
        self.assertEqual(view['total'], 0)
        self.assertEqual(view['sessions'], [])
        self.assertEqual(view['models'], [])

    def test_rejects_invalid_calendar_day(self):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            result = main(['today', '--date', '2026-02-30'])
        self.assertEqual(result, 2)

    def test_audit_detects_time_bucket_mismatch(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = dashboard.audit(self.cache.path)
        self.assertEqual(rc, 1)
        self.assertIn('FAIL', buf.getvalue())

    def test_export_and_copy_respect_selected_agent(self):
        import csv
        detail = self.report()
        view = dashboard.summarize(detail, 'codex')
        text = dashboard.summary_text(detail, view, 'codex')
        self.assertIn('275 tokens', text)
        self.assertIn('2026-04-01', text)
        self.assertNotIn('opencode', text.casefold())
        data = dashboard.csv_data(detail, 'codex')
        rows = list(csv.DictReader(io.StringIO(data.decode('utf-8'))))
        self.assertEqual([r['agent'] for r in rows], ['codex', 'codex', 'codex'])
        self.assertEqual(sum(int(r['total']) for r in rows), 275)
        self.assertEqual(sum(int(r['cache_read']) for r in rows), 101)

    def test_export_and_copy_only_include_the_exact_model_contribution(self):
        import csv
        detail = self.report()
        view = dashboard.summarize(detail, 'codex')
        text = dashboard.summary_text(detail, view, 'codex', 'a')
        self.assertIn('codex · a', text)
        self.assertIn('75 tokens · 2 sessions', text)
        self.assertIn('Fresh input 50 · Cache reads 21 · Cache writes 0 · Output 4', text)
        data = dashboard.csv_data(detail, 'codex', 'a')
        rows = list(csv.DictReader(io.StringIO(data.decode('utf-8'))))
        self.assertEqual([(r['agent'], r['model'], int(r['total'])) for r in rows],
                         [('codex', 'a', 43), ('codex', 'a', 32)])
        empty = dashboard.summary_text(detail, view, 'codex', 'absent')
        self.assertIn('0 tokens · 0 sessions', empty)
        self.assertIn('Output 50', dashboard.summary_text(detail, dashboard.summarize(detail, 'opencode'),
                                                          'opencode', 'a'))

    def test_cancelled_only_sessions_excluded_from_display_counts(self):
        from datetime import date
        today = date.today().isoformat()
        self.cache.replace_usage('zcode', '/z', {
            ('s1', 'z', today): (0, 0, 0, 0, 0, 0, 10),
            ('s2', 'z', today): (4, 0, 0, 0, 0, 4, 1),
        })
        data = dashboard.load_status(self.cache.path, days=1)
        self.assertEqual(data['sessions'], 1)
        self.assertEqual(data['agents'][0]['sessions'], 1)
        self.assertEqual(data['agents'][0]['models'][0]['sessions'], 1)
        self.assertEqual(data['agents7'][0]['sessions'], 1)
        self.assertEqual(data['windows']['days30']['sessions'], 1)

    def test_status_flags_a_scan_failure_and_keeps_last_snapshot(self):
        import pathlib
        p = pathlib.Path(self.tmp.name) / '.codex'
        (p / 'sessions').mkdir(parents=True)
        self.cache.mark_source('codex', str(p), 1, 2, 0, 'busy', 'in use')
        data = dashboard.load_status(self.cache.path, days=7, end='2026-04-01')
        self.assertTrue(data['stale'])
        self.assertEqual(data['sources'][0]['error'], 'in use')
        self.assertEqual(dashboard.summarize(data['detail'], 'codex')['total'], 275)

    def test_top_sessions_group_models_and_pick_the_largest_contributor(self):
        top = self.cache.top_sessions(10)
        self.assertEqual(len(top), 3)
        self.assertEqual(top[0][:3], ('codex', 's1', 'a'))
        self.assertEqual(top[0][-1], 692)
        # Within a shorter window, the main model can be different.
        self.assertEqual(self.cache.biggest_session('2026-03-26', '2026-04-01'),
                         ('codex', 's1', 'b', 232))
        by_model = self.cache.top_models('2026-03-26', '2026-04-01', 3)
        self.assertEqual(by_model[0], ('a', 3, 285))

    def test_current_day_compares_through_same_local_minute(self):
        from datetime import date
        from tl.report import details
        self.cache.replace_usage('codex', '/time', {
            ('s1', 'a', '2026-04-02'): (100, 0, 0, 0, 0, 100, 2),
        }, minutes={'2026-04-02T05:00': (40, 1), '2026-04-02T05:01': (60, 1)})
        d = details(self.cache, date(2026, 4, 3), 1, '2026-04-03T04:01', '2026-04-03T05:00')
        self.assertEqual(d['previous'], {'codex': 40})
        self.assertEqual(d['previous_until'], '2026-04-02T05:00')
        self.assertIn('previous_points', d)
        self.assertEqual(d['previous_points'][5], {'at': '2026-04-02T05', 'values': {'codex': 40}})
        self.assertEqual(sum(sum(p['values'].values()) for p in d['previous_points']), 40)
        full = details(self.cache, date(2026, 4, 3), 1, '2026-04-04T04:01', '2026-04-04T05:00')
        self.assertEqual(full['previous'], {'codex': 150})
        self.assertIsNone(full['previous_until'])

    def test_removed_source_is_reported_and_retains_historical_usage(self):
        from pathlib import Path
        source = Path(self.tmp.name) / '.codex'
        (source / 'sessions').mkdir(parents=True)
        self.cache.mark_source('codex', str(source), 1, 2, 5)
        (source / 'sessions').rmdir()
        result = dashboard.load_status(self.cache.path, days=7, end='2026-04-01')
        self.assertTrue(result['stale'])
        self.assertEqual(result['sources'][0]['state'], 'missing')
        self.assertEqual(result['sources'][0]['rows_seen'], 5)
        self.assertEqual(dashboard.summarize(result['detail'], 'codex')['total'], 275)
