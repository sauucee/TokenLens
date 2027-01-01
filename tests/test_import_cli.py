"""CLI import failures preserve installed exports and the last good cache."""
import json
import os
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from io import StringIO
from unittest.mock import patch

from tests.helpers import TlTest
from tests.test_usage_import import event
from tl import usage_import
from tl.cli import main


class TestImportCli(TlTest):
    def setUp(self):
        super().setUp()
        self.environment = patch.dict(os.environ, TOKENLENS_HOME=self.tmp.name,
                                      TOKENLENS_CACHE=self.cache.path)
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def write(self, name, values):
        path = self.path(name)
        with open(path, 'w') as stream:
            for value in values:
                stream.write(json.dumps(value) + '\n')
        return path

    def invoke(self, argv):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(argv)
        return code, out.getvalue(), err.getvalue()

    def snapshot(self):
        return {table: self.cache.con.execute(
            'SELECT * FROM ' + table).fetchall()
            for table in ('usage', 'usage_hour', 'usage_minute', 'activity',
                          'import_events')}

    def large_event(self, number):
        value = event('large-' + str(number), session_id='session-' + str(number),
                      input_includes_cache=False, output_includes_reasoning=True)
        value['usage'] = dict.fromkeys(value['usage'], 0)
        value['usage']['input_tokens'] = 2**62
        return value

    def test_combined_overflow_rejected_before_install_or_cache_changes(self):
        first = self.write('first.jsonl', [self.large_event(1)])
        second = self.write('second.jsonl', [self.large_event(2)])
        self.assertEqual(self.invoke(['import', first])[0], 0)
        directory = usage_import.root()
        installed = sorted(os.listdir(directory))
        before = self.snapshot()
        source_before = self.cache.source_state('sdk', directory)

        code, out, err = self.invoke(['import', second])

        self.assertEqual(code, 2)
        self.assertIn('aggregate exceeds', out + err)
        self.assertEqual(sorted(os.listdir(directory)), installed)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.cache.source_state('sdk', directory), source_before)
        self.assertEqual(self.invoke(['scan', '--quiet'])[0], 0)

    def test_aggregate_overflow_is_invalid_in_export_and_directory_checks(self):
        path = self.write('overflow.jsonl', [self.large_event(1), self.large_event(2)])
        ok, detail, _ = usage_import.check_file(path)
        self.assertFalse(ok)
        self.assertIn('aggregate exceeds', detail)
        directory = self.path('imports')
        os.mkdir(directory)
        os.rename(path, os.path.join(directory, 'events.jsonl'))
        ok, detail, _ = usage_import.check(directory)
        self.assertFalse(ok)
        self.assertIn('aggregate exceeds', detail)

    def test_cross_day_overflow_is_rejected_before_it_breaks_reports(self):
        first = self.large_event(1)
        second = self.large_event(2)
        second['timestamp'] = '2026-12-02T12:34:56Z'
        self.assertEqual(self.invoke(['import', self.write('first.jsonl', [first])])[0], 0)
        directory = usage_import.root()
        installed = sorted(os.listdir(directory))
        before = self.snapshot()
        source_before = self.cache.source_state('sdk', directory)

        code, out, err = self.invoke(['import', self.write('second.jsonl', [second])])

        self.assertEqual(code, 2)
        self.assertIn('aggregate exceeds', out + err)
        self.assertEqual(sorted(os.listdir(directory)), installed)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.cache.source_state('sdk', directory), source_before)
        self.assertEqual(self.cache.window_totals('0001-01-01', '9999-12-31'),
                         (2**62, 1))
        self.assertEqual(self.cache.window_counters('0001-01-01', '9999-12-31'),
                         (2**62, 0, 0, 0, 0, 2**62))
        with patch('tl.dashboard.date') as clock:
            clock.today.return_value = date(2026, 12, 2)
            self.assertEqual(self.invoke(['audit'])[0], 0)

    def test_cache_write_failure_keeps_snapshot_and_next_scan_retries(self):
        first = self.write('first.jsonl', [event()])
        second = self.write('second.jsonl', [event('req-2')])
        self.assertEqual(self.invoke(['import', first])[0], 0)
        before = self.snapshot()
        self.cache.con.executescript(
            "CREATE TRIGGER reject_import BEFORE INSERT ON import_events "
            "BEGIN SELECT RAISE(ABORT, 'metadata failure'); END;")

        code, out, _ = self.invoke(['import', second])

        self.assertEqual(code, 2)
        self.assertIn('metadata failure', out)
        self.assertEqual(self.snapshot(), before)
        directory = usage_import.root()
        self.assertEqual(self.cache.source_state('sdk', directory)[4], 'schema-error')
        self.assertEqual(len(os.listdir(directory)), 2)
        self.cache.con.executescript('DROP TRIGGER reject_import;')
        self.assertEqual(self.invoke(['scan', '--quiet'])[0], 0)
        self.assertEqual(self.usage('sdk')[0][8:], (250, 2))
        self.assertEqual(self.cache.con.execute(
            'SELECT COUNT(*) FROM import_events').fetchone()[0], 2)

    def test_missing_input_returns_friendly_error_without_creating_imports(self):
        code, out, err = self.invoke(['import', self.path('absent.jsonl')])
        self.assertEqual(code, 1)
        self.assertEqual(out, '')
        self.assertIn('could not complete import', err)
        self.assertNotIn('Traceback', err)
        self.assertFalse(os.path.exists(usage_import.root()))
        self.assertEqual(self.usage('sdk'), [])

    def test_unencodable_metadata_is_rejected_before_install_or_cache_changes(self):
        first = self.write('first.jsonl', [event()])
        invalid = self.write('invalid.jsonl', [event('req-2', model='\ud800')])
        self.assertEqual(self.invoke(['import', first])[0], 0)
        directory = usage_import.root()
        installed = sorted(os.listdir(directory))
        before = self.snapshot()
        source_before = self.cache.source_state('sdk', directory)

        code, out, err = self.invoke(['import', invalid])

        self.assertEqual(code, 2)
        self.assertEqual(out, '')
        self.assertIn('UTF-8', err)
        self.assertEqual(sorted(os.listdir(directory)), installed)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.cache.source_state('sdk', directory), source_before)

    def test_import_reuses_existing_source_for_an_alias_of_the_directory(self):
        path = self.write('event.jsonl', [event()])
        self.assertEqual(self.invoke(['import', path])[0], 0)
        directory = usage_import.root()
        before = self.snapshot()

        with patch.dict(os.environ, TOKENLENS_HOME=os.path.join(self.tmp.name, '.')):
            self.assertNotEqual(usage_import.root(), directory)
            self.assertTrue(os.path.samefile(usage_import.root(), directory))
            self.assertEqual(self.invoke(['import', path])[0], 0)

        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.cache.con.execute(
            "SELECT path FROM sources WHERE agent='sdk'").fetchall(), [(directory,)])
        self.assertEqual(self.usage('sdk')[0][8:], (125, 1))

    def test_isolated_home_ignores_import_directory_override(self):
        path = self.write('event.jsonl', [event()])
        other = self.path('external-imports')
        with patch.dict(os.environ, TOKENLENS_IMPORT_DIR=other):
            self.assertEqual(self.invoke(['import', path])[0], 0)
            self.assertEqual(usage_import.discover(), [('sdk', usage_import.root())])
        self.assertFalse(os.path.exists(other))
        self.assertEqual(len(os.listdir(usage_import.root())), 1)
