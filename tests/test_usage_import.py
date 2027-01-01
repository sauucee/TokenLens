"""Normalized SDK imports: accounting, stable identities, and atomic failures."""
import json
import os
import sqlite3
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from tests.helpers import TlTest
from tl.cli import _scan_one, main


def event(event_id='req-1', **changes):
    value = {
        'schema_version': 1, 'event_id': event_id, 'harness': 'my-agent',
        'session_id': 'session-1', 'model': 'model-1',
        'timestamp': '2026-12-01T12:34:56Z',
        'input_includes_cache': True, 'output_includes_reasoning': False,
        'usage': {'input_tokens': 100, 'output_tokens': 20,
                  'cache_read_tokens': 30, 'cache_write_tokens': 10,
                  'reasoning_tokens': 5, 'provider_total_tokens': 127},
    }
    value.update(changes)
    return value


class TestUsageImport(TlTest):
    def write(self, name, values):
        path = self.path(name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as stream:
            for value in values:
                stream.write(json.dumps(value) + '\n')
        return path

    def test_normalizes_disjoint_counters_and_preserves_provider_total(self):
        from tl import usage_import
        root = self.path('imports')
        self.write('imports/a.jsonl', [event()])
        self.assertEqual(_scan_one(self.cache, 'sdk', root)[0], 'scanned')
        self.assertEqual(self.usage('sdk')[0][3:], (60, 25, 30, 10, 5, 125, 1))
        self.assertEqual(self.usage('sdk')[0][0], 'my-agent:session-1')
        self.assertEqual(usage_import.check(root)[0], True)
        metadata = self.cache.con.execute(
            'SELECT provider_total, missing_counters FROM import_events').fetchone()
        self.assertEqual(metadata, (127, '[]'))

    def test_copied_events_are_counted_once_and_new_files_change_fingerprint(self):
        root = self.path('imports')
        self.write('imports/a.jsonl', [event()])
        self.assertEqual(_scan_one(self.cache, 'sdk', root)[0], 'scanned')
        self.assertEqual(_scan_one(self.cache, 'sdk', root)[0], 'skipped')
        self.write('imports/b.jsonl', [event(), event('req-2')])
        self.assertEqual(_scan_one(self.cache, 'sdk', root)[0], 'scanned')
        self.assertEqual(self.usage('sdk')[0][8:], (250, 2))
        os.remove(self.path('imports/b.jsonl'))
        self.assertEqual(_scan_one(self.cache, 'sdk', root)[0], 'scanned')
        self.assertEqual(self.usage('sdk')[0][8:], (125, 1))

    def test_conflicting_ids_and_invalid_records_keep_last_good_snapshot(self):
        root = self.path('imports')
        self.write('imports/a.jsonl', [event()])
        self.assertEqual(_scan_one(self.cache, 'sdk', root)[0], 'scanned')
        before = self.usage('sdk')
        bad_values = []
        conflict = event()
        conflict['usage']['output_tokens'] = 999
        bad_values.append(conflict)
        for field, value in (('schema_version', 2), ('timestamp', '2026-12-01T12:00:00'),
                             ('input_includes_cache', 'yes'), ('prompt', 'private text')):
            invalid = event('different')
            invalid[field] = value
            bad_values.append(invalid)
        for counter in (-1, True, 1.5, 2**63):
            invalid = event('different')
            invalid['usage']['input_tokens'] = counter
            bad_values.append(invalid)
        for value in bad_values:
            with self.subTest(value=value):
                self.write('imports/b.jsonl', [value])
                self.assertEqual(_scan_one(self.cache, 'sdk', root, force=True)[0],
                                 'schema-error')
                self.assertEqual(self.usage('sdk'), before)
                self.assertEqual(self.cache.con.execute(
                    'SELECT COUNT(*) FROM import_events').fetchone()[0], 1)

    def test_missing_counters_remain_observable(self):
        from tl import usage_import
        value = event(input_includes_cache=False, output_includes_reasoning=True)
        value['usage'].update(cache_read_tokens=None, cache_write_tokens=None,
                              reasoning_tokens=None)
        root = self.path('imports')
        self.write('imports/a.jsonl', [value])
        self.assertEqual(_scan_one(self.cache, 'sdk', root)[0], 'scanned')
        self.assertEqual(self.usage('sdk')[0][8], 120)
        ok, detail, counts = usage_import.check(root)
        self.assertTrue(ok)
        self.assertEqual(counts['incomplete_events'], 1)
        self.assertIn('partial', detail)

    def test_measured_reasoning_is_lower_bound_for_unmeasured_inclusive_output(self):
        from tl import usage_import
        value = event(output_includes_reasoning=True)
        value['usage']['output_tokens'] = None
        root = self.path('imports')
        self.write('imports/a.jsonl', [value])
        usage_import.scan(self.cache, root)
        self.assertEqual(self.usage('sdk')[0][3:], (60, 5, 30, 10, 5, 105, 1))
        missing = self.cache.con.execute(
            'SELECT missing_counters FROM import_events').fetchone()[0]
        self.assertEqual(json.loads(missing), ['output_tokens'])

    def test_total_only_event_does_not_invent_a_breakdown(self):
        from tl import usage_import
        value = event()
        value['usage'] = dict.fromkeys(value['usage'])
        value['usage']['provider_total_tokens'] = 123
        root = self.path('imports')
        self.write('imports/a.jsonl', [value])
        usage_import.scan(self.cache, root)
        self.assertEqual(self.usage('sdk')[0][3:], (0, 0, 0, 0, 0, 0, 1))
        provider, missing = self.cache.con.execute(
            'SELECT provider_total, missing_counters FROM import_events').fetchone()
        self.assertEqual(provider, 123)
        self.assertEqual(set(json.loads(missing)), set(usage_import.COUNTERS[:-1]))

    def test_rejects_contradictory_inclusive_counters_and_normalized_overflow(self):
        from tl import usage_import
        for changes in ({'cache_read_tokens': None}, {'cache_write_tokens': None},
                        {'cache_read_tokens': 101}, {'reasoning_tokens': 21},
                        {'output_tokens': 2**63 - 1}):
            with self.subTest(changes=changes):
                value = event(output_includes_reasoning=True)
                value['usage'].update(changes)
                path = self.write('bad.jsonl', [value])
                self.assertFalse(usage_import.check_file(path)[0])

    def test_direct_scan_rolls_back_rollups_and_metadata_together(self):
        from tl import usage_import
        root = self.path('imports')
        self.write('imports/a.jsonl', [event()])
        usage_import.scan(self.cache, root)
        tables = ('usage', 'usage_hour', 'usage_minute', 'activity', 'import_events')
        before = {table: self.cache.con.execute(
            'SELECT * FROM ' + table).fetchall() for table in tables}
        self.cache.con.executescript(
            "CREATE TRIGGER reject_import BEFORE INSERT ON import_events "
            "BEGIN SELECT RAISE(ABORT, 'metadata failure'); END;")
        self.write('imports/a.jsonl', [event('req-2', timestamp='2026-12-02T12:00:00Z')])
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'metadata failure'):
            usage_import.scan(self.cache, root)
        after = {table: self.cache.con.execute(
            'SELECT * FROM ' + table).fetchall() for table in tables}
        self.assertEqual(after, before)

    def test_cross_session_bucket_overflow_is_rejected_before_replacement(self):
        from tl import usage_import
        from tl.collector_utils import SchemaError
        root = self.path('imports')
        self.write('imports/a.jsonl', [event()])
        usage_import.scan(self.cache, root)
        before = self.usage('sdk')
        values = []
        for number in range(2):
            value = event('large-' + str(number), session_id='session-' + str(number),
                          input_includes_cache=False, output_includes_reasoning=True)
            value['usage'] = dict.fromkeys(value['usage'], 0)
            value['usage']['input_tokens'] = 2**62
            values.append(value)
        self.write('imports/a.jsonl', values)
        with self.assertRaisesRegex(SchemaError, 'aggregate exceeds'):
            usage_import.scan(self.cache, root)
        self.assertEqual(self.usage('sdk'), before)

    def test_repeated_json_fields_are_rejected_at_any_depth(self):
        from tl import usage_import
        payload = json.dumps(event())
        for original, duplicate in (
                ('"event_id": "req-1"', '"event_id": "other", "event_id": "req-1"'),
                ('"input_tokens": 100', '"input_tokens": 500, "input_tokens": 100')):
            with self.subTest(field=original):
                path = self.path('duplicate.jsonl')
                with open(path, 'w') as stream:
                    stream.write(payload.replace(original, duplicate) + '\n')
                ok, detail, _ = usage_import.check_file(path)
                self.assertFalse(ok)
                self.assertIn('duplicate', detail)

    def test_unpaired_surrogates_in_metadata_are_rejected(self):
        from tl import usage_import
        for field in ('event_id', 'harness', 'session_id', 'model', 'timestamp'):
            for surrogate in ('\ud800', '\udfff'):
                with self.subTest(field=field, surrogate=repr(surrogate)):
                    path = self.write('invalid-text.jsonl', [event(**{field: surrogate})])
                    ok, detail, _ = usage_import.check_file(path)
                    self.assertFalse(ok)
                    self.assertIn('UTF-8', detail)

    def test_import_command_validates_copies_and_scans_without_message_content(self):
        from tl import discover
        path = self.write('export.jsonl', [event()])
        with patch.dict(os.environ, TOKENLENS_HOME=self.tmp.name,
                        TOKENLENS_CACHE=self.cache.path), redirect_stdout(StringIO()):
            self.assertEqual(main(['import', path]), 0)
            self.assertEqual(main(['import', path]), 0)
            roots = [(agent, path) for agent, path in discover.all_sources() if agent == 'sdk']
        self.assertEqual(len(roots), 1)
        self.assertEqual(self.usage('sdk')[0][8:], (125, 1))
        self.assertEqual(len(os.listdir(roots[0][1])), 1)
        self.assertTrue(os.path.isfile(path))

    def test_failed_install_preserves_existing_export_and_cleans_temporary_file(self):
        from tl import usage_import
        root = self.path('imports')
        original = self.write('original.jsonl', [event()])
        installed = usage_import.install(original, root)
        with open(installed, 'rb') as stream:
            before = stream.read()
        incoming = self.write('new.jsonl', [event('req-2')])
        with patch('tl.usage_import.os.replace', side_effect=OSError('disk failure')):
            with self.assertRaisesRegex(OSError, 'disk failure'):
                usage_import.install(incoming, root)
        self.assertEqual(os.listdir(root), [os.path.basename(installed)])
        with open(installed, 'rb') as stream:
            self.assertEqual(stream.read(), before)

    def test_rejects_oversized_records_and_empty_export(self):
        from tl import usage_import
        for data in ('', ' ' * (2 * 1024 * 1024 + 1)):
            path = self.path('bad.jsonl')
            with open(path, 'w') as stream:
                stream.write(data)
            self.assertFalse(usage_import.check_file(path)[0])
